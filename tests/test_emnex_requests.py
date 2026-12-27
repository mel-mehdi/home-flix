"""Finding an anime's season for Source 1 uses AniList, not EmnexAnime's monthly quota."""
import unittest
from unittest.mock import MagicMock, patch

import anime_metadata
import media_server
from anime_metadata import AnimeMetadataError
from utils import cache_manager

DETAILS = {
    'name': 'Show', 'original_name': 'Show', 'first_air_date': '2019-04-06', 'original_language': 'ja',
    'genres': [{'id': 16}],
    'seasons': [{'season_number': 0, 'episode_count': 5}, {'season_number': 1, 'episode_count': 26},
                {'season_number': 2, 'episode_count': 7}, {'season_number': 3, 'episode_count': 11}],
}
FIRST = {'provider': 'anilist', 'id': 1, 'format': 'TV', 'status': 'FINISHED', 'year': 2019, 'episodes': 26,
         'popularity': 9}


def sequel(entry_id, form='TV', year=2021):
    return {'relation': 'SEQUEL', 'id': entry_id, 'format': form, 'year': year}


# Season 1 -> film -> season 2 -> season 3, as Demon Slayer
ENTRIES = {
    1: {'id': 1, 'status': 'FINISHED', 'episodes': 26,
        'relations': [sequel(50, 'MOVIE', 2020), {'relation': 'SIDE_STORY', 'id': 9, 'format': 'TV', 'year': 2020}]},
    50: {'id': 50, 'status': 'FINISHED', 'episodes': 1, 'relations': [sequel(2)]},
    2: {'id': 2, 'status': 'FINISHED', 'episodes': 7, 'relations': [sequel(3)]},
    3: {'id': 3, 'status': 'RELEASING', 'episodes': None, 'relations': [sequel(4)]},
}


class SeasonMatchTests(unittest.TestCase):
    def setUp(self):
        self.anilist = MagicMock()
        self.anilist.search.return_value = [FIRST]
        self.anilist.season_entry.side_effect = ENTRIES.get
        self.emnex = MagicMock()
        for patcher in (patch.object(media_server.anime_metadata_client, 'anilist', self.anilist),
                        patch.object(media_server, 'emnex_client', self.emnex),
                        patch.object(media_server.api_config, 'EMNEX_ANIME_API_KEY', 'test'),
                        patch.object(media_server, '_tmdb_details', return_value=DETAILS)):
            patcher.start()
            self.addCleanup(patcher.stop)

    def match(self, season, episode):
        return media_server._emnex_anime_match(1, 'tv', season, episode)

    def test_first_season_needs_only_the_search(self):
        self.assertEqual(self.match(1, 26), (1, 26))
        self.anilist.season_entry.assert_not_called()
        self.emnex.get.assert_not_called()

    def test_later_seasons_skip_films_and_never_ask_emnex(self):
        self.assertEqual(self.match(2, 1), (2, 1))
        self.assertEqual(self.match(3, 4), (3, 4))
        self.emnex.get.assert_not_called()

    def test_season_that_has_not_started(self):
        with patch.dict(ENTRIES, {2: {**ENTRIES[2], 'status': 'NOT_YET_RELEASED'}}):
            self.assertIsNone(self.match(2, 1))

    def test_emnex_answers_when_anilist_is_down(self):
        self.anilist.season_entry.side_effect = AnimeMetadataError('down')
        self.emnex.get.side_effect = lambda path: ENTRIES[int(path.rsplit('/', 1)[1])]
        self.assertEqual(self.match(2, 1), (2, 1))
        self.assertTrue(self.emnex.get.called)

    def test_emnex_search_still_works_when_anilist_search_is_down(self):
        self.anilist.search.side_effect = AnimeMetadataError('down')
        self.emnex.get.return_value = {'items': [{k: v for k, v in FIRST.items() if k not in ('provider', 'episodes')}]}
        self.assertEqual(self.match(1, 3), (1, 3))


class SeasonEntryTests(unittest.TestCase):
    def test_reads_anilist_relations_and_remembers_them(self):
        cache_manager.clear('anilist')
        self.addCleanup(cache_manager.clear, 'anilist')
        node = {'id': 2, 'type': 'ANIME', 'format': 'ONA', 'seasonYear': None, 'startDate': {'year': 2021}}
        response = MagicMock()
        response.json.return_value = {'data': {'Media': {'id': 1, 'status': 'FINISHED', 'episodes': 12, 'relations': {
            'edges': [{'relationType': 'SEQUEL', 'node': node},
                      {'relationType': 'SOURCE', 'node': {'id': 7, 'type': 'MANGA'}}]}}}}
        with patch.object(anime_metadata.requests, 'post', return_value=response) as post:
            for _ in range(2):
                entry = anime_metadata.AniListClient().season_entry(1)
        self.assertEqual(entry['relations'], [{'relation': 'SEQUEL', 'id': 2, 'format': 'ONA', 'year': 2021}])
        self.assertEqual(post.call_count, 1)


if __name__ == '__main__':
    unittest.main()
