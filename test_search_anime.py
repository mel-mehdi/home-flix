import unittest
from types import SimpleNamespace
from unittest.mock import patch

import media_server
from anime_metadata import AnimeMetadataError


def _anilist_item(anilist_id, english, adult=False):
    return {
        'id': anilist_id, 'canonical_title': english, 'is_adult': adult,
        'title': {'english': english, 'romaji': english.lower(), 'native': None},
        'poster': 'https://example.test/p.jpg', 'year': 2002, 'format': 'TV', 'episodes': 220,
        'average_score': 80, 'genres': ['Action', 'Adventure', 'Comedy', 'Drama'],
        'url': f'https://anilist.co/anime/{anilist_id}',
    }


class _SignedInTestCase(unittest.TestCase):
    def setUp(self):
        self.client = media_server.app.test_client()
        with self.client.session_transaction() as session:
            session['user_id'] = 1
        # Signed-in check looks the user up; any user will do here
        patcher = patch.object(media_server.DatabaseService, 'get_user', return_value=SimpleNamespace(id=1, username='tester'))
        patcher.start()
        self.addCleanup(patcher.stop)


class SearchAnimeRouteTests(_SignedInTestCase):
    def test_adult_titles_are_left_out_and_cards_link_to_the_player(self):
        found = [_anilist_item(20, 'Naruto'), _anilist_item(99, 'Adult title', adult=True)]
        with patch.object(media_server.anime_metadata_client.anilist, 'search', return_value=found):
            results = self.client.get('/api/search/anime?q=naruto').get_json()['results']
        self.assertEqual([r['anilist_id'] for r in results], [20])
        self.assertEqual(results[0]['watch_url'], '/watch/emnex/20/1')
        self.assertEqual(results[0]['details_url'], '/anime/details/20')
        self.assertEqual(results[0]['names'], ['Naruto', 'naruto'])
        self.assertEqual(len(results[0]['genres']), 3)

    def test_anilist_down_gives_an_empty_row_not_an_error_page(self):
        with patch.object(media_server.anime_metadata_client.anilist, 'search',
                          side_effect=AnimeMetadataError('down')):
            response = self.client.get('/api/search/anime?q=naruto')
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.get_json()['results'], [])


class AnimeDetailsRouteTests(_SignedInTestCase):
    def _open(self, item, tmdb_results, imdb_id='tt0409591'):
        media_server.cache_manager.get_cache('anilist_details').clear()
        with patch.object(media_server.anime_metadata_client.anilist, 'get', return_value=item), \
                patch.object(media_server.api_config, 'TMDB_ACCESS_TOKEN', 'token'), \
                patch.object(media_server, 'make_api_request', return_value={'results': tmdb_results}), \
                patch.object(media_server, 'get_imdb_id', return_value=imdb_id):
            return self.client.get('/anime/details/20')

    def test_opens_the_homeflix_series_page_of_the_matching_anime(self):
        live_action = {'id': 1, 'original_language': 'en', 'genre_ids': [18], 'first_air_date': '2002-10-03'}
        anime = {'id': 46260, 'original_language': 'ja', 'genre_ids': [16, 10759], 'first_air_date': '2002-10-03'}
        response = self._open(_anilist_item(20, 'Naruto'), [live_action, anime])
        self.assertEqual(response.status_code, 302)
        self.assertEqual(response.headers['Location'], '/series/tt0409591')

    def test_without_a_tmdb_match_shows_an_in_app_page_not_anilist(self):
        response = self._open(_anilist_item(20, 'Naruto'), [])
        self.assertEqual(response.status_code, 200)
        page = response.get_data(as_text=True)
        self.assertIn('/watch/emnex/20/1', page)
        self.assertNotIn('anilist.co', page)

    def test_adult_title_is_not_shown(self):
        self.assertEqual(self._open(_anilist_item(20, 'X', adult=True), []).status_code, 404)


class AnimeOpenRouteTests(_SignedInTestCase):
    def setUp(self):
        super().setUp()
        self.details = {
            'name': 'Test Anime', 'original_language': 'ja',
            'genres': [{'id': 16, 'name': 'Animation'}],
            'first_air_date': '2025-01-01', 'overview': 'A test show.',
            'seasons': [{'season_number': 2, 'episode_count': 12, 'name': 'Season 2'}],
        }

    def test_title_without_imdb_id_opens_tmdb_details_and_episodes(self):
        with patch.object(media_server, 'get_imdb_id', return_value=None), \
                patch.object(media_server, '_tmdb_details', return_value=self.details):
            response = self.client.get('/anime/open/tv/334779')

        self.assertEqual(response.status_code, 200)
        page = response.get_data(as_text=True)
        self.assertIn('Test Anime', page)
        self.assertIn('/anime/open/tv/334779?play=1&amp;s=2&amp;e=1', page)

    def test_title_without_imdb_id_plays_by_tmdb_id(self):
        with patch.object(media_server, 'get_imdb_id', return_value=None), \
                patch.object(media_server, '_tmdb_details', return_value=self.details), \
                patch.object(media_server, 'get_embed_sources', return_value=['/source']) as sources, \
                patch.object(media_server, 'add_emnex_source', side_effect=lambda urls, *args: urls):
            response = self.client.get('/anime/open/tv/334779?play=1&s=2&e=3')

        self.assertEqual(response.status_code, 200)
        page = response.get_data(as_text=True)
        self.assertIn('Test Anime', page)
        self.assertIn('href="/anime/open/tv/334779"', page)
        self.assertNotIn('/series/None', page)
        sources.assert_called_once_with('episode', 334779, 2, 3)

    def test_title_with_imdb_id_keeps_existing_redirect(self):
        with patch.object(media_server, 'get_imdb_id', return_value='tt1234567'):
            response = self.client.get('/anime/open/tv/334779')

        self.assertEqual(response.status_code, 302)
        self.assertEqual(response.headers['Location'], '/series/tt1234567')


class AnimePlayerNextEpisodeTests(_SignedInTestCase):
    def test_tmdb_episode_player_links_to_the_next_tmdb_episode(self):
        with patch.object(media_server.emnex_client, 'get', return_value={'hls': 'https://example.test/video.m3u8'}), \
                patch.object(media_server, '_next_tmdb_episode_coordinates', return_value=(2, 1)):
            response = self.client.get(
                '/watch/emnex/20/12?tmdb=334779&kind=tv&s=1&e=12&title=Test+Anime'
            )

        self.assertEqual(response.status_code, 200)
        page = response.get_data(as_text=True)
        self.assertIn('id="nextEpisodeButton"', page)
        self.assertIn('/watch/emnex/tmdb/tv/334779/2/1', page)

    def test_movie_player_does_not_show_next_episode(self):
        with patch.object(media_server.emnex_client, 'get', return_value={'hls': 'https://example.test/video.m3u8'}):
            response = self.client.get('/watch/emnex/20/1?kind=movie')

        self.assertEqual(response.status_code, 200)
        self.assertNotIn('id="nextEpisodeButton"', response.get_data(as_text=True))

    def test_tmdb_episode_coordinates_roll_over_to_next_season(self):
        with patch.object(media_server, '_tmdb_seasons', return_value=[
            {'season_number': 1, 'episode_count': 12},
            {'season_number': 2, 'episode_count': 10},
        ]):
            next_episode = media_server._next_tmdb_episode_coordinates(334779, 1, 12)

        self.assertEqual(next_episode, (2, 1))

    def test_final_known_episode_has_no_next_episode(self):
        with patch.object(media_server, '_tmdb_seasons', return_value=[
            {'season_number': 1, 'episode_count': 12},
        ]):
            next_episode = media_server._next_tmdb_episode_coordinates(334779, 1, 12)

        self.assertIsNone(next_episode)


if __name__ == '__main__':
    unittest.main()
