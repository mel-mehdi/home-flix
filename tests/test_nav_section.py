"""The top nav underlines Anime, not TV Shows, on an anime's series and season pages."""
import contextlib
import re
import unittest
from unittest.mock import MagicMock, patch

ANIME = {'genres': [{'id': 16, 'name': 'Animation'}], 'original_language': 'ja'}
DRAMA = {'genres': [{'id': 18, 'name': 'Drama'}], 'original_language': 'en'}


class NavSectionTests(unittest.TestCase):
    def setUp(self):
        import media_server
        self.media_server = media_server
        self.app = media_server.app
        no_login = patch.dict(self.app.before_request_funcs, {None: []})  # the sign-in check is not under test
        no_login.start()
        self.addCleanup(no_login.stop)
        db = MagicMock()
        db.get_tvshow_by_imdb_id.return_value = None  # not in the catalogue: built from TMDB
        db.get_my_list.return_value = []
        empty_db = patch.object(media_server, '_user_db', lambda: contextlib.nullcontext(db))
        empty_db.start()
        self.addCleanup(empty_db.stop)

    def active_link(self, url, show):
        def tmdb(url, params):
            if '/find/' in url:
                return {'tv_results': [{'id': 1, 'name': 'Some show'}]}
            if '/season/' in url:
                return {'name': 'Season 2', 'episodes': []}
            return dict(show, name='Some show', seasons=[], vote_average=7.5, vote_count=10, popularity=1.0)

        with patch.object(self.media_server, 'get_cached_tmdb_data', side_effect=tmdb):
            response = self.app.test_client().get(url)
        self.assertEqual(response.status_code, 200)
        nav = response.get_data(as_text=True).split('<nav class="main-nav">', 1)[1].split('</nav>', 1)[0]
        return re.findall(r'class="nav-link active">([^<]+)<', nav)

    def test_anime_season_page_underlines_anime(self):
        self.assertEqual(self.active_link('/series/tt1/season/2', ANIME), ['Anime'])

    def test_anime_series_page_underlines_anime(self):
        self.assertEqual(self.active_link('/series/tt1', ANIME), ['Anime'])

    def test_other_shows_still_underline_tv_shows(self):
        self.assertEqual(self.active_link('/series/tt1/season/2', DRAMA), ['TV Shows'])
        self.assertEqual(self.active_link('/series/tt1', DRAMA), ['TV Shows'])


if __name__ == '__main__':
    unittest.main()
