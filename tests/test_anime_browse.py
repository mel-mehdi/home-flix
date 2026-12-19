"""The Anime page's Browse grid: format, demographic, genre and theme filters on AniList."""
import unittest
from unittest.mock import patch

import anime_browse


class VariablesTests(unittest.TestCase):
    def test_filters_become_genres_and_tags(self):
        found = anime_browse.variables('tv', 'popular', {'demographic': 'shounen', 'genre': 'action', 'theme': 'isekai'}, 2)
        self.assertEqual(found['formats'], ['TV', 'TV_SHORT'])
        self.assertEqual(found['genres'], ['Action'])
        self.assertEqual(found['tags'], ['Shounen', 'Isekai'])
        self.assertEqual(found['minRank'], anime_browse.MIN_TAG_RANK)
        self.assertEqual(found['sort'][0], 'POPULARITY_DESC')
        self.assertEqual(found['page'], 2)

    def test_a_theme_can_be_an_anilist_genre(self):
        found = anime_browse.variables('', 'top', {'demographic': '', 'genre': 'comedy', 'theme': 'mecha'}, 1)
        self.assertEqual(found['genres'], ['Comedy', 'Mecha'])
        self.assertNotIn('tags', found)
        self.assertNotIn('formats', found)
        self.assertEqual(found['minPopularity'], 1000)

    def test_unknown_values_are_refused(self):
        self.assertIsNone(anime_browse.check('ova', 'new', {'demographic': 'josei', 'genre': '', 'theme': ''}))
        self.assertIn('format', anime_browse.check('manga', 'new', {}))
        self.assertIn('sort', anime_browse.check('', 'random', {}))
        self.assertIn('theme', anime_browse.check('', 'popular', {'theme': 'Isekai'}))

    def test_every_option_in_the_list_has_a_filter(self):
        labels = {label for _, _, options in anime_browse.FILTER_GROUPS for _, label, _, _ in options}
        for wanted in ('Shōnen', 'Kodomomuke', 'Slice of Life', 'Suspense / Thriller', 'Isekai', 'Mahō Shōjo',
                       'Iyashikei', 'Gourmet / Cooking', 'Workplace', 'Reverse Harem', "Boys' Love", "Girls' Love"):
            self.assertIn(wanted, labels)

    def test_ecchi_is_only_for_melmehdi(self):
        def themes(username):
            row = next(g for g in anime_browse.filter_groups(username) if g['key'] == 'theme')
            return [key for key, _ in row['options']]
        self.assertIn('ecchi', themes('melmehdi'))
        self.assertIn('ecchi', themes('MelMehdi'))
        self.assertNotIn('ecchi', themes('someone'))
        self.assertNotIn('ecchi', themes(None))
        self.assertIn('isekai', themes('someone'))
        self.assertIsNone(anime_browse.check('', 'popular', {'theme': 'ecchi'}, 'melmehdi'))
        self.assertIn('theme', anime_browse.check('', 'popular', {'theme': 'ecchi'}, 'someone'))

    def test_card(self):
        card = anime_browse.card({'id': 21, 'format': 'OVA', 'seasonYear': None, 'startDate': {'year': 1999},
                                  'averageScore': 87, 'title': {'romaji': 'One Piece', 'english': None},
                                  'coverImage': {'large': 'l.jpg', 'extraLarge': 'xl.jpg'}})
        self.assertEqual(card, {'anilist_id': 21, 'title': 'One Piece', 'poster': 'xl.jpg', 'year': 1999,
                                'rating': 8.7, 'badge': 'OVA', 'url': '/anime/details/21'})


class RouteTests(unittest.TestCase):
    def setUp(self):
        import media_server
        self.app = media_server.app
        no_login = patch.dict(self.app.before_request_funcs, {None: []})  # the sign-in check is not under test
        no_login.start()
        self.addCleanup(no_login.stop)
        no_cache = patch.object(anime_browse.cache_manager, 'get', return_value=None)
        no_cache.start()
        self.addCleanup(no_cache.stop)

    def test_browse_returns_cards(self):
        media = [{'id': 5, 'format': 'TV', 'seasonYear': 2020, 'averageScore': 80,
                  'title': {'english': 'Show'}, 'coverImage': {'large': 'p.jpg'}}]
        with patch.object(anime_browse, '_fetch', return_value=(media, True)) as fetch:
            response = self.app.test_client().get('/api/anime/browse?format=tv&sort=popular&theme=isekai&page=1')
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.get_json(), {'has_more': True, 'items': [anime_browse.card(media[0])]})
        self.assertEqual(fetch.call_args[0][0]['tags'], ['Isekai'])

    def signed_in_as(self, username):
        def sign_in():
            from flask import g
            g.username = username
        hook = patch.dict(self.app.before_request_funcs, {None: [sign_in]})
        hook.start()
        self.addCleanup(hook.stop)

    def test_the_ecchi_filter_is_refused_to_other_users(self):
        self.signed_in_as('someone')
        self.assertEqual(self.app.test_client().get('/api/anime/browse?theme=ecchi').status_code, 400)

    def test_melmehdi_can_use_the_ecchi_filter(self):
        self.signed_in_as('melmehdi')
        with patch.object(anime_browse, '_fetch', return_value=([], False)) as fetch:
            response = self.app.test_client().get('/api/anime/browse?theme=ecchi')
        self.assertEqual(response.status_code, 200)
        self.assertEqual(fetch.call_args[0][0]['genres'], ['Ecchi'])

    def test_bad_filter_is_400_and_anilist_down_is_502(self):
        self.assertEqual(self.app.test_client().get('/api/anime/browse?genre=nope').status_code, 400)
        with patch.object(anime_browse, '_fetch', side_effect=anime_browse.BrowseError('down')):
            self.assertEqual(self.app.test_client().get('/api/anime/browse').status_code, 502)


if __name__ == '__main__':
    unittest.main()
