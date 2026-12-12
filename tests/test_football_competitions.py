"""Competitions page data: per-competition fixtures, results, top scorers and team counts.

Provider answers are mocks; the store uses an in-memory SQLite database.
"""
import unittest
from datetime import datetime, timedelta, timezone
from unittest.mock import Mock, patch

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from database import Base
from football_providers import FootballProviderError
from football_service import FootballFixturesService
from football_store import FootballStore


import football_providers  # noqa: E402

# Tests never read or write the saved provider answers in homeflix.db
football_providers.snapshot_store = None

def fixture(match_id, kickoff, status='TIMED', score=None):
    return {'id': match_id, 'status': status, 'utcDate': kickoff,
            'homeTeam': {'name': 'Home FC'}, 'awayTeam': {'name': 'Away FC'},
            'competition': {'id': 2021, 'name': 'Premier League'},
            'score': {'fullTime': score or {'home': None, 'away': None}}}


class CompetitionMatchesTests(unittest.TestCase):
    def setUp(self):
        self.provider = Mock()
        self.service = FootballFixturesService(football_data=self.provider, api_football=Mock(enabled=False))
        clock = patch('football_service.datetime')
        mocked = clock.start()
        mocked.now.return_value = datetime(2026, 12, 12, 12, 0, tzinfo=timezone.utc)
        mocked.fromisoformat.side_effect = datetime.fromisoformat
        self.addCleanup(clock.stop)

    def test_upcoming_are_the_next_ones_in_kickoff_order(self):
        self.provider.competition_matches.return_value = [
            fixture(3, '2026-12-20T15:00:00Z'), fixture(1, '2026-12-12T15:00:00Z'),
            fixture(9, '2026-12-11T15:00:00Z'),  # yesterday, still "scheduled" upstream
            fixture(2, '2026-12-13T15:00:00Z'),
        ]
        matches = self.service.competition_matches('2021', 'upcoming', limit=2)
        self.provider.competition_matches.assert_called_once_with(2021, 'SCHEDULED,TIMED')
        self.assertEqual([m['id'] for m in matches], ['football-data:1', 'football-data:2'])

    def test_recent_are_the_latest_finished_newest_first(self):
        self.provider.competition_matches.return_value = [
            fixture(1, '2026-12-05T15:00:00Z', 'FINISHED', {'home': 1, 'away': 0}),
            fixture(2, '2026-12-06T15:00:00Z', 'FINISHED', {'home': 2, 'away': 2}),
        ]
        matches = self.service.competition_matches('2021', 'recent')
        self.provider.competition_matches.assert_called_once_with(2021, 'FINISHED')
        self.assertEqual([(m['id'], m['score']) for m in matches],
                         [('football-data:2', {'home': 2, 'away': 2}), ('football-data:1', {'home': 1, 'away': 0})])

    def test_unsupported_competitions_and_kinds_are_refused(self):
        with self.assertRaises(FootballProviderError) as raised:
            self.service.competition_matches('api-football:39:2026', 'upcoming')
        self.assertEqual(raised.exception.status_code, 404)
        with self.assertRaises(FootballProviderError) as raised:
            self.service.competition_matches('2021', 'everything')
        self.assertEqual(raised.exception.status_code, 400)

    def test_top_scorers_are_normalized(self):
        self.provider.scorers.return_value = {'scorers': [{
            'player': {'name': 'Erling Haaland', 'nationality': 'Norway'},
            'team': {'id': 65, 'name': 'Manchester City FC', 'shortName': 'Man City', 'crest': 'https://crests.test/65.png'},
            'playedMatches': 14, 'goals': 12, 'assists': None, 'penalties': 1,
        }]}
        self.assertEqual(self.service.scorers('2021'), [{
            'playerName': 'Erling Haaland', 'nationality': 'Norway',
            'team': {'id': 65, 'name': 'Manchester City FC', 'shortName': 'Man City', 'crest': 'https://crests.test/65.png'},
            'goals': 12, 'assists': None, 'penalties': 1, 'playedMatches': 14,
        }])

    def test_a_competition_without_scorers_reports_the_provider_answer(self):
        self.provider.scorers.side_effect = FootballProviderError('football-data.org rejected the request', 404)
        with self.assertRaises(FootballProviderError) as raised:
            self.service.scorers('2018')
        self.assertEqual(raised.exception.status_code, 404)


class TeamCountTests(unittest.TestCase):
    def setUp(self):
        engine = create_engine('sqlite://', connect_args={'check_same_thread': False}, poolclass=StaticPool)
        Base.metadata.create_all(engine)
        self.store = FootballStore(session_factory=sessionmaker(bind=engine), save_interval=0)

    def test_cards_get_the_saved_team_count_and_unknown_stays_empty(self):
        self.store.save_teams('2021', [{'id': f'football-data:{n}', 'name': f'Team {n}'} for n in range(20)])
        provider = Mock()
        provider.competitions.return_value = [{'id': 2021, 'name': 'Premier League'},
                                              {'id': 2001, 'name': 'UEFA Champions League'}]
        service = FootballFixturesService(football_data=provider, api_football=Mock(enabled=False), store=self.store)
        with patch('football_service.threading.Thread') as thread:
            competitions = service.competitions()

        self.assertEqual({c['id']: c['teamCount'] for c in competitions}, {2021: 20, 2001: None})
        thread.assert_called_once()  # fetches the missing count in the background
        thread.return_value.start.assert_called_once()

    def test_without_a_database_nothing_runs_in_the_background(self):
        provider = Mock()
        provider.competitions.return_value = [{'id': 2021, 'name': 'Premier League'}]
        service = FootballFixturesService(football_data=provider, api_football=Mock(enabled=False))
        with patch('football_service.threading.Thread') as thread:
            competitions = service.competitions()
        self.assertIsNone(competitions[0]['teamCount'])
        thread.assert_not_called()


if __name__ == '__main__':
    unittest.main()


class SavedAnswerTests(unittest.TestCase):
    """Every provider answer is also saved in the database and served from there when needed."""

    def setUp(self):
        from config import api_config
        engine = create_engine('sqlite://', connect_args={'check_same_thread': False}, poolclass=StaticPool)
        Base.metadata.create_all(engine)
        self.store = FootballStore(session_factory=sessionmaker(bind=engine), save_interval=0)
        football_providers.reset_provider_state()
        for patcher in (patch.object(football_providers, 'snapshot_store', self.store),
                        patch.object(api_config, 'FOOTBALL_DATA_API_KEY', 'test-key'),
                        patch.object(football_providers.time, 'sleep')):
            patcher.start()
            self.addCleanup(patcher.stop)
        self.addCleanup(football_providers.reset_provider_state)

    @staticmethod
    def answer(status=200, payload=None):
        response = Mock(status_code=status, headers={})
        response.json.return_value = payload or {}
        if status >= 400:
            response.raise_for_status.side_effect = football_providers.requests.HTTPError(response=response)
        return response

    def standings(self):
        return football_providers.FootballDataService().standings(2021)

    def test_after_a_restart_a_recent_saved_answer_needs_no_call(self):
        table = {'standings': [{'type': 'TOTAL', 'table': [{'position': 1, 'team': {'name': 'Arsenal'}}]}]}
        with patch.object(football_providers.requests, 'get', return_value=self.answer(payload=table)) as get:
            self.standings()
            football_providers.reset_provider_state()  # a restart: memory is empty, the database is not
            again = self.standings()
        self.assertEqual(get.call_count, 1)
        self.assertEqual(again, table)

    def test_limit_reached_serves_the_saved_answer_marked_stale(self):
        table = {'standings': [{'type': 'TOTAL', 'table': [{'position': 1, 'team': {'name': 'Arsenal'}}]}]}
        old = (datetime.utcnow() - timedelta(days=2)).replace(microsecond=0).isoformat() + 'Z'
        self.store.save_snapshot("football_data:competitions/2021/standings?[]", 'football-data', 'standings',
                                 table, old)
        with patch.object(football_providers.requests, 'get', return_value=self.answer(429)):
            with football_providers.collect_sources() as sources:
                served = self.standings()
        self.assertEqual(served, table)
        self.assertTrue(sources[0]['stale'])
        self.assertEqual(sources[0]['fetchedAt'], old)

    def test_nothing_saved_and_limit_reached_is_a_429(self):
        with patch.object(football_providers.requests, 'get', return_value=self.answer(429)):
            with self.assertRaises(FootballProviderError) as raised:
                self.standings()
        self.assertEqual(raised.exception.status_code, 429)

    def test_a_404_is_not_asked_again(self):
        with patch.object(football_providers.requests, 'get', return_value=self.answer(404)) as get:
            for _ in range(3):
                with self.assertRaises(FootballProviderError) as raised:
                    football_providers.FootballDataService().standings(2018)
                self.assertEqual(raised.exception.status_code, 404)
        self.assertEqual(get.call_count, 1)

    def test_live_scores_are_never_a_saved_copy(self):
        provider = Mock()

        def stale_matches(*_args, **_kwargs):
            football_providers.note_source('football-data', 'matches', '2026-12-10T10:00:00Z', stale=True,
                                           error='request limit reached')
            return [fixture(1, '2026-12-12T11:30:00Z', 'IN_PLAY', {'home': 1, 'away': 0})]
        provider.matches.side_effect = stale_matches
        service = FootballFixturesService(football_data=provider, api_football=Mock(enabled=False))
        with self.assertRaises(FootballProviderError) as raised:
            service.matches('live')
        self.assertEqual(raised.exception.status_code, 503)
