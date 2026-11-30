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


class SearchAnimeRouteTests(unittest.TestCase):
    def setUp(self):
        self.client = media_server.app.test_client()
        with self.client.session_transaction() as session:
            session['user_id'] = 1
        # Signed-in check looks the user up; any user will do here
        patcher = patch.object(media_server.DatabaseService, 'get_user', return_value=SimpleNamespace(id=1, username='tester'))
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_adult_titles_are_left_out_and_cards_link_to_the_player(self):
        found = [_anilist_item(20, 'Naruto'), _anilist_item(99, 'Adult title', adult=True)]
        with patch.object(media_server.anime_metadata_client.anilist, 'search', return_value=found):
            results = self.client.get('/api/search/anime?q=naruto').get_json()['results']
        self.assertEqual([r['anilist_id'] for r in results], [20])
        self.assertEqual(results[0]['watch_url'], '/watch/emnex/20/1')
        self.assertEqual(results[0]['names'], ['Naruto', 'naruto'])
        self.assertEqual(len(results[0]['genres']), 3)

    def test_anilist_down_gives_an_empty_row_not_an_error_page(self):
        with patch.object(media_server.anime_metadata_client.anilist, 'search',
                          side_effect=AnimeMetadataError('down')):
            response = self.client.get('/api/search/anime?q=naruto')
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.get_json()['results'], [])


if __name__ == '__main__':
    unittest.main()
