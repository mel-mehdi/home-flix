"""AniPub lists every season as its own anime; the right one is found by name and air date."""
import unittest
from datetime import date
from unittest.mock import MagicMock, patch

import media_server
from anime_metadata import AnimeMetadataError
from anipub_api import AnipubApiError, AnipubClient, first_aired, title_likeness
from utils import cache_manager


def entry(first, count):
    return {'local': {'link': f'src=https://anipub.org/video/{first}/sub',
                      'ep': [{'link': f'src=https://anipub.org/video/{n}/sub'} for n in range(first + 1, first + count)]}}


def video(number):
    return f'https://anipub.org/video/{number}/sub'


# As AniPub lists Demon Slayer: id -> (name, first aired, first video, episodes)
ANIPUB = {
    91: ('Demon Slayer: Kimetsu no Yaiba', date(2019, 4, 6), 100, 26),
    2615: ('Demon Slayer: Kimetsu no Yaiba – To the Swordsmith Village', date(2023, 3, 2), 200, 1),
    2846: ('Demon Slayer: Kimetsu no Yaiba Swordsmith Village Arc', date(2023, 4, 9), 300, 11),
    3112: ('Demon Slayer: Entertainment District Arc', date(2021, 12, 5), 400, 11),
}
ANILIST = {
    1: {'titles': ['Demon Slayer: Kimetsu no Yaiba'], 'started': (2019, 4, 6)},
    3: {'titles': ['Demon Slayer: Kimetsu no Yaiba Entertainment District Arc', 'Kimetsu no Yaiba: Yuukaku-hen'],
        'started': (2021, 12, 5)},
    4: {'titles': ['Demon Slayer: Kimetsu no Yaiba Swordsmith Village Arc'], 'started': (2023, 4, 9)},
    9: {'titles': ['Demon Slayer: Kimetsu no Yaiba Unlisted Arc'], 'started': (2030, 1, 1)},
}
TMDB = {'name': 'Demon Slayer: Kimetsu no Yaiba'}


class SeasonTests(unittest.TestCase):
    def setUp(self):
        self.anipub = MagicMock()
        self.anipub.search.return_value = [{'Id': str(i), 'Name': a[0]} for i, a in ANIPUB.items()]
        self.anipub.aired.side_effect = lambda i: ANIPUB[i][1]
        self.anipub.details.side_effect = lambda i: entry(*ANIPUB[i][2:])
        self.anilist = MagicMock()
        self.anilist.season_entry.side_effect = ANILIST.get
        self.match = MagicMock(return_value=None)
        seasons = [{'season_number': 1, 'episode_count': 26}, {'season_number': 2, 'episode_count': 11},
                   {'season_number': 3, 'episode_count': 11}]
        for patcher in (patch.object(media_server, 'anipub_client', self.anipub),
                        patch.object(media_server.anime_metadata_client, 'anilist', self.anilist),
                        patch.object(media_server, '_emnex_anime_match', self.match),
                        patch.object(media_server, '_tmdb_seasons', return_value=seasons)):
            patcher.start()
            self.addCleanup(patcher.stop)

    def url(self, season, episode):
        return media_server._anipub_episode_url(TMDB, 85937, 'tv', season, episode)

    def test_first_season_asks_nothing_about_seasons(self):
        self.assertEqual(self.url(1, 26), video(125))
        self.match.assert_not_called()

    def test_a_later_season_opens_its_own_entry(self):
        self.match.return_value = (3, 2)
        self.assertEqual(self.url(2, 2), video(401))

    def test_the_film_of_a_season_is_not_the_season(self):
        self.match.return_value = (4, 1)
        with patch.dict(ANIPUB, {2615: ('Demon Slayer: Kimetsu no Yaiba Swordsmith Village Arc', *ANIPUB[2615][1:])}):
            self.assertEqual(self.url(3, 1), video(300))

    def test_a_season_only_found_by_the_start_of_its_title(self):
        everything = self.anipub.search.return_value
        self.anipub.search.side_effect = lambda name: (
            everything if name == 'Demon Slayer' else [i for i in everything if 'Entertainment' not in i['Name']])
        self.match.return_value = (3, 1)
        self.assertEqual(self.url(2, 1), video(400))

    def test_a_season_known_there_by_another_of_its_names(self):
        self.match.return_value = (5, 1)
        season = {'titles': ['Demon Slayer Season 2'], 'synonyms': ['Demon Slayer: Entertainment District'],
                  'started': (2021, 12, 5)}
        with patch.dict(ANILIST, {5: season}):
            self.assertEqual(self.url(2, 1), video(400))

    def test_one_long_tmdb_season_continues_in_the_next_entry(self):
        self.match.return_value = (3, 1)
        self.assertEqual(self.url(1, 27), video(400))

    def test_a_film_at_the_end_of_the_first_entry_is_not_the_next_episode(self):
        # Spy x Family: TMDB has one long season, AniPub's first entry ends with a film
        with patch.dict(ANIPUB, {91: (*ANIPUB[91][:3], 27)}), \
                patch.object(media_server, '_tmdb_seasons', return_value=[{'season_number': 1, 'episode_count': 50}]):
            self.match.return_value = (3, 1)
            self.assertEqual(self.url(1, 27), video(400))
            self.match.return_value = (1, 5)
            self.assertEqual(self.url(1, 5), video(104))
            self.match.return_value = None
            self.assertEqual(self.url(1, 5), video(104))

    def test_links_with_a_slash_too_many(self):
        self.assertEqual(media_server._anipub_player_url({'local': {'link': 'src=https:///www.anipub.org/video/7/dub'}}, 1),
                         'https://www.anipub.org/video/7/dub')

    def test_a_season_anipub_lacks_never_plays_another(self):
        self.match.return_value = (9, 1)
        with self.assertRaises(AnipubApiError):
            self.url(2, 1)

    def test_an_extra_episode_is_not_the_next_season(self):
        with patch.dict(ANIPUB, {91: (*ANIPUB[91][:3], 27)}), self.assertRaises(AnipubApiError):
            self.url(2, 1)

    def test_all_seasons_in_one_entry(self):
        self.match.return_value = (1, 28)  # one long AniList entry too, as Black Clover
        with patch.dict(ANIPUB, {91: (*ANIPUB[91][:3], 170)}):
            self.assertEqual(self.url(2, 2), video(127))
            self.match.side_effect = AnimeMetadataError('down')
            self.assertEqual(self.url(2, 2), video(127))


class NamesAndDatesTests(unittest.TestCase):
    def test_dates(self):
        self.assertEqual(first_aired('Apr 1, 2017 to Jun 17, 2017'), date(2017, 4, 1))
        self.assertEqual(first_aired('Oct 10, 2021 to ?'), date(2021, 10, 10))
        for unknown in (None, '', '?', '2017', 'Feb 31, 2020'):
            self.assertIsNone(first_aired(unknown))

    def test_names_written_differently(self):
        self.assertEqual(title_likeness('Jujutsu Kaisen 2nd Season', ['JUJUTSU KAISEN Season 2']), 1)
        self.assertEqual(title_likeness('The Demon Slayer: Mugen Train Arc TV', ['Demon Slayer Mugen Train Arc']), 1)
        self.assertGreater(title_likeness('Attack on Titan Season 2', ['Attack on Titan Season 2']),
                           title_likeness('Attack on Titan Season 3', ['Attack on Titan Season 2']))

    def test_answers_are_remembered(self):
        cache_manager.clear('anipub')
        self.addCleanup(cache_manager.clear, 'anipub')
        client = AnipubClient()
        with patch.object(client, '_fetch', return_value=[{'Id': '1'}]) as fetch:
            client.search('x')
            client.search('x')
        fetch.assert_called_once()


if __name__ == '__main__':
    unittest.main()
