"""Competitions page data: per-competition fixtures, results, top scorers and team counts.

Provider answers are mocks; the store uses an in-memory SQLite database.
"""
import unittest
from datetime import datetime, timezone
from unittest.mock import Mock, patch

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from database import Base
from football_providers import FootballProviderError
from football_service import FootballFixturesService
from football_store import FootballStore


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
