import unittest
from unittest.mock import patch

import media_server
from anipub_api import synced_player_url


class AnipubWatchTests(unittest.TestCase):
    def setUp(self):
        no_login = patch.dict(media_server.app.before_request_funcs, {None: []})
        no_login.start()
        self.addCleanup(no_login.stop)
        no_seasons = patch.object(media_server, '_emnex_anime_match', return_value=None)
        no_seasons.start()
        self.addCleanup(no_seasons.stop)
        media_server.app.config['TESTING'] = True
        self.client = media_server.app.test_client()

    def test_anipub_route_renders_episode_player(self):
        details = {'local': {'ep': [{'link': 'src=https://anipub.org/play/123/1/sub'}]}}
        with patch.object(media_server, '_tmdb_details',
                          return_value={'name': 'Jujutsu Kaisen'}), \
                patch.object(media_server.anipub_client, 'search',
                             return_value=[{'Name': 'Jujutsu Kaisen (TV)', 'Id': 66}]), \
                patch.object(media_server.anipub_client, 'details', return_value=details):
            response = self.client.get('/watch/anipub/tmdb/tv/1/1/1?title=Jujutsu+Kaisen')

        self.assertEqual(response.status_code, 200)
        html = response.get_data(as_text=True)
        self.assertIn('https://megaplay.buzz/stream/mal/123/1/sub', html)
        self.assertIn('Episode 1', html)
        # The watch page has the back, title and fullscreen controls; no second set here
        for duplicate in ('topbar', 'backButton', 'fullscreenButton'):
            self.assertNotIn(duplicate, html)

    def test_anipub_source_is_after_emnex(self):
        with patch.object(media_server, '_tmdb_details',
                          return_value={'name': 'Jujutsu Kaisen',
                                        'genres': [{'id': 16}],
                                        'original_language': 'ja'}):
            sources = media_server.add_anipub_source(
                ['/watch/emnex/tmdb/tv/1/1/1', 'https://embed.example'], 1, 'tv', 1, 1)

        self.assertEqual(sources[:2], ['/watch/emnex/tmdb/tv/1/1/1',
                                      '/watch/anipub/tmdb/tv/1/1/1'])

    def test_anipub_route_offsets_later_tmdb_seasons(self):
        details = {'local': {'ep': [{'link': f'src=https://anipub.org/play/{n}/sub'}
                                    for n in range(1, 80)]}}
        with patch.object(media_server, '_tmdb_details',
                          return_value={'name': 'Black Clover',
                                        'genres': [{'id': 16}],
                                        'original_language': 'ja'}), \
                patch.object(media_server, '_tmdb_seasons',
                             return_value=[{'season_number': 1, 'episode_count': 51},
                                           {'season_number': 2, 'episode_count': 51}]), \
                patch.object(media_server.anipub_client, 'search',
                             return_value=[{'Name': 'Black Clover', 'Id': 61}]), \
                patch.object(media_server.anipub_client, 'details', return_value=details):
            response = self.client.get('/watch/anipub/tmdb/tv/73223/2/13')

        self.assertEqual(response.status_code, 200)
        self.assertIn('https://anipub.org/play/64/sub',
                      response.get_data(as_text=True))

    def test_episode_one_is_the_main_link_and_the_list_starts_at_two(self):
        # As AniPub returns Tokyo Revengers: 24 episodes, 23 of them in 'ep'
        details = {'local': {'link': 'src=https://anipub.org/video/64630/sub',
                             'ep': [{'link': 'src=https://anipub.org/video/64631/sub'},
                                    {'link': 'src=https://anipub.org/video/64632/sub'}]}}
        for episode, video in ((1, 64630), (2, 64631), (3, 64632)):
            self.assertEqual(media_server._anipub_player_url(details, episode),
                             f'https://anipub.org/video/{video}/sub')
        self.assertIsNone(media_server._anipub_player_url(details, 4))
        self.assertIsNone(media_server._anipub_player_url(details, 0))

    def test_movie_is_the_main_link(self):
        details = {'local': {'link': 'src=https://anipub.org/video/7/sub', 'ep': []}}
        self.assertEqual(media_server._anipub_player_url(details, 1), 'https://anipub.org/video/7/sub')

    def test_missing_anipub_episode_does_not_fallback_to_another(self):
        details = {
            'local': {
                'link': 'src=https://anipub.org/play/old/sub',
                'ep': [],
            }
        }
        with patch.object(media_server, '_tmdb_details',
                          return_value={'name': 'Test',
                                        'genres': [{'id': 16}],
                                        'original_language': 'ja'}), \
                patch.object(media_server.anipub_client, 'search',
                             return_value=[{'Name': 'Test', 'Id': 1}]), \
                patch.object(media_server.anipub_client, 'details', return_value=details):
            response = self.client.get('/watch/anipub/tmdb/tv/1/1/2')

        self.assertEqual(response.status_code, 404)
        html = response.get_data(as_text=True)
        self.assertNotIn('anipub.org/play/old/sub', html)

    def _watch(self, link, path):
        with patch.object(media_server, '_tmdb_details', return_value={'name': 'Test', 'title': 'Test'}), \
                patch.object(media_server.anipub_client, 'search',
                             return_value=[{'Name': 'Test', 'Id': 1}]), \
                patch.object(media_server.anipub_client, 'details',
                             return_value={'local': {'ep': [{'link': f'src={link}'}]}}):
            return self.client.get(path).get_data(as_text=True)

    def test_arabic_subtitles_use_the_player_that_reports_its_time(self):
        html = self._watch('https://www.anipub.org/video/64631/sub', '/watch/anipub/tmdb/tv/105009/1/1')
        self.assertIn('src="https://megaplay.buzz/stream/s-2/64631/sub"', html)
        self.assertIn('{"e": 1, "kind": "tv", "s": 1, "tmdb": 105009}', html)

    def test_movie_subtitles_are_looked_up_without_an_episode(self):
        html = self._watch('https://www.anipub.org/video/7/sub', '/watch/anipub/tmdb/movie/42/1/1')
        self.assertIn('{"kind": "movie", "tmdb": 42}', html)

    def test_no_arabic_subtitles_on_a_player_without_a_clock(self):
        html = self._watch('https://player.example/123/1', '/watch/anipub/tmdb/tv/1/1/1')
        self.assertIn('src="https://player.example/123/1"', html)
        self.assertNotIn('id="subtitles"', html)


class SyncedPlayerUrlTests(unittest.TestCase):
    def test_known_links(self):
        for link, path in {
            'https://www.anipub.org/video/53370/dub': '53370/dub',
            'https://anipub.org/video/161965/sub': '161965/sub',
            'https://anipub.org/play/61967/1/sub': 'mal/61967/1/sub',
            'https://www.anipub.org/Video/114721/dub': '114721/dub',
            'https://gogoanime.com.by/streaming.php?id=x-534&ep=10789&server=hd-1&type=sub': '10789/sub',
        }.items():
            path = path if path.startswith('mal/') else f's-2/{path}'
            self.assertEqual(synced_player_url(link), f'https://megaplay.buzz/stream/{path}')

    def test_other_links_are_left_alone(self):
        for link in ('', 'https://anipub.org/play/123/sub', 'https://evil.example/video/1/sub',
                     'https://anipub.org.evil.example/video/1/sub', 'https://anipub.org/video/../1/sub',
                     'https://gogoanime.com.by/streaming.php?ep=1/../2&type=sub',
                     'https://gogoanime.com.by/streaming.php?ep=1&type=raw'):
            self.assertIsNone(synced_player_url(link), link)


if __name__ == '__main__':
    unittest.main()
