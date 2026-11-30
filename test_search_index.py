import os
import unittest
from unittest.mock import MagicMock, patch

import requests

import search_index


def _response(status=200, payload=None):
    response = MagicMock(status_code=status)
    response.json.return_value = payload or {}
    response.raise_for_status.side_effect = None if status < 400 else requests.HTTPError(str(status))
    return response


class SearchIndexTests(unittest.TestCase):
    def test_disabled_without_url_so_database_search_is_used(self):
        with patch.dict(os.environ, {'ELASTICSEARCH_URL': ''}):
            self.assertIsNone(search_index.search('interstellar', 'movie'))

    def test_returns_stored_titles_in_hit_order(self):
        hits = {'hits': {'hits': [{'_source': {'title': 'Interstellar'}}, {'_source': {'title': 'Inception'}}]}}
        with patch.dict(os.environ, {'ELASTICSEARCH_URL': 'https://es.test', 'ELASTICSEARCH_API_KEY': 'k'}), \
                patch('search_index.requests.request', return_value=_response(payload=hits)) as request:
            found = search_index.search('intersteller', 'movie', page=2, per_page=10)
        self.assertEqual([t['title'] for t in found], ['Interstellar', 'Inception'])
        body = request.call_args.kwargs['json']
        self.assertEqual((body['from'], body['size']), (10, 10))
        self.assertEqual(request.call_args.kwargs['headers']['Authorization'], 'ApiKey k')

    def test_cluster_down_falls_back(self):
        with patch.dict(os.environ, {'ELASTICSEARCH_URL': 'https://es.test'}), \
                patch('search_index.requests.request', side_effect=requests.ConnectTimeout()):
            self.assertIsNone(search_index.search('dune', 'series'))

    def test_cluster_error_falls_back(self):
        with patch.dict(os.environ, {'ELASTICSEARCH_URL': 'https://es.test'}), \
                patch('search_index.requests.request', return_value=_response(status=503)):
            self.assertIsNone(search_index.search('dune', 'series'))

    def test_bulk_ids_keep_movie_and_series_apart(self):
        with patch.dict(os.environ, {'ELASTICSEARCH_URL': 'https://es.test'}), \
                patch('search_index.requests.request', return_value=_response(payload={'errors': False})) as request:
            sent = search_index.index_titles([
                {'type': 'movie', 'imdb_id': 'tt1', 'title': 'A'},
                {'type': 'series', 'imdb_id': 'tt1', 'title': 'A'},
            ])
        self.assertEqual(sent, 2)
        data = request.call_args.kwargs['data']
        self.assertIn('"_id": "movie:tt1"', data)
        self.assertIn('"_id": "series:tt1"', data)
        self.assertTrue(data.endswith('\n'))


if __name__ == '__main__':
    unittest.main()
