"""The next-episode line on details pages: TMDB's numbering, TVmaze's time."""
import time
import unittest
from datetime import datetime, timedelta, timezone
from unittest.mock import MagicMock, patch

import requests

import media_server
import tvmaze_api
from utils import cache_manager


def day(offset):
    return (datetime.now(timezone.utc).date() + timedelta(days=offset)).isoformat()


def answer(payload, status=200):
    response = MagicMock(status_code=status)
    response.json.return_value = payload
    return response


SHOW = {'url': 'https://www.tvmaze.com/shows/1', '_links': {
    'nextepisode': {'href': 'https://api.tvmaze.com/episodes/9'}}}
EPISODE = {'airdate': '2030-01-02', 'airtime': '20:00', 'airstamp': '2030-01-03T01:00:00+00:00'}


class TvMazeTests(unittest.TestCase):
    def ask(self, *answers, **ids):
        with patch.object(tvmaze_api.requests, 'get', side_effect=answers) as get:
            return tvmaze_api.next_episode(**ids), get

    def test_date_and_time(self):
        found, _ = self.ask(answer(SHOW), answer(EPISODE), imdb_id='tt1')
        self.assertEqual(found, {'date': '2030-01-02', 'airs_at': '2030-01-03T01:00:00+00:00',
                                 'url': 'https://www.tvmaze.com/shows/1'})

    def test_no_time_when_only_the_day_is_known(self):
        found, _ = self.ask(answer(SHOW), answer({**EPISODE, 'airtime': ''}), imdb_id='tt1')
        self.assertIsNone(found['airs_at'])

    def test_falls_back_to_the_tvdb_id(self):
        found, get = self.ask(answer(None, 404), answer(SHOW), answer(EPISODE), imdb_id='tt1', tvdb_id=5)
        self.assertEqual(found['date'], '2030-01-02')
        self.assertEqual(get.call_args_list[1].kwargs['params'], {'thetvdb': 5})

    def test_nothing_known(self):
        self.assertIsNone(self.ask(answer({'_links': {}}), imdb_id='tt1')[0])
        self.assertIsNone(self.ask()[0])

    def test_never_follows_a_link_to_another_site(self):
        show = {'_links': {'nextepisode': {'href': 'http://169.254.169.254/x'}}}
        found, get = self.ask(answer(show), imdb_id='tt1')
        self.assertIsNone(found)
        self.assertEqual(get.call_count, 1)


class NextEpisodeTests(unittest.TestCase):
    def setUp(self):
        no_login = patch.dict(media_server.app.before_request_funcs, {None: []})
        no_login.start()
        self.addCleanup(no_login.stop)
        cache_manager.clear('next_episode')
        self.addCleanup(cache_manager.clear, 'next_episode')
        self.client = media_server.app.test_client()

    def test_tmdb_upcoming_past_and_missing(self):
        upcoming = {'air_date': day(3), 'season_number': 2, 'episode_number': 5}
        self.assertEqual(media_server._tmdb_next_episode({'next_episode_to_air': upcoming})['label'], 'S2 E5')
        for episode in ({**upcoming, 'air_date': day(-5)}, {**upcoming, 'air_date': None}, None):
            self.assertIsNone(media_server._tmdb_next_episode({'next_episode_to_air': episode}))

    def test_anilist_upcoming_and_past(self):
        now = int(time.time())
        found = media_server._anilist_next_episode({'next_airing': {'airingAt': now + 9000, 'episode': 4}})
        self.assertEqual(found['label'], 'Episode 4')
        self.assertIsNone(media_server._anilist_next_episode({'next_airing': {'airingAt': now - 9, 'episode': 4}}))
        self.assertIsNone(media_server._anilist_next_episode({}))

    def test_api_remembers_answers_but_not_failures(self):
        with patch.object(media_server, 'get_cached_tmdb_data', return_value={'imdb_id': 'tt1'}), \
                patch.object(tvmaze_api, 'next_episode') as lookup:
            lookup.side_effect = tvmaze_api.TvMazeError('down')
            self.assertEqual(self.client.get('/api/next-episode/1').status_code, 502)
            lookup.side_effect = None
            lookup.return_value = None
            for _ in range(2):
                self.assertEqual(self.client.get('/api/next-episode/1').get_json(), {'episode': None})
            self.assertEqual(lookup.call_count, 2)

    def test_season_page_shows_it(self):
        upcoming = {'air_date': day(3), 'season_number': 2, 'episode_number': 5}
        show = {'name': 'Show', 'next_episode_to_air': upcoming}
        with patch.object(media_server, '_user_db') as db, \
                patch.object(media_server, 'get_cached_tmdb_data', side_effect=lambda url, params='': (
                    {'tv_results': [{'id': 7, 'name': 'Show'}]} if '/find/' in url
                    else {'name': 'Season 2', 'episodes': []} if '/season/' in url else show)):
            db.return_value.__enter__.return_value.get_tvshow_by_imdb_id.return_value = None
            html = self.client.get('/series/tt1/season/2').get_data(as_text=True)
        self.assertIn('data-label="S2 E5"', html)
        self.assertIn('data-lookup="/api/next-episode/7"', html)
        self.assertRegex(html, r'next-episode\.js\?v=\d+')

    def test_popup_gets_it(self):
        upcoming = {'air_date': day(3), 'season_number': 2, 'episode_number': 5}
        with patch.object(media_server, '_user_db') as db, \
                patch.object(media_server, 'get_cached_tmdb_data', return_value={'next_episode_to_air': upcoming}):
            store = db.return_value.__enter__.return_value
            store.get_my_list.return_value = []
            store.get_tvshow_by_imdb_id.return_value = MagicMock(tmdb_id=7, to_dict=lambda: {'title': 'Show'})
            item = self.client.get('/api/title_info/series/tt1').get_json()['item']
        self.assertEqual(item['next_episode']['label'], 'S2 E5')

    def test_network_error_becomes_tvmaze_error(self):
        with patch.object(tvmaze_api.requests, 'get', side_effect=requests.ConnectionError):
            with self.assertRaises(tvmaze_api.TvMazeError):
                tvmaze_api.next_episode('tt1')


if __name__ == '__main__':
    unittest.main()
