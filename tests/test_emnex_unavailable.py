"""When Source 1 can't play, its page says why: request limit, outage, or episode missing."""
import unittest
from unittest.mock import patch

from emnex_api import EmnexAnimeError
from source_health import ProviderBreaker


class EmnexUnavailableTests(unittest.TestCase):
    def setUp(self):
        import media_server
        self.media_server = media_server
        self.breaker = ProviderBreaker('test')
        for change in (patch.dict(media_server.app.before_request_funcs, {None: []}),  # sign-in is not under test
                       patch.object(media_server.source_health, 'emnex_breaker', self.breaker)):
            change.start()
            self.addCleanup(change.stop)

    def open_source_1(self):
        with patch.object(self.media_server, '_emnex_anime_match', return_value=None):
            response = self.media_server.app.test_client().get('/watch/emnex/tmdb/tv/1/1/1')
        return response.status_code, response.get_data(as_text=True)

    def test_request_limit(self):
        self.breaker.record_failure(429, 'HTTP 429')
        status, page = self.open_source_1()
        self.assertEqual(status, 503)
        self.assertIn('has reached its request limit', page)

    def test_outage(self):
        self.breaker.record_failure(502, 'HTTP 502')
        status, page = self.open_source_1()
        self.assertEqual(status, 503)
        self.assertIn("isn't answering right now", page)

    def test_episode_missing(self):
        self.breaker.record_failure(404, 'HTTP 404')
        status, page = self.open_source_1()
        self.assertEqual(status, 404)
        self.assertIn("This episode isn't available on Source 1", page)

    def test_stream_route_says_so_too(self):
        def refused(*args):
            self.breaker.record_failure(429, 'HTTP 429')
            raise EmnexAnimeError('QUOTA_EXCEEDED', 429)
        with patch.object(self.media_server.emnex_client, 'get', side_effect=refused):
            response = self.media_server.app.test_client().get('/watch/emnex/1/1')
        self.assertIn('has reached its request limit', response.get_data(as_text=True))


if __name__ == '__main__':
    unittest.main()
