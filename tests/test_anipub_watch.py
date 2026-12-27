import unittest
from unittest.mock import patch

import media_server


class AnipubWatchTests(unittest.TestCase):
    def setUp(self):
        no_login = patch.dict(media_server.app.before_request_funcs, {None: []})
        no_login.start()
        self.addCleanup(no_login.stop)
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
        self.assertIn('https://anipub.org/play/123/1/sub', html)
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

    def test_missing_anipub_episode_does_not_fallback_to_old_link(self):
        details = {
            'local': {
                'link': 'src=https://anipub.org/play/old/sub',
                'ep': [{'link': 'src=https://anipub.org/play/1/sub'}],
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


if __name__ == '__main__':
    unittest.main()
