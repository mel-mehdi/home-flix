"""The free API list page: search, pages, unsafe links and an unreachable service."""
import unittest
from unittest.mock import MagicMock, patch

import requests

import free_apis
import media_server
from utils import cache_manager

ROWS = [
    {'title': 'TVmaze API', 'description': 'TV schedules', 'documentation': 'https://www.tvmaze.com/api', 'health': 95},
    {'title': '<b>Bad</b>', 'description': None, 'documentation': 'javascript:alert(1)', 'health': None},
    {'title': 'Some Hentai API', 'description': 'x', 'documentation': 'https://x.test', 'health': 90},
] + [{'title': f'Filler {n}', 'description': 'weather', 'documentation': 'https://x.test', 'health': 80} for n in range(60)]


class FreeApiListTests(unittest.TestCase):
    def setUp(self):
        no_login = patch.dict(media_server.app.before_request_funcs, {None: []})
        no_login.start()
        self.addCleanup(no_login.stop)
        cache_manager.clear('free_apis')
        self.addCleanup(cache_manager.clear, 'free_apis')
        self.client = media_server.app.test_client()

    def page(self, url, **reply):
        response = MagicMock()
        response.json.return_value = ROWS
        with patch.object(free_apis.requests, 'get', **(reply or {'return_value': response})) as get:
            result = self.client.get(url)
        return result, result.get_data(as_text=True), get

    def test_list_is_safe_and_leaves_adult_entries_out(self):
        result, html, _ = self.page('/apis')
        self.assertEqual(result.status_code, 200)
        self.assertIn('64 APIs', html)
        self.assertIn('Page 1 of 2', html)
        self.assertIn('&lt;b&gt;Bad&lt;/b&gt;', html)
        self.assertNotIn('javascript:', html)
        self.assertNotIn('Hentai', html)
        _, page_two, _ = self.page('/apis?page=2')
        self.assertIn('Free Public APIs', page_two)
        self.assertIn('AniPub', page_two)

    def test_curated_anipub_entry_is_searchable(self):
        _, html, _ = self.page('/apis?q=anipub')
        self.assertIn('1 API for', html)
        self.assertIn('https://anipub.org/v1/api/details/119', html)

    def test_search_and_out_of_range_pages(self):
        self.assertIn('1 API for', self.page('/apis?q=schedules+tv')[1])
        self.assertIn('No API matches', self.page('/apis?q=zzz')[1])
        self.assertIn('Page 2 of 2', self.page('/apis?page=99')[1])
        self.assertIn('Page 1 of 2', self.page('/apis?page=abc')[1])

    def test_fetched_once(self):
        self.page('/apis')
        self.assertEqual(self.page('/apis?page=2')[2].call_count, 0)

    def test_service_down(self):
        result, html, _ = self.page('/apis', side_effect=requests.ConnectionError)
        self.assertEqual(result.status_code, 502)
        self.assertIn('couldn&#39;t be loaded' if '&#39;' in html else "couldn't be loaded", html)


if __name__ == '__main__':
    unittest.main()
