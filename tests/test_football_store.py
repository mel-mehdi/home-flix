"""Phase 3: saved football data. Uses an in-memory SQLite database, never homeflix.db."""
import unittest
from datetime import date, datetime, timezone
from unittest.mock import Mock, patch

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from database import Base, FootballMatch, FootballMatchEvent, FootballStream, FootballSyncLog
from football_providers import FootballProviderError, collect_sources
from football_service import FootballFixturesService, normalize_football_data_match
from football_store import FootballStore


import football_providers  # noqa: E402

# Tests never read or write the saved provider answers in homeflix.db
football_providers.snapshot_store = None

def raw_match(match_id, kickoff, status='TIMED', updated='2026-12-11T10:00:00Z', score=None, goals=None):
    return {'id': match_id, 'status': status, 'utcDate': kickoff, 'lastUpdated': updated,
            'homeTeam': {'id': 1, 'name': 'Home FC'}, 'awayTeam': {'id': 2, 'name': 'Away FC'},
            'competition': {'id': 2021, 'name': 'Premier League'},
            'score': {'fullTime': score or {'home': None, 'away': None}}, 'goals': goals or []}


class StoreTestCase(unittest.TestCase):
    def setUp(self):
        engine = create_engine('sqlite://', connect_args={'check_same_thread': False}, poolclass=StaticPool)
        Base.metadata.create_all(engine)
        self.Session = sessionmaker(bind=engine)
        self.store = FootballStore(session_factory=self.Session, save_interval=0)

    def rows(self, model):
        session = self.Session()
        try:
            return session.query(model).all()
        finally:
            session.close()


class FootballStoreTests(StoreTestCase):
    def test_matches_are_saved_and_read_back_by_kickoff_date(self):
        matches = [normalize_football_data_match(raw_match(1, '2026-12-12T15:00:00Z')),
                   normalize_football_data_match(raw_match(2, '2026-12-20T15:00:00Z'))]
        self.assertEqual(self.store.save_matches(matches), 2)

        saved = self.store.load_matches(date(2026, 12, 11), date(2026, 12, 13))
        self.assertEqual([m['id'] for m in saved], ['football-data:1'])
        self.assertEqual(saved[0]['homeTeam']['name'], 'Home FC')
        self.assertFalse(saved[0]['playback']['available'])
        row = self.rows(FootballMatch)[0]
        self.assertEqual((row.competition_id, row.home_team_id, row.kickoff),
                         ('football-data:2021', 'football-data:1', datetime(2026, 12, 12, 15, 0)))

    def test_an_older_copy_never_overwrites_a_newer_one(self):
        newer = raw_match(5, '2026-12-11T19:30:00Z', 'FINISHED', '2026-12-11T23:25:00Z', {'home': 1, 'away': 3})
        older = raw_match(5, '2026-12-11T19:30:00Z', 'TIMED', '2026-12-11T00:20:00Z')
        self.store.save_matches([normalize_football_data_match(newer)])
        self.assertEqual(self.store.save_matches([normalize_football_data_match(older)]), 0)

        saved = self.store.load_match('football-data:5')
        self.assertEqual((saved['status'], saved['score']), ('FINISHED', {'home': 1, 'away': 3}))

    def test_events_are_saved_with_their_match(self):
        goals = [{'minute': 61, 'type': 'REGULAR', 'team': {'id': 1, 'name': 'Home FC'}, 'scorer': {'name': 'Scorer'}}]
        match = normalize_football_data_match(
            raw_match(7, '2026-12-11T19:30:00Z', 'FINISHED', score={'home': 1, 'away': 0}, goals=goals))
        self.store.save_matches([match])
        self.store.save_matches([match])  # saving again replaces the events, never doubles them

        self.assertEqual(len(self.rows(FootballMatchEvent)), 1)
        self.assertEqual(self.store.load_match('football-data:7')['events'],
                         [{'type': 'goal', 'detail': 'REGULAR', 'minute': 61, 'extraMinute': None,
                           'teamId': 1, 'teamName': 'Home FC', 'playerName': 'Scorer'}])

    def test_competitions_and_teams_round_trip(self):
        self.store.save_competitions([{'id': 2021, 'name': 'Premier League', 'code': 'PL',
                                       'area': {'name': 'England'}, 'currentSeason': {'startDate': '2026-08-15'}}])
        self.store.save_teams('2021', [{'id': 'football-data:57', 'provider': 'football-data',
                                        'name': 'Arsenal FC', 'tla': 'ARS'}])

        self.assertEqual(self.store.load_competitions()[0]['code'], 'PL')
        self.assertEqual([t['name'] for t in self.store.load_teams('2021')], ['Arsenal FC'])
        self.assertEqual(self.store.load_teams('2014'), [])

    def test_saving_is_throttled_per_dataset(self):
        store = FootballStore(session_factory=self.Session, save_interval=60)
        self.assertTrue(store.due('matches'))
        self.assertFalse(store.due('matches'))
        self.assertTrue(store.due('competitions'))

    def test_a_database_failure_does_not_break_the_page(self):
        broken = FootballStore(session_factory=Mock(side_effect=None, return_value=Mock(
            query=Mock(side_effect=RuntimeError('database is locked')))), save_interval=0)
        self.assertEqual(broken.load_matches(date(2026, 12, 11), date(2026, 12, 13)), [])
        self.assertEqual(broken.save_matches([normalize_football_data_match(raw_match(1, '2026-12-12T15:00:00Z'))]), 0)

    def test_stream_rows_start_unverified(self):
        session = self.Session()
        session.add(FootballStream(match_id='football-data:1', provider_id='uefa-tv',
                                   playback_type='official_external', playback_url='https://www.uefa.tv/'))
        session.commit()
        session.close()
        self.assertEqual(self.rows(FootballStream)[0].authorization_status, 'pending')


class SavedCopyFallbackTests(StoreTestCase):
    def service(self, provider):
        return FootballFixturesService(football_data=provider, api_football=Mock(enabled=False), store=self.store)

    def clock(self):
        clock = patch('football_service.datetime')
        mocked = clock.start()
        mocked.now.return_value = datetime(2026, 12, 12, 0, 30, tzinfo=timezone.utc)
        mocked.fromisoformat.side_effect = datetime.fromisoformat
        self.addCleanup(clock.stop)

    def test_fetched_matches_are_saved_and_logged(self):
        self.clock()
        provider = Mock()
        provider.matches.return_value = [raw_match(1, '2026-12-12T15:00:00Z')]
        self.service(provider).matches('upcoming')

        self.assertEqual([row.id for row in self.rows(FootballMatch)], ['football-data:1'])
        log = self.rows(FootballSyncLog)
        self.assertEqual([(row.provider, row.dataset, row.status, row.items) for row in log],
                         [('football-data', 'matches', 'ok', 1)])

    def test_provider_outage_after_a_restart_serves_saved_matches_marked_stale(self):
        self.clock()
        working = Mock()
        working.matches.return_value = [raw_match(1, '2026-12-12T15:00:00Z'),
                                        raw_match(2, '2026-12-10T15:00:00Z', 'FINISHED', score={'home': 2, 'away': 0})]
        self.service(working).matches('upcoming')

        down = Mock()  # a new service: as after a restart, nothing is left in memory
        down.matches.side_effect = FootballProviderError('football-data.org is unavailable', 503)
        with collect_sources() as sources:
            upcoming = self.service(down).matches('upcoming')
            recent = self.service(down).matches('recent')

        self.assertEqual([m['id'] for m in upcoming], ['football-data:1'])
        self.assertEqual([m['id'] for m in recent], ['football-data:2'])
        self.assertEqual((sources[0]['provider'], sources[0]['stale']), ('database', True))
        self.assertIn('unavailable', sources[0]['error'])
        self.assertIn('failed', [row.status for row in self.rows(FootballSyncLog)])

    def test_saved_matches_are_never_shown_as_live(self):
        self.clock()
        down = Mock()
        down.matches.side_effect = FootballProviderError('football-data.org is unavailable', 503)
        self.store.save_matches([normalize_football_data_match(
            raw_match(3, '2026-12-12T00:00:00Z', 'IN_PLAY', score={'home': 0, 'away': 0}))])

        with self.assertRaises(FootballProviderError):
            self.service(down).matches('live')

    def test_outage_with_nothing_saved_reports_the_provider_error(self):
        self.clock()
        down = Mock()
        down.matches.side_effect = FootballProviderError('football-data.org is unavailable', 503)
        with self.assertRaises(FootballProviderError) as raised:
            self.service(down).matches('upcoming')
        self.assertEqual(raised.exception.status_code, 503)

    def test_match_details_fall_back_but_a_missing_match_does_not(self):
        provider = Mock()
        provider.match.return_value = raw_match(9, '2026-12-11T19:30:00Z', 'FINISHED', score={'home': 1, 'away': 1})
        self.service(provider).match('football-data:9')

        provider.match.side_effect = FootballProviderError('football-data.org request limit reached', 429)
        self.assertEqual(self.service(provider).match('football-data:9')['score'], {'home': 1, 'away': 1})

        provider.match.side_effect = FootballProviderError('Match not found', 404)
        with self.assertRaises(FootballProviderError):
            self.service(provider).match('football-data:9')

    def test_competitions_fall_back_to_the_saved_list(self):
        provider = Mock()
        provider.competitions.return_value = [{'id': 2021, 'name': 'Premier League', 'code': 'PL'}]
        self.service(provider).competitions()
        provider.competitions.side_effect = FootballProviderError('FOOTBALL_DATA_API_KEY is not configured', 503)

        self.assertEqual([c['code'] for c in self.service(provider).competitions()], ['PL'])


if __name__ == '__main__':
    unittest.main()
