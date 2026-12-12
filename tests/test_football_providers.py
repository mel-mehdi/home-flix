"""Phase 2: football data providers: limits, retries, saved copies, shared requests, sources, teams, events.

Every provider answer here is a mock; nothing reaches football-data.org or API-Football.
"""
import threading
import time
import unittest
from unittest.mock import Mock, patch

import football_providers
from config import api_config
from football_providers import (
    APIFootballProvider,
    FootballDataService,
    FootballProviderError,
    SlidingWindowLimiter,
    collect_sources,
    football_data_limiter,
    provider_health,
    reset_provider_state,
)
from football_service import (
    FootballFixturesService,
    normalize_football_data_match,
)


import football_providers  # noqa: E402

# Tests never read or write the saved provider answers in homeflix.db
football_providers.snapshot_store = None

def _response(status=200, payload=None, headers=None):
    response = Mock()
    response.status_code = status
    response.headers = headers or {}
    response.json.return_value = payload if payload is not None else {}
    if status >= 400:
        response.raise_for_status.side_effect = football_providers.requests.HTTPError(response=response)
    else:
        response.raise_for_status.return_value = None
    return response


class ProviderTestCase(unittest.TestCase):
    def setUp(self):
        reset_provider_state()
        self.key = patch.object(api_config, 'FOOTBALL_DATA_API_KEY', 'test-key')
        self.key.start()
        self.sleep = patch.object(football_providers.time, 'sleep')  # retries must not slow the suite
        self.sleep.start()

    def tearDown(self):
        self.sleep.stop()
        self.key.stop()
        reset_provider_state()


class FootballDataRetrievalTests(ProviderTestCase):
    def test_competitions_come_with_their_source_and_fetch_time(self):
        payload = {'competitions': [{'id': 2021, 'name': 'Premier League', 'plan': 'TIER_ONE'}]}
        with patch.object(football_providers.requests, 'get', return_value=_response(payload=payload)):
            with collect_sources() as sources:
                competitions = FootballDataService().competitions()

        self.assertEqual(competitions[0]['name'], 'Premier League')
        self.assertEqual(len(sources), 1)
        self.assertEqual(sources[0]['provider'], 'football-data')
        self.assertEqual(sources[0]['dataset'], 'competitions')
        self.assertFalse(sources[0]['stale'])
        self.assertTrue(sources[0]['fetchedAt'].endswith('Z'))

    def test_standings_are_retrieved(self):
        payload = {'standings': [{'type': 'TOTAL', 'table': [{'position': 1, 'team': {'name': 'Arsenal'}}]}]}
        with patch.object(football_providers.requests, 'get', return_value=_response(payload=payload)) as get:
            standings = FootballFixturesService(api_football=Mock(enabled=False)).standings('2021')

        self.assertEqual(standings['standings'][0]['table'][0]['team']['name'], 'Arsenal')
        self.assertTrue(get.call_args.args[0].endswith('/competitions/2021/standings'))

    def test_teams_are_retrieved_and_normalized(self):
        payload = {'teams': [{'id': 57, 'name': 'Arsenal FC', 'shortName': 'Arsenal', 'tla': 'ARS',
                              'crest': 'https://crests.football-data.org/57.png', 'founded': 1886,
                              'venue': 'Emirates Stadium', 'lastUpdated': '2026-11-01T10:00:00Z'}]}
        with patch.object(football_providers.requests, 'get', return_value=_response(payload=payload)) as get:
            teams = FootballFixturesService(api_football=Mock(enabled=False)).teams('2021')

        self.assertTrue(get.call_args.args[0].endswith('/competitions/2021/teams'))
        self.assertEqual(teams, [{
            'id': 'football-data:57', 'provider': 'football-data', 'competitionId': '2021',
            'name': 'Arsenal FC', 'shortName': 'Arsenal', 'tla': 'ARS',
            'crest': 'https://crests.football-data.org/57.png', 'venue': 'Emirates Stadium',
            'founded': 1886, 'lastUpdated': '2026-11-01T10:00:00Z',
        }])

    def test_api_football_teams_use_league_and_season(self):
        secondary = Mock(enabled=True)
        secondary.teams.return_value = [{'team': {'id': 33, 'name': 'Manchester United', 'code': 'MUN',
                                                  'logo': 'https://media.api-sports.io/football/teams/33.png'},
                                         'venue': {'name': 'Old Trafford'}}]
        teams = FootballFixturesService(football_data=Mock(), api_football=secondary).teams('api-football:39:2026')

        secondary.teams.assert_called_once_with(39, 2026)
        self.assertEqual((teams[0]['id'], teams[0]['shortName'], teams[0]['venue']),
                         ('api-football:33', 'MUN', 'Old Trafford'))

    def test_unknown_competition_identifier_is_rejected(self):
        with self.assertRaises(FootballProviderError) as raised:
            FootballFixturesService(football_data=Mock(), api_football=Mock(enabled=False)).teams('PL; drop')
        self.assertEqual(raised.exception.status_code, 400)

    def test_match_details_read_the_v4_answer_directly(self):
        payload = {'id': 501, 'status': 'FINISHED', 'utcDate': '2026-12-11T19:30:00Z',
                   'homeTeam': {'name': 'HSV'}, 'awayTeam': {'name': 'Schalke'}, 'competition': {'name': 'Bundesliga'},
                   'score': {'fullTime': {'home': 1, 'away': 3}}, 'lastUpdated': '2026-12-11T23:25:02Z'}
        with patch.object(football_providers.requests, 'get', return_value=_response(payload=payload)):
            match = FootballFixturesService(api_football=Mock(enabled=False)).match('football-data:501')

        self.assertEqual((match['id'], match['score'], match['lastUpdated'], match['source']),
                         ('football-data:501', {'home': 1, 'away': 3}, '2026-12-11T23:25:02Z', 'football-data'))

    def test_a_link_with_only_the_number_opens_the_football_data_match(self):
        payload = {'id': 501, 'status': 'TIMED', 'utcDate': '2026-12-13T19:30:00Z'}
        with patch.object(football_providers.requests, 'get', return_value=_response(payload=payload)) as get:
            match = FootballFixturesService(api_football=Mock(enabled=False)).match('501')
        self.assertEqual(match['id'], 'football-data:501')
        self.assertTrue(get.call_args.args[0].endswith('/matches/501'))

    def test_an_unknown_match_link_says_so(self):
        service = FootballFixturesService(football_data=Mock(), api_football=Mock(enabled=False))
        for bad in ('undefined', 'other:5', 'football-data:abc', ''):
            with self.assertRaises(FootballProviderError, msg=bad) as raised:
                service.match(bad)
            self.assertEqual(raised.exception.status_code, 404)
            self.assertIn('not valid', str(raised.exception))

    def test_goals_and_cards_become_events_when_the_plan_includes_them(self):
        match = normalize_football_data_match({
            'id': 9, 'status': 'FINISHED', 'utcDate': '2026-12-11T19:30:00Z',
            'homeTeam': {'id': 1, 'name': 'Home FC'}, 'awayTeam': {'id': 2, 'name': 'Away FC'},
            'competition': {'name': 'League'}, 'score': {'fullTime': {'home': 1, 'away': 0}},
            'goals': [{'minute': 61, 'type': 'REGULAR', 'team': {'id': 1, 'name': 'Home FC'},
                       'scorer': {'name': 'Scorer'}}],
            'bookings': [{'minute': 12, 'card': 'YELLOW', 'team': {'id': 2, 'name': 'Away FC'},
                          'player': {'name': 'Defender'}}],
        })
        self.assertEqual([(e['type'], e['minute'], e['playerName']) for e in match['events']],
                         [('card', 12, 'Defender'), ('goal', 61, 'Scorer')])

    def test_free_plan_match_without_events_has_an_empty_list(self):
        match = normalize_football_data_match({'id': 9, 'status': 'TIMED', 'utcDate': '2026-12-13T19:30:00Z'})
        self.assertEqual(match['events'], [])


class QuotaAndOutageTests(ProviderTestCase):
    def test_quota_exhaustion_waits_for_the_reset_then_fails_without_hammering(self):
        limited = _response(429, headers={'X-RequestCounter-Reset': '40'})
        with patch.object(football_providers.requests, 'get', return_value=limited) as get:
            with self.assertRaises(FootballProviderError) as raised:
                FootballDataService().competitions()

        self.assertEqual(raised.exception.status_code, 429)
        self.assertEqual(get.call_count, 1)  # a 40-second reset is longer than a page may wait
        self.assertFalse(football_data_limiter.acquire(max_wait=0))  # and no call is made before it

    def test_quota_exhaustion_serves_the_last_good_copy_marked_stale(self):
        good = _response(payload={'competitions': [{'id': 2021, 'name': 'Premier League'}]})
        limited = _response(429, headers={'X-RequestCounter-Reset': '40'})
        service = FootballDataService()
        with patch.object(football_providers.requests, 'get', side_effect=[good, limited]):
            first = service.competitions()
            football_providers.cache_manager.clear('football_data')  # the cached copy expires
            with collect_sources() as sources:
                second = service.competitions()

        self.assertEqual(second, first)
        self.assertTrue(sources[0]['stale'])
        self.assertIn('limit', sources[0]['error'])

    def test_provider_downtime_is_retried_with_growing_waits(self):
        responses = [_response(503), _response(502), _response(payload={'competitions': []})]
        with patch.object(football_providers.requests, 'get', side_effect=responses) as get:
            FootballDataService().competitions()

        self.assertEqual(get.call_count, 3)
        waits = [call.args[0] for call in football_providers.time.sleep.call_args_list]
        self.assertEqual(len(waits), 2)
        self.assertLess(waits[0], waits[1])
        self.assertEqual(provider_health.snapshot('football-data')['status'], 'ok')

    def test_provider_down_with_no_saved_copy_reports_the_failure(self):
        with patch.object(football_providers.requests, 'get', return_value=_response(503)) as get:
            with self.assertRaises(FootballProviderError) as raised:
                FootballDataService().competitions()

        self.assertEqual(get.call_count, 3)
        self.assertEqual(raised.exception.status_code, 503)
        health = provider_health.snapshot('football-data')
        self.assertEqual((health['status'], health['consecutiveFailures']), ('degraded', 1))

    def test_network_failure_is_retried(self):
        error = football_providers.requests.ConnectionError('offline')
        with patch.object(football_providers.requests, 'get',
                          side_effect=[error, _response(payload={'competitions': []})]) as get:
            FootballDataService().competitions()
        self.assertEqual(get.call_count, 2)

    def test_client_errors_are_not_retried(self):
        with patch.object(football_providers.requests, 'get', return_value=_response(403)) as get:
            with self.assertRaises(FootballProviderError) as raised:
                FootballDataService().competitions()
        self.assertEqual((get.call_count, raised.exception.status_code), (1, 403))

    def test_api_football_quota_message_is_a_429(self):
        quota = _response(payload={'errors': {'requests': 'You have reached the request limit for the day'},
                                   'response': []})
        with patch.object(api_config, 'API_FOOTBALL_ENABLED', True), \
                patch.object(api_config, 'API_FOOTBALL_KEY', 'test-key'), \
                patch.object(APIFootballProvider, '_reserve_daily_request'), \
                patch.object(football_providers.requests, 'get', return_value=quota):
            with self.assertRaises(FootballProviderError) as raised:
                APIFootballProvider().competitions()
        self.assertEqual(raised.exception.status_code, 429)

    def test_api_football_daily_budget_stops_calls_before_they_are_made(self):
        def budget_used():
            raise FootballProviderError('API-Football daily request budget reached', 429)
        with patch.object(api_config, 'API_FOOTBALL_ENABLED', True), \
                patch.object(api_config, 'API_FOOTBALL_KEY', 'test-key'), \
                patch.object(APIFootballProvider, '_reserve_daily_request', side_effect=budget_used), \
                patch.object(football_providers.requests, 'get') as get:
            with self.assertRaises(FootballProviderError):
                APIFootballProvider().live_fixtures()
        get.assert_not_called()


class RateLimitAndSharingTests(ProviderTestCase):
    def test_limiter_allows_ten_calls_a_minute(self):
        limiter = SlidingWindowLimiter(limit=10, window=60)
        self.assertTrue(all(limiter.acquire(max_wait=0) for _ in range(10)))
        self.assertFalse(limiter.acquire(max_wait=0))
        self.assertEqual(limiter.used(), 10)

    def test_full_limiter_means_no_upstream_call(self):
        for _ in range(football_data_limiter.limit):
            football_data_limiter.acquire(max_wait=0)
        with patch.object(football_providers.requests, 'get') as get, \
                patch.object(football_data_limiter, 'acquire', return_value=False):
            with self.assertRaises(FootballProviderError) as raised:
                FootballDataService().competitions()
        get.assert_not_called()
        self.assertEqual(raised.exception.status_code, 429)

    def test_simultaneous_identical_requests_share_one_upstream_call(self):
        def slow_get(*_args, **_kwargs):
            time.sleep(0.2)
            return _response(payload={'competitions': [{'id': 1}]})
        results = []
        self.sleep.stop()  # this test needs the real sleep
        try:
            with patch.object(football_providers.requests, 'get', side_effect=slow_get) as get:
                threads = [threading.Thread(target=lambda: results.append(FootballDataService().competitions()))
                           for _ in range(5)]
                for thread in threads:
                    thread.start()
                for thread in threads:
                    thread.join()
        finally:
            self.sleep.start()
        self.assertEqual(get.call_count, 1)
        self.assertEqual(len(results), 5)


if __name__ == '__main__':
    unittest.main()
