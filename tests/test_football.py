import unittest
from datetime import datetime, timezone
from unittest.mock import Mock, patch

import football_providers
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from config import api_config
from database import ProviderApiUsage
from football_providers import (
    APIFootballProvider,
    FootballDataService,
    FootballProviderError,
    ScoreBatProvider,
)
from football_service import (
    FootballFixturesService,
    MatchAvailabilityService,
    normalize_football_data_match,
)
from utils import cache_manager


import football_providers  # noqa: E402

# Tests never read or write the saved provider answers in homeflix.db
football_providers.snapshot_store = None

class FootballNormalizationTests(unittest.TestCase):
    def test_live_fixture_is_normalized_without_playback(self):
        match = normalize_football_data_match({
            'id': 42,
            'status': 'IN_PLAY',
            'utcDate': '2026-12-06T19:00:00Z',
            'homeTeam': {'id': 1, 'name': 'Home FC'},
            'awayTeam': {'id': 2, 'name': 'Away FC'},
            'competition': {'id': 3, 'name': 'Example League'},
            'score': {'fullTime': {'home': 1, 'away': 0}},
        })

        self.assertEqual(match['id'], 'football-data:42')
        self.assertEqual(match['status'], 'LIVE')
        self.assertEqual(match['score'], {'home': 1, 'away': 0})
        self.assertEqual(match['playback']['available'], False)
        self.assertEqual(match['videos'], [])

    def test_missing_football_data_key_fails_without_network_access(self):
        with patch.object(api_config, 'FOOTBALL_DATA_API_KEY', ''):
            with patch.object(football_providers.requests, 'get') as request:
                with self.assertRaises(FootballProviderError) as error:
                    FootballDataService().competitions()

        self.assertEqual(error.exception.status_code, 503)
        request.assert_not_called()

    def test_football_data_fixtures_are_cached(self):
        cache_manager.clear('football_data')
        responses = []
        for match_id in (42, 43):
            response = Mock()
            response.status_code = 200
            response.raise_for_status.return_value = None
            response.json.return_value = {'matches': [{'id': match_id}]}
            responses.append(response)
        with patch.object(api_config, 'FOOTBALL_DATA_API_KEY', 'test-key'):
            with patch.object(football_providers.requests, 'get', side_effect=responses) as request:
                service = FootballDataService()
                first = service.matches('2026-12-01', '2026-12-14')
                second = service.matches('2026-12-01', '2026-12-14')

        self.assertEqual(first, [{'id': 42}, {'id': 43}])
        self.assertEqual(second, first)
        self.assertEqual(request.call_count, 2)
        self.assertEqual(
            [call.kwargs['params'] for call in request.call_args_list],
            [
                {'dateFrom': '2026-12-01', 'dateTo': '2026-12-11'},
                {'dateFrom': '2026-12-11', 'dateTo': '2026-12-14'},
            ],
        )

    def test_fixture_windows_share_one_provider_query_shape(self):
        provider = Mock()
        provider.matches.return_value = [{
            'id': 42,
            'status': 'SCHEDULED',
            'utcDate': '2026-12-07T19:00:00Z',
            'homeTeam': {'name': 'Home FC'},
            'awayTeam': {'name': 'Away FC'},
            'competition': {'name': 'Example League'},
        }]
        service = FootballFixturesService(football_data=provider, api_football=Mock(enabled=False))

        service.matches('live')
        service.matches('upcoming')
        service.matches('recent')

        # Each window asks for the shared 14-day range plus yesterday-to-tomorrow on its own
        self.assertEqual(provider.matches.call_count, 6)
        self.assertEqual(len({call.args for call in provider.matches.call_args_list}), 2)

    def test_newest_copy_of_a_match_wins_over_a_stale_long_range_answer(self):
        stale = {
            'id': 7, 'status': 'TIMED', 'utcDate': '2026-12-11T19:30:00Z', 'lastUpdated': '2026-12-11T00:20:34Z',
            'homeTeam': {'name': 'HSV'}, 'awayTeam': {'name': 'Schalke'}, 'competition': {'name': 'Bundesliga'},
            'score': {'fullTime': {'home': None, 'away': None}},
        }
        fresh = dict(stale, status='FINISHED', lastUpdated='2026-12-11T23:25:02Z',
                     score={'fullTime': {'home': 1, 'away': 3}})
        provider = Mock()
        provider.matches.side_effect = lambda date_from, date_to, **_options: (
            [fresh] if (date_from, date_to) == ('2026-12-11', '2026-12-13') else [stale])
        service = FootballFixturesService(football_data=provider, api_football=Mock(enabled=False))

        with patch('football_service.datetime') as clock:
            clock.now.return_value = datetime(2026, 12, 12, 0, 30, tzinfo=timezone.utc)
            clock.fromisoformat.side_effect = datetime.fromisoformat
            recent = service.matches('recent')
            upcoming = service.matches('upcoming')

        self.assertEqual([(m['status'], m['score']) for m in recent], [('FINISHED', {'home': 1, 'away': 3})])
        self.assertEqual(upcoming, [])

    def test_match_past_its_kickoff_is_not_listed_as_upcoming(self):
        def fixture(match_id, kickoff):
            return {'id': match_id, 'status': 'TIMED', 'utcDate': kickoff,
                    'homeTeam': {'name': 'Home FC'}, 'awayTeam': {'name': 'Away FC'},
                    'competition': {'name': 'Example League'}}
        provider = Mock()
        provider.matches.return_value = [
            fixture(1, '2026-12-11T19:30:00Z'),   # five hours ago
            fixture(2, '2026-12-12T00:20:00Z'),   # ten minutes ago: kickoff may be running late
            fixture(3, '2026-12-12T15:00:00Z'),   # later today
        ]
        service = FootballFixturesService(football_data=provider, api_football=Mock(enabled=False))

        with patch('football_service.datetime') as clock:
            clock.now.return_value = datetime(2026, 12, 12, 0, 30, tzinfo=timezone.utc)
            clock.fromisoformat.side_effect = datetime.fromisoformat
            upcoming = service.matches('upcoming')

        self.assertEqual([m['id'] for m in upcoming], ['football-data:2', 'football-data:3'])

    def test_api_football_competitions_are_namespaced(self):
        primary = Mock()
        primary.competitions.return_value = []
        secondary = Mock(enabled=True)
        secondary.competitions.return_value = [{
            'league': {'id': 39, 'name': 'Premier League'},
            'country': {'name': 'England'},
            'seasons': [{'year': 2026, 'current': True, 'start': '2026-08-01', 'end': '2027-05-31'}],
        }]
        service = FootballFixturesService(football_data=primary, api_football=secondary)

        competitions = service.competitions()

        self.assertEqual(competitions[0]['id'], 'api-football:39:2026')
        self.assertEqual(competitions[0]['provider'], 'api-football')

    def test_api_football_match_details_include_events_lineups_and_statistics(self):
        primary = Mock()
        secondary = Mock(enabled=True)
        secondary.match_details.return_value = {
            'fixture': {
                'fixture': {'id': 42, 'date': '2026-12-06T19:00:00Z', 'status': {'short': '1H'}},
                'teams': {'home': {'name': 'Home FC'}, 'away': {'name': 'Away FC'}},
                'goals': {'home': 1, 'away': 0},
                'league': {'id': 39, 'name': 'Example League'},
            },
            'events': [{'type': 'Goal', 'detail': 'Normal Goal', 'time': {'elapsed': 23, 'extra': None},
                        'team': {'id': 1, 'name': 'Home FC'}, 'player': {'name': 'A. Striker'}}],
            'lineups': [{'team': {'name': 'Home FC'}}],
            'statistics': [{'team': {'name': 'Home FC'}}],
        }
        service = FootballFixturesService(football_data=primary, api_football=secondary)

        match = service.match('api-football:42')

        self.assertEqual(match['status'], 'LIVE')
        self.assertEqual(match['events'], [{
            'type': 'goal', 'detail': 'Normal Goal', 'minute': 23, 'extraMinute': None,
            'teamId': 1, 'teamName': 'Home FC', 'playerName': 'A. Striker',
        }])
        self.assertEqual(match['lineups'][0]['team']['name'], 'Home FC')
        self.assertEqual(match['statistics'][0]['team']['name'], 'Home FC')
        self.assertFalse(match['playback']['available'])

    def test_scorebat_feed_keeps_only_official_embeds_and_is_not_live(self):
        cache_manager.clear('scorebat')
        response = Mock()
        response.raise_for_status.return_value = None
        response.json.return_value = {
            'response': [{
                'title': 'Historic match',
                'competition': {'name': 'Example League'},
                'side1': {'name': 'Home FC'},
                'side2': {'name': 'Away FC'},
                'date': '2026-11-20T18:00:00Z',
                'url': 'https://www.scorebat.com/historic-match/',
                'thumbnail': 'https://cdn.scorebat.com/image.jpg',
                'embed': (
                    '<iframe src="https://www.scorebat.com/embed/historic-match/?token=sample&amp;autoplay=true"></iframe>'
                    '<iframe src="https://bad.example/embed/"></iframe>'
                ),
            }],
        }
        with patch.object(football_providers.requests, 'get', return_value=response):
            videos = ScoreBatProvider().feed()

        self.assertEqual(len(videos), 1)
        self.assertEqual(videos[0]['contentType'], 'historical_highlight')
        self.assertFalse(videos[0]['isLive'])
        self.assertEqual(
            videos[0]['embedUrl'],
            'https://www.scorebat.com/embed/historic-match/?token=sample&autoplay=true',
        )
        self.assertEqual(videos[0]['url'], 'https://www.scorebat.com/historic-match/')

    def test_scorebat_token_uses_token_feed_and_stays_out_of_errors(self):
        cache_manager.clear('scorebat')
        response = Mock(status_code=401)
        response.raise_for_status.side_effect = football_providers.requests.HTTPError(
            'Unauthorized for url: https://www.scorebat.com/video-api/v3/feed/?token=secret-test-token',
            response=response)
        with patch.object(api_config, 'SCOREBAT_TOKEN', 'secret-test-token'), \
                patch.object(football_providers.requests, 'get', return_value=response) as get:
            with self.assertRaises(FootballProviderError) as error:
                ScoreBatProvider().feed()

        self.assertEqual(get.call_args.args[0], football_providers.SCOREBAT_TOKEN_FEED_URL)
        self.assertEqual(get.call_args.kwargs['params'], {'token': 'secret-test-token'})
        self.assertNotIn('secret-test-token', str(error.exception))
        self.assertIsNone(error.exception.__cause__)
        self.assertTrue(error.exception.__suppress_context__)

    def test_scorebat_without_token_uses_free_feed(self):
        cache_manager.clear('scorebat')
        response = Mock()
        response.raise_for_status.return_value = None
        response.json.return_value = {'response': []}
        with patch.object(api_config, 'SCOREBAT_TOKEN', ''), \
                patch.object(football_providers.requests, 'get', return_value=response) as get:
            self.assertEqual(ScoreBatProvider().feed(), [])

        self.assertEqual(get.call_args.args[0], football_providers.SCOREBAT_FREE_FEED_URL)
        self.assertIsNone(get.call_args.kwargs['params'])

    def test_scorebat_upstream_denial_is_reported_as_gateway_failure(self):
        cache_manager.clear('scorebat')
        response = Mock(status_code=403)
        response.raise_for_status.side_effect = football_providers.requests.HTTPError(response=response)
        with patch.object(football_providers.requests, 'get', return_value=response):
            with self.assertRaises(FootballProviderError) as error:
                ScoreBatProvider().feed()

        self.assertEqual(error.exception.status_code, 502)
        self.assertIn('upstream HTTP 403', str(error.exception))

    def test_unavailable_match_playback_has_official_links_only(self):
        availability = MatchAvailabilityService().availability({'status': 'LIVE'})

        self.assertFalse(availability['available'])
        self.assertFalse(availability['embedAllowed'])
        self.assertEqual(
            {link['provider'] for link in availability['officialViewingLinks']},
            {'fifa-plus', 'uefa-tv', 'snrt-live'},
        )

    def test_api_football_is_disabled_without_explicit_opt_in(self):
        with patch.object(api_config, 'API_FOOTBALL_ENABLED', False):
            with patch.object(api_config, 'API_FOOTBALL_KEY', 'not-used'):
                provider = APIFootballProvider()
                with patch.object(football_providers.requests, 'get') as request:
                    self.assertEqual(provider.live_fixtures(), [])

        request.assert_not_called()

    def test_api_football_daily_budget_is_shared_and_enforced(self):
        engine = create_engine('sqlite:///:memory:')
        ProviderApiUsage.__table__.create(engine)
        sessions = sessionmaker(bind=engine)
        provider = APIFootballProvider()

        with patch('football_providers.get_db', side_effect=sessions):
            with patch('football_providers.close_db', side_effect=lambda db: db.close()):
                for _ in range(provider.DAILY_REQUEST_CAP):
                    provider._reserve_daily_request()
                with self.assertRaises(FootballProviderError) as error:
                    provider._reserve_daily_request()

        self.assertEqual(error.exception.status_code, 429)
        db = sessions()
        try:
            row = db.query(ProviderApiUsage).one()
            self.assertEqual(row.request_count, provider.DAILY_REQUEST_CAP)
        finally:
            db.close()
            engine.dispose()


if __name__ == '__main__':
    unittest.main()
