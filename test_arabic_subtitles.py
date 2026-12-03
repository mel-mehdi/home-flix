import unittest
from unittest.mock import Mock, patch

import requests

import arabic_subtitles


class ArabicSubtitleProviderTests(unittest.TestCase):
    def setUp(self):
        self.episode = arabic_subtitles.Episode('tv', 334779, 1, 1)
        self.stored = patch.object(arabic_subtitles, 'stored_versions', return_value={})
        self.source_key = patch.object(arabic_subtitles, '_source_key', return_value='configured')
        self.missed = patch.object(arabic_subtitles, '_missed', return_value=False)
        self.remember_miss = patch.object(arabic_subtitles, '_remember_miss')
        self.stored.start()
        self.source_key.start()
        self.missed.start()
        self.remember_miss_mock = self.remember_miss.start()
        self.addCleanup(self.stored.stop)
        self.addCleanup(self.source_key.stop)
        self.addCleanup(self.missed.stop)
        self.addCleanup(self.remember_miss.stop)

    def test_subdl_api_error_is_not_cached_as_no_subtitle(self):
        response = Mock()
        response.json.return_value = {'status': False, 'error': 'rate limit'}
        with patch.object(arabic_subtitles.requests, 'get', return_value=response):
            self.assertIsNone(arabic_subtitles._fetch_version('subdl', self.episode, None))

        self.remember_miss_mock.assert_not_called()

    def test_opensubtitles_download_error_is_not_cached_as_no_subtitle(self):
        search = Mock()
        search.json.return_value = {'data': [{
            'attributes': {
                'language': 'ar',
                'feature_details': {'season_number': 1, 'episode_number': 1},
                'files': [{'file_id': 123}],
            },
        }]}
        refused = Mock(status_code=429)
        refused.raise_for_status.side_effect = requests.HTTPError('429')

        with patch.object(arabic_subtitles, '_opensubtitles_headers', return_value={'Api-Key': 'configured'}), \
                patch.object(arabic_subtitles.requests, 'get', return_value=search), \
                patch.object(arabic_subtitles.requests, 'post', return_value=refused):
            self.assertIsNone(arabic_subtitles._fetch_version('opensubtitles', self.episode, None))

        self.remember_miss_mock.assert_not_called()

    def test_failed_english_subtitle_download_is_not_cached_as_no_translation(self):
        with patch.object(arabic_subtitles, '_english_text', side_effect=requests.HTTPError('403')):
            self.assertIsNone(arabic_subtitles._translate_version(self.episode, 'https://emnex.example/sub.vtt'))

        self.remember_miss_mock.assert_not_called()

    def test_previous_negative_cache_entry_is_ignored(self):
        key = f'legacy-test:{self.episode.key}'
        arabic_subtitles.cache_manager.set('arabic_subtitle_miss', f'subdl:{key}', True)
        self.assertFalse(arabic_subtitles._missed('subdl', key))


if __name__ == '__main__':
    unittest.main()
