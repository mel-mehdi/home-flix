"""Sportmonks as the main football source: request format, normalizing, and the fallback to football-data.org.

Every Sportmonks answer here is a mock built from the shapes in docs.sportmonks.com/v3; nothing reaches the API.
"""
import unittest
from datetime import datetime, timezone
from unittest.mock import Mock, patch

import football_providers
from config import api_config, env_secret
from football_providers import FootballProviderError, SportmonksProvider, reset_provider_state
from football_service import (
    FootballFixturesService,
    normalize_sportmonks_competition,
    normalize_sportmonks_events,
    normalize_sportmonks_match,
    normalize_sportmonks_scorers,
    normalize_sportmonks_standings,
)

# Tests never read or write the saved provider answers in homeflix.db
football_providers.snapshot_store = None

TOKEN = 'sm-secret-token'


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


def fixture(fixture_id=1, state_id=1, state_name='Not Started', home_goals=None, away_goals=None,
            timestamp=1797163200, periods=None, reverse_order=False):
    """A Sportmonks fixture; the participants are listed away-first with reverse_order, to prove meta wins."""
    home = {'id': 10, 'name': 'Celtic', 'short_code': 'CEL', 'image_path': 'https://cdn.sportmonks.com/c.png',
            'meta': {'location': 'home'}}
    away = {'id': 20, 'name': 'Kilmarnock', 'short_code': 'KIL', 'image_path': 'https://cdn.sportmonks.com/k.png',
            'meta': {'location': 'away'}}
    scores = []
    if home_goals is not None:
        scores = [
            {'description': '1ST_HALF', 'score': {'goals': 9, 'participant': 'home'}},
            {'description': 'CURRENT', 'score': {'goals': home_goals, 'participant': 'home'}},
            {'description': 'CURRENT', 'score': {'goals': away_goals, 'participant': 'away'}},
        ]
    return {
        'id': fixture_id, 'league_id': 501, 'state_id': state_id, 'name': 'Celtic vs Kilmarnock',
        'starting_at': '2026-12-12 15:00:00', 'starting_at_timestamp': timestamp,
        'participants': [away, home] if reverse_order else [home, away],
        'scores': scores,
        'state': {'id': state_id, 'name': state_name, 'short_name': 'X'},
        'league': {'id': 501, 'name': 'Premiership', 'short_code': 'SCO P', 'image_path': 'https://cdn.sportmonks.com/l.png'},
        'periods': periods or [],
    }


class NormalizingTests(unittest.TestCase):
    def test_a_live_match_has_score_minute_and_home_away_from_meta(self):
        match = normalize_sportmonks_match(fixture(
            state_id=22, state_name='2nd Half', home_goals=2, away_goals=1, reverse_order=True,
            periods=[{'ticking': False, 'minutes': 45}, {'ticking': True, 'minutes': 67}]))
        self.assertEqual(match['id'], 'sportmonks:1')
        self.assertEqual(match['homeTeam']['name'], 'Celtic')
        self.assertEqual(match['awayTeam']['name'], 'Kilmarnock')
        self.assertEqual(match['status'], 'LIVE')
        self.assertEqual(match['score'], {'home': 2, 'away': 1})  # CURRENT, not the half-time entry
        self.assertEqual(match['minute'], 67)
        self.assertEqual(match['competition'], {'id': 501, 'name': 'Premiership', 'code': 'SCO P',
                                                'emblem': 'https://cdn.sportmonks.com/l.png'})

    def test_a_live_match_sends_when_its_half_started_for_the_seconds_clock(self):
        second_half = {'ticking': True, 'minutes': 83, 'seconds': 24, 'counts_from': 45, 'started': 1797166800}
        match = normalize_sportmonks_match(fixture(
            state_id=22, home_goals=2, away_goals=0,
            periods=[{'ticking': False, 'minutes': 45, 'counts_from': 0, 'started': 1797163200}, second_half]))
        self.assertEqual(match['clock'], {
            'periodStartedAt': datetime.fromtimestamp(1797166800, timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ'),
            'countsFrom': 45, 'elapsedSeconds': 83 * 60 + 24})

    def test_the_clock_falls_back_to_the_seconds_played_or_is_absent_when_stopped(self):
        no_start = normalize_sportmonks_match(fixture(state_id=22, periods=[{'ticking': True, 'minutes': 12}]))
        self.assertEqual(no_start['clock'], {'periodStartedAt': None, 'countsFrom': None, 'elapsedSeconds': 720})
        half_time = normalize_sportmonks_match(fixture(
            state_id=3, periods=[{'ticking': False, 'minutes': 45, 'counts_from': 0, 'started': 1797163200}]))
        self.assertIsNone(half_time['clock'])
        finished = normalize_sportmonks_match(fixture(
            state_id=5, periods=[{'ticking': True, 'minutes': 90, 'counts_from': 45, 'started': 1797166800}]))
        self.assertIsNone(finished['clock'])

    def test_kickoff_comes_from_the_unix_timestamp_in_utc(self):
        match = normalize_sportmonks_match(fixture(timestamp=1797163200))
        self.assertEqual(match['kickoff'], datetime.fromtimestamp(1797163200, timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ'))
        no_stamp = fixture()
        del no_stamp['starting_at_timestamp']
        self.assertEqual(normalize_sportmonks_match(no_stamp)['kickoff'], '2026-12-12T15:00:00Z')

    def test_states_map_by_id(self):
        cases = {1: 'UPCOMING', 2: 'LIVE', 3: 'LIVE', 22: 'LIVE', 9: 'LIVE', 5: 'FINISHED', 7: 'FINISHED',
                 8: 'FINISHED', 10: 'UNKNOWN', 12: 'UNKNOWN', 13: 'UNKNOWN'}
        for state_id, expected in cases.items():
            with self.subTest(state_id=state_id):
                self.assertEqual(normalize_sportmonks_match(fixture(state_id=state_id))['status'], expected)

    def test_an_upcoming_match_has_no_score_and_a_finished_one_keeps_it(self):
        self.assertIsNone(normalize_sportmonks_match(fixture())['score'])
        finished = normalize_sportmonks_match(fixture(state_id=5, home_goals=3, away_goals=0))
        self.assertEqual(finished['score'], {'home': 3, 'away': 0})
        self.assertIsNone(finished['minute'])

    def test_a_score_sent_as_a_list_is_read_too(self):
        item = fixture(state_id=5)
        item['scores'] = [{'description': 'CURRENT', 'score': [
            {'goals': 1, 'participant': 'home'}, {'goals': 4, 'participant': 'away'}]}]
        self.assertEqual(normalize_sportmonks_match(item)['score'], {'home': 1, 'away': 4})

    def test_events_are_typed_ordered_and_name_their_team(self):
        item = fixture(state_id=5)
        item['events'] = [
            {'type_id': 19, 'minute': 70, 'participant_id': 20, 'player_name': 'B. Card'},
            {'type_id': 14, 'minute': 12, 'participant_id': 10, 'player_name': 'A. Scorer'},
            {'type_id': 15, 'minute': 40, 'participant_id': 10, 'player_name': 'O. Gal'},
            {'type_id': 23, 'minute': 120, 'participant_id': 10, 'player_name': 'Shootout'},  # left out
            {'type_id': 18, 'minute': 60, 'extra_minute': None, 'participant_id': 20, 'player_name': 'In Player'},
        ]
        events = normalize_sportmonks_events(item)
        self.assertEqual([(e['type'], e['minute']) for e in events],
                         [('goal', 12), ('goal', 40), ('substitution', 60), ('card', 70)])
        self.assertEqual(events[0]['teamName'], 'Celtic')
        self.assertEqual(events[1]['detail'], 'Own goal')
        self.assertEqual(events[3]['detail'], 'Yellow card')

    def test_a_competition_needs_a_current_season(self):
        league = {'id': 501, 'name': 'Premiership', 'short_code': 'SCO P', 'image_path': 'https://x/l.png',
                  'country': {'name': 'Scotland', 'image_path': 'https://x/f.png'},
                  'currentSeason': {'id': 25598, 'starting_at': '2025-08-01', 'ending_at': '2026-05-17'}}
        competition = normalize_sportmonks_competition(league)
        self.assertEqual(competition['id'], 'sportmonks:501:25598')
        self.assertEqual(competition['area'], {'name': 'Scotland', 'flag': 'https://x/f.png'})
        self.assertEqual(competition['currentSeason'], {'startDate': '2025-08-01', 'endDate': '2026-05-17'})
        self.assertIsNone(normalize_sportmonks_competition({'id': 9, 'name': 'No season'}))

    def test_play_off_rounds_get_no_competition_card(self):
        season = {'currentSeason': {'id': 27934}}
        self.assertIsNone(normalize_sportmonks_competition(
            {'id': 513, 'name': 'Premiership Play-Offs', 'sub_type': 'play-offs', **season}))
        # Recognised by name when sub_type is missing
        self.assertIsNone(normalize_sportmonks_competition({'id': 514, 'name': 'Superliga Playoff', **season}))
        self.assertIsNone(normalize_sportmonks_competition({'id': 515, 'name': 'Eredivisie Play-off', **season}))
        # The league itself keeps its card
        self.assertIsNotNone(normalize_sportmonks_competition(
            {'id': 501, 'name': 'Premiership', 'sub_type': 'domestic', **season}))

    def test_standings_use_the_detail_type_ids_and_sort_by_position(self):
        rows = [
            {'position': 2, 'points': 20, 'group_id': None, 'participant': {'id': 2, 'name': 'B'},
             'details': [{'type_id': 129, 'value': 10}, {'type_id': 130, 'value': 6}, {'type_id': 131, 'value': 2},
                         {'type_id': 132, 'value': 2}, {'type_id': 133, 'value': 15}, {'type_id': 134, 'value': 9}]},
            {'position': 1, 'points': 25, 'group_id': None, 'participant': {'id': 1, 'name': 'A'},
             'details': [{'type_id': 129, 'value': 10}, {'type_id': 179, 'value': 12}]},
        ]
        result = normalize_sportmonks_standings(rows)
        table = result['standings'][0]['table']
        self.assertEqual([row['team']['name'] for row in table], ['A', 'B'])
        self.assertEqual(table[0]['goalDifference'], 12)
        self.assertEqual((table[1]['playedGames'], table[1]['won'], table[1]['draw'], table[1]['lost']), (10, 6, 2, 2))
        self.assertEqual(table[1]['goalDifference'], 6)  # worked out from goals for and against
        self.assertIsNone(result['standings'][0]['group'])

    def test_scorers_rank_goals_and_attach_assists(self):
        rows = [
            {'type_id': 208, 'position': 2, 'total': 9, 'player_id': 2, 'player': {'display_name': 'Second'},
             'participant': {'id': 20, 'name': 'Kilmarnock'}},
            {'type_id': 208, 'position': 1, 'total': 12, 'player_id': 1, 'player': {'display_name': 'First'},
             'participant': {'id': 10, 'name': 'Celtic', 'image_path': 'https://x/c.png'}},
            {'type_id': 209, 'position': 1, 'total': 7, 'player_id': 1, 'player': {'display_name': 'First'}},
            {'type_id': 210, 'position': 1, 'total': 99, 'player_id': 3},  # cards: ignored
        ]
        scorers = normalize_sportmonks_scorers(rows)
        self.assertEqual([s['playerName'] for s in scorers], ['First', 'Second'])
        self.assertEqual((scorers[0]['goals'], scorers[0]['assists']), (12, 7))
        self.assertIsNone(scorers[1]['assists'])
        self.assertEqual(scorers[0]['team']['crest'], 'https://x/c.png')


class ProviderRequestTests(unittest.TestCase):
    def setUp(self):
        reset_provider_state()
        self.token = patch.object(api_config, 'SPORTMONKS_API_TOKEN', TOKEN)
        self.token.start()
        patcher = patch.object(football_providers.time, 'sleep')
        patcher.start()
        self.addCleanup(patcher.stop)
        self.addCleanup(self.token.stop)
        self.addCleanup(reset_provider_state)

    def test_the_token_is_sent_in_the_header_and_never_in_the_url(self):
        with patch.object(football_providers.requests, 'get',
                          return_value=_response(payload={'data': [{'id': 1}]})) as get:
            SportmonksProvider().live_fixtures()
        args, kwargs = get.call_args
        self.assertEqual(args[0], 'https://api.sportmonks.com/v3/football/livescores/inplay')
        self.assertEqual(kwargs['headers'], {'Authorization': TOKEN})
        self.assertNotIn(TOKEN, str(kwargs['params']))
        self.assertEqual(kwargs['params']['include'], 'participants;scores;state;league;periods')  # ";" not ","

    def test_pages_are_followed_while_has_more_is_true(self):
        pages = [_response(payload={'data': [{'id': 1}, {'id': 2}], 'pagination': {'has_more': True}}),
                 _response(payload={'data': [{'id': 3}], 'pagination': {'has_more': False}})]
        with patch.object(football_providers.requests, 'get', side_effect=pages) as get:
            items = SportmonksProvider().fixtures_between('2026-12-10', '2026-12-20')
        self.assertEqual([item['id'] for item in items], [1, 2, 3])
        self.assertEqual([call.kwargs['params']['page'] for call in get.call_args_list], [1, 2])
        self.assertEqual(get.call_args.args[0],
                         'https://api.sportmonks.com/v3/football/fixtures/between/2026-12-10/2026-12-20')

    def test_a_league_filter_is_sent_for_one_competition(self):
        with patch.object(football_providers.requests, 'get', return_value=_response(payload={'data': []})) as get:
            SportmonksProvider().fixtures_between('2026-12-10', '2026-12-20', league_id=501)
        self.assertEqual(get.call_args.kwargs['params']['filters'], 'fixtureLeagues:501')

    def test_a_date_range_over_100_days_is_refused_before_any_call(self):
        with patch.object(football_providers.requests, 'get') as get:
            with self.assertRaises(FootballProviderError) as raised:
                SportmonksProvider().fixtures_between('2026-01-01', '2026-06-01')
        self.assertEqual(raised.exception.status_code, 400)
        get.assert_not_called()

    def test_a_plan_refusal_is_an_error_that_never_shows_the_token(self):
        with patch.object(football_providers.requests, 'get', return_value=_response(status=403)):
            with self.assertRaises(FootballProviderError) as raised:
                SportmonksProvider().leagues()
        self.assertEqual(raised.exception.status_code, 403)
        self.assertNotIn(TOKEN, str(raised.exception))

    def test_a_refusal_carries_the_providers_reason_without_the_token(self):
        body = {'message': f'Token {TOKEN} is not allowed to use include periods.'}
        with patch.object(football_providers.requests, 'get', return_value=_response(status=400, payload=body)):
            with self.assertRaises(FootballProviderError) as raised:
                SportmonksProvider().live_fixtures()
        message = str(raised.exception)
        self.assertEqual(raised.exception.status_code, 400)
        self.assertIn('HTTP 400: Token [key] is not allowed to use include periods.', message)
        self.assertNotIn(TOKEN, message)
        self.assertNotIn(TOKEN, str(football_providers.provider_health.snapshot('sportmonks')))

    def test_an_answer_without_data_is_an_empty_list(self):
        with patch.object(football_providers.requests, 'get',
                          return_value=_response(payload={'message': 'No result(s) found'})):
            self.assertEqual(SportmonksProvider().live_fixtures(), [])

    def test_a_missing_fixture_is_a_404(self):
        with patch.object(football_providers.requests, 'get', return_value=_response(payload={'data': []})):
            with self.assertRaises(FootballProviderError) as raised:
                SportmonksProvider().fixture(99)
        self.assertEqual(raised.exception.status_code, 404)

    def test_without_a_token_it_is_disabled_and_makes_no_call(self):
        with patch.object(api_config, 'SPORTMONKS_API_TOKEN', ''), \
                patch.object(football_providers.requests, 'get') as get:
            provider = SportmonksProvider()
            self.assertFalse(provider.enabled)
            with self.assertRaises(FootballProviderError) as raised:
                provider.live_fixtures()
        self.assertEqual(raised.exception.status_code, 503)
        get.assert_not_called()


class ServiceTests(unittest.TestCase):
    """The service prefers Sportmonks and falls back to football-data.org."""

    def setUp(self):
        self.sportmonks = Mock(enabled=True, LIVE_TTL=60)
        self.sportmonks.fixtures_between.return_value = []
        self.football_data = Mock()
        self.football_data.matches.return_value = []
        self.service = FootballFixturesService(
            football_data=self.football_data, api_football=Mock(enabled=False), sportmonks=self.sportmonks)
        self.upcoming = fixture(1, timestamp=int(datetime.now(timezone.utc).timestamp()) + 86400)
        self.finished = fixture(2, state_id=5, state_name='Full Time', home_goals=1, away_goals=0,
                                timestamp=int(datetime.now(timezone.utc).timestamp()) - 86400)

    def test_upcoming_and_recent_windows_come_from_sportmonks(self):
        self.sportmonks.fixtures_between.return_value = [self.upcoming, self.finished]
        upcoming = self.service.matches('upcoming')
        recent = self.service.matches('recent')
        self.assertEqual([m['id'] for m in upcoming], ['sportmonks:1'])
        self.assertEqual([m['id'] for m in recent], ['sportmonks:2'])
        self.football_data.matches.assert_not_called()

    def test_the_fresh_yesterday_to_tomorrow_copy_wins_over_the_long_window(self):
        soon = int(datetime.now(timezone.utc).timestamp()) + 3600
        stale = fixture(5, state_id=1, timestamp=soon)  # the 14-day copy still says "not started"
        kicked_off = fixture(5, state_id=22, state_name='2nd Half', home_goals=1, away_goals=1, timestamp=soon)
        self.sportmonks.fixtures_between.side_effect = [[stale, self.upcoming], [kicked_off]]
        upcoming = self.service.matches('upcoming')
        self.assertEqual([m['id'] for m in upcoming], ['sportmonks:1'])  # match 5 is live now, not upcoming

    def test_live_matches_are_only_those_in_play(self):
        self.sportmonks.live_fixtures.return_value = [
            fixture(7, state_id=2, state_name='1st Half', home_goals=0, away_goals=0),
            fixture(8, state_id=5, home_goals=2, away_goals=2)]
        self.assertEqual([m['id'] for m in self.service.matches('live')], ['sportmonks:7'])

    def test_a_sportmonks_failure_falls_back_to_football_data(self):
        self.sportmonks.fixtures_between.side_effect = FootballProviderError('Sportmonks is unavailable', 502)
        self.football_data.matches.return_value = []
        self.service.matches('upcoming')
        self.football_data.matches.assert_called()

    def test_an_empty_sportmonks_answer_falls_back_to_football_data(self):
        self.sportmonks.fixtures_between.return_value = []
        self.football_data.matches.return_value = []
        self.service.matches('recent')
        self.football_data.matches.assert_called()

    def test_without_a_token_football_data_is_used_alone(self):
        self.sportmonks.enabled = False
        self.football_data.matches.return_value = []
        self.service.matches('upcoming')
        self.sportmonks.fixtures_between.assert_not_called()

    def test_a_match_page_loads_its_events(self):
        item = fixture(9, state_id=5, home_goals=1, away_goals=0)
        item['events'] = [{'type_id': 14, 'minute': 33, 'participant_id': 10, 'player_name': 'A. Scorer'}]
        self.sportmonks.fixture.return_value = item
        match = self.service.match('sportmonks:9')
        self.sportmonks.fixture.assert_called_once_with(9)
        self.assertEqual(match['id'], 'sportmonks:9')
        self.assertEqual(match['events'][0]['playerName'], 'A. Scorer')

    def test_a_bad_match_id_is_refused(self):
        with self.assertRaises(FootballProviderError) as raised:
            self.service.match('sportmonks:abc')
        self.assertEqual(raised.exception.status_code, 404)

    def test_competitions_list_sportmonks_first_and_drop_duplicates_from_football_data(self):
        self.sportmonks.leagues.return_value = [{
            'id': 501, 'name': 'Premiership', 'country': {'name': 'Scotland'},
            'currentSeason': {'id': 7, 'starting_at': '2026-08-01', 'ending_at': '2027-05-01'}}]
        self.football_data.competitions.return_value = [
            {'id': 2021, 'name': 'Premier League', 'area': {'name': 'England'}},
            {'id': 2084, 'name': 'Premiership', 'area': {'name': 'Scotland'}}]  # same league as Sportmonks'
        names = [(c['id'], c['name']) for c in self.service._fetch_competitions()]
        self.assertEqual(names, [('sportmonks:501:7', 'Premiership'), (2021, 'Premier League')])

    def test_european_championship_and_copa_libertadores_are_not_listed(self):
        self.sportmonks.leagues.return_value = []
        self.football_data.competitions.return_value = [
            {'id': 2018, 'code': 'EC', 'name': 'European Championship', 'area': {'name': 'Europe'}},
            {'id': 2152, 'code': 'CLI', 'name': 'Copa Libertadores', 'area': {'name': 'South America'}},
            {'id': 2000, 'code': 'WC', 'name': 'FIFA World Cup', 'area': {'name': 'World'}},
            {'id': 2013, 'code': 'BSA', 'name': 'Campeonato Brasileiro Série A', 'area': {'name': 'Brazil'}}]
        self.assertEqual([c['id'] for c in self.service._fetch_competitions()], [2000, 2013])

    def test_competitions_survive_a_football_data_failure(self):
        self.sportmonks.leagues.return_value = [{
            'id': 501, 'name': 'Premiership', 'currentSeason': {'id': 7}}]
        self.football_data.competitions.side_effect = FootballProviderError('down', 502)
        self.assertEqual([c['id'] for c in self.service._fetch_competitions()], ['sportmonks:501:7'])

    def test_competition_tabs_use_the_league_and_season_of_the_id(self):
        self.sportmonks.fixtures_between.return_value = [self.upcoming, self.finished]
        self.assertEqual([m['id'] for m in self.service.competition_matches('sportmonks:501:7', 'upcoming')],
                         ['sportmonks:1'])
        self.assertEqual(self.sportmonks.fixtures_between.call_args.kwargs['league_id'], 501)
        self.assertEqual([m['id'] for m in self.service.competition_matches('sportmonks:501:7', 'recent')],
                         ['sportmonks:2'])
        self.sportmonks.standings.return_value = []
        self.service.standings('sportmonks:501:7')
        self.sportmonks.standings.assert_called_once_with(7)
        self.sportmonks.topscorers.return_value = []
        self.service.scorers('sportmonks:501:7')
        self.sportmonks.topscorers.assert_called_once_with(7)

    def test_no_live_match_on_sportmonks_is_not_turned_into_the_fallbacks_error(self):
        # Sportmonks answered: nothing is being played. football-data.org refusing must not make it a 400.
        self.sportmonks.live_fixtures.return_value = []
        self.football_data.matches.side_effect = FootballProviderError(
            'football-data.org rejected the request (HTTP 400: Your API token is invalid.)', 400)
        self.assertEqual(self.service.matches('live'), [])

    def test_when_both_fail_the_error_names_sportmonks_first_with_its_status(self):
        self.sportmonks.live_fixtures.side_effect = FootballProviderError(
            'Sportmonks rejected the request (HTTP 401: Unauthenticated.)', 401)
        self.football_data.matches.side_effect = FootballProviderError('FOOTBALL_DATA_API_KEY is not configured', 503)
        with self.assertRaises(FootballProviderError) as raised:
            self.service.matches('live')
        self.assertEqual(raised.exception.status_code, 401)
        self.assertTrue(str(raised.exception).startswith('Sportmonks rejected the request (HTTP 401'))
        self.assertIn('fallback: FOOTBALL_DATA_API_KEY is not configured', str(raised.exception))

    @staticmethod
    def _fd_in_play(match_id, competition, timestamp):
        kickoff = datetime.fromtimestamp(timestamp, timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')
        return {'id': match_id, 'status': 'IN_PLAY', 'utcDate': kickoff,
                'homeTeam': {'name': 'Home FC'}, 'awayTeam': {'name': 'Away FC'},
                'competition': {'id': 1, 'name': competition},
                'score': {'fullTime': {'home': 1, 'away': 0}}}

    def test_live_keeps_sportmonks_word_and_adds_only_games_it_does_not_cover(self):
        now = int(datetime.now(timezone.utc).timestamp())
        ended, playing = now - 2 * 3600, now - 1800
        live = fixture(21, state_id=22, state_name='2nd Half', home_goals=0, away_goals=0, timestamp=playing)
        finished = fixture(20, state_id=5, home_goals=2, away_goals=0, timestamp=ended)
        self.sportmonks.live_fixtures.return_value = [live]
        self.sportmonks.fixtures_between.return_value = [finished, live]
        self.football_data.matches.return_value = [
            self._fd_in_play(900, 'Premiership', ended),   # Sportmonks says this game has finished
            self._fd_in_play(901, 'Premiership', playing),  # the same game as Sportmonks' live one
            self._fd_in_play(902, 'Serie A', ended),        # a league Sportmonks does not have
        ]
        self.assertEqual([m['id'] for m in self.service.matches('live')], ['football-data:902', 'sportmonks:21'])

    def test_live_clocks_say_when_sportmonks_answered(self):
        self.sportmonks.live_fixtures.return_value = [fixture(
            22, state_id=22, home_goals=0, away_goals=0,
            periods=[{'ticking': True, 'minutes': 83, 'seconds': 24, 'counts_from': 45, 'started': 1797166800}])]
        with patch('football_service.collect_sources') as collect:
            collect.return_value.__enter__.return_value = [
                {'provider': 'sportmonks', 'dataset': 'livescores', 'fetchedAt': '2026-12-18T21:00:05Z', 'stale': False}]
            live = self.service._sportmonks_matches('live', None, None)[0]
        self.assertEqual(live[0]['clock']['asOf'], '2026-12-18T21:00:05Z')
        self.assertEqual(live[0]['clock']['elapsedSeconds'], 83 * 60 + 24)

    def test_live_uses_the_fallback_when_sportmonks_has_no_games_that_day(self):
        self.sportmonks.live_fixtures.return_value = []
        self.sportmonks.fixtures_between.return_value = []
        now = int(datetime.now(timezone.utc).timestamp())
        self.football_data.matches.return_value = [self._fd_in_play(903, 'Bundesliga', now - 1800)]
        self.assertEqual([m['id'] for m in self.service.matches('live')], ['football-data:903'])

    def test_the_fallback_still_answers_when_sportmonks_fails(self):
        self.sportmonks.live_fixtures.side_effect = FootballProviderError('Sportmonks is unavailable', 502)
        self.football_data.matches.return_value = []
        self.assertEqual(self.service.matches('live'), [])

    def test_a_malformed_competition_id_is_a_400(self):
        for call in (lambda: self.service.standings('sportmonks:501'),
                     lambda: self.service.scorers('sportmonks:x:y'),
                     lambda: self.service.competition_matches('sportmonks:501', 'upcoming')):
            with self.subTest(), self.assertRaises(FootballProviderError) as raised:
                call()
            self.assertEqual(raised.exception.status_code, 400)


class RouteIdTests(unittest.TestCase):
    """Behind Vercel the id reaches the app still URL-encoded ('sportmonks%3A8%3A28083').

    A twice-encoded request reproduces that locally: the router decodes it once, leaving %3A.
    """

    def setUp(self):
        import media_server
        self.app = media_server.app
        self.service = media_server.football_fixtures_service
        no_login = patch.dict(self.app.before_request_funcs, {None: []})  # the sign-in check is not under test
        no_login.start()
        self.addCleanup(no_login.stop)

    def test_competition_ids_are_decoded_for_every_tab(self):
        cases = [
            ('/api/sports/standings/sportmonks%253A8%253A28083', 'standings', {'standings': []}),
            ('/api/sports/competitions/sportmonks%253A8%253A28083/teams', 'teams', []),
            ('/api/sports/competitions/sportmonks%253A8%253A28083/scorers', 'scorers', []),
        ]
        for url, method, answer in cases:
            with self.subTest(url=url), patch.object(self.service, method, return_value=answer) as called:
                self.assertEqual(self.app.test_client().get(url).status_code, 200)
                called.assert_called_once_with('sportmonks:8:28083')
        with patch.object(self.service, 'competition_matches', return_value=[]) as called:
            response = self.app.test_client().get(
                '/api/sports/competitions/sportmonks%253A8%253A28083/matches?kind=recent')
        self.assertEqual(response.status_code, 200)
        called.assert_called_once_with('sportmonks:8:28083', 'recent')

    def test_a_match_id_is_decoded(self):
        with patch.object(self.service, 'match', return_value={'id': 'sportmonks:9'}) as called, \
                patch('media_server.match_availability_service.availability', return_value={}):
            response = self.app.test_client().get('/api/sports/matches/sportmonks%253A9')
        self.assertEqual(response.status_code, 200)
        called.assert_called_once_with('sportmonks:9')

    def test_an_id_decoded_by_the_router_is_left_as_it_is(self):
        with patch.object(self.service, 'standings', return_value={'standings': []}) as called:
            self.app.test_client().get('/api/sports/standings/sportmonks%3A8%3A28083')
        called.assert_called_once_with('sportmonks:8:28083')


class SecretTrimTests(unittest.TestCase):
    """Keys pasted into Vercel with a space, a line break or quotes still reach the provider as the bare key."""

    def check(self, raw, expected):
        with patch.dict('os.environ', {'HF_TEST_KEY': raw}):
            self.assertEqual(env_secret('HF_TEST_KEY'), expected)

    def test_spaces_and_line_breaks_are_removed(self):
        self.check('  abc123 \n', 'abc123')

    def test_wrapping_quotes_are_removed(self):
        self.check('"abc123"', 'abc123')
        self.check(" 'abc123' ", 'abc123')
        self.check('" abc123 "', 'abc123')

    def test_unmatched_or_inner_quotes_are_kept(self):
        self.check('"abc123', '"abc123')
        self.check('ab"c', 'ab"c')

    def test_missing_or_blank_is_empty(self):
        self.check('   ', '')
        self.check('""', '')
        with patch.dict('os.environ', {}, clear=False):
            import os
            os.environ.pop('HF_TEST_KEY', None)
            self.assertEqual(env_secret('HF_TEST_KEY'), '')


if __name__ == '__main__':
    unittest.main()
