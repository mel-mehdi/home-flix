import unittest
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import media_server


class SearchResultsRouteTests(unittest.TestCase):
    def setUp(self):
        self.client = media_server.app.test_client()
        with self.client.session_transaction() as session:
            session['user_id'] = 1
        patcher = patch.object(
            media_server.DatabaseService,
            'get_user',
            return_value=SimpleNamespace(id=1, username='tester'),
        )
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_missing_local_movie_is_found_in_tmdb(self):
        db_service = MagicMock()
        db_service.search_movies.return_value = []
        db_service.search_tvshows.return_value = []
        db_context = MagicMock()
        db_context.__enter__.return_value = db_service
        tmdb_movie = {
            'title': 'Hollow Man',
            'imdb_id': 'tt0164052',
            'tmdb_id': 9383,
        }

        with patch.object(media_server, '_user_db', return_value=db_context), \
                patch.object(media_server, 'search_tmdb_movies', return_value=[tmdb_movie]) as search_movies, \
                patch.object(media_server, 'search_tmdb_series', return_value=[]):
            response = self.client.get('/search?q=hollow+man')

        self.assertEqual(response.status_code, 200)
        self.assertIn('Hollow Man', response.get_data(as_text=True))
        search_movies.assert_called_once_with('hollow man')


if __name__ == '__main__':
    unittest.main()
