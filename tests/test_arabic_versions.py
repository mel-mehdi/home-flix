"""The other Arabic versions are offered even when the stream has its own Arabic track."""
import unittest
from unittest.mock import patch


class ArabicVersionsTests(unittest.TestCase):
    def setUp(self):
        import media_server
        self.media_server = media_server
        self.app = media_server.app
        no_login = patch.dict(self.app.before_request_funcs, {None: []})  # the sign-in check is not under test
        no_login.start()
        self.addCleanup(no_login.stop)

    def test_lookup_offered_when_the_stream_has_arabic(self):
        subtitles = [{'lang': 'Arabic', 'url': 'https://x/ar.vtt'}, {'lang': 'English', 'url': 'https://x/en.vtt'}]
        with self.app.test_request_context('/watch/emnex/1/1?kind=tv&tmdb=94664&s=2&e=1'):
            self.assertEqual(self.media_server._arabic_lookup_params(subtitles),
                             {'tmdb': 94664, 'kind': 'tv', 's': 2, 'e': 1, 'en': 'https://x/en.vtt'})

    def test_list_only_fetches_nothing(self):
        listed = [{'source': 'subdl', 'label': 'Arabic (SubDL)', 'state': 'available'}]
        with patch.object(self.media_server.arabic_subtitles, 'find_arabic_track') as find, \
                patch.object(self.media_server.arabic_subtitles, 'versions', return_value=listed):
            response = self.app.test_client().get('/api/subtitles/arabic?kind=tv&tmdb=94664&s=2&e=1&list=1')
        find.assert_not_called()
        self.assertEqual(response.get_json(), {'track': None, 'versions': listed})


if __name__ == '__main__':
    unittest.main()
