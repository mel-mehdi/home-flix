"""Normalized football services used by HomeFlix routes and templates."""
from datetime import datetime, timedelta, timezone
import logging
import threading
import time
from typing import Any, Dict, List, Optional, Tuple

import football_providers
from football_providers import (
    APIFootballProvider,
    FIFAProvider,
    FootballDataService,
    FootballProviderError,
    SNRTProvider,
    ScoreBatProvider,
    UEFATVProvider,
    collect_sources,
    football_data_limiter,
    note_source,
    provider_registry,
)
from football_store import FootballStore

logger = logging.getLogger(__name__)

_LIVE_STATUSES = {'IN_PLAY', 'PAUSED', 'LIVE', '1H', '2H', 'HT', 'ET', 'P', 'INT'}
_FINISHED_STATUSES = {'FINISHED', 'FT', 'AET', 'PEN'}
_UPCOMING_STATUSES = {'SCHEDULED', 'TIMED', 'NS'}


def _score_value(primary: Any, fallback: Any) -> Optional[int]:
    return primary if isinstance(primary, int) else fallback if isinstance(fallback, int) else None


# A match still marked scheduled this long after its kickoff time is not listed as upcoming
_UPCOMING_GRACE = timedelta(minutes=15)


def _newest_copies(*match_lists: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Merges football-data.org match lists, keeping the most recently updated copy of each match."""
    by_id: Dict[Any, Dict[str, Any]] = {}
    without_id: List[Dict[str, Any]] = []
    for matches in match_lists:
        for match in matches:
            match_id = match.get('id')
            if match_id is None:
                without_id.append(match)
                continue
            existing = by_id.get(match_id)
            if existing is None or (match.get('lastUpdated') or '') >= (existing.get('lastUpdated') or ''):
                by_id[match_id] = match
    return list(by_id.values()) + without_id


def _kicked_off_before(match: Dict[str, Any], moment: datetime) -> bool:
    """True when the match's kickoff time is known and earlier than `moment`."""
    kickoff = match.get('kickoff')
    if not isinstance(kickoff, str):
        return False
    try:
        start = datetime.fromisoformat(kickoff.replace('Z', '+00:00'))
    except ValueError:
        return False
    if start.tzinfo is None:
        start = start.replace(tzinfo=timezone.utc)
    return start < moment


def _live_minute(value: Any) -> Optional[int]:
    """Minute of play reported by the provider (int or digit string), or None when it sent none."""
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value if value >= 0 else None
    if isinstance(value, str) and value.strip().isdigit():
        return int(value.strip())
    return None


def normalize_football_data_match(match: Dict[str, Any]) -> Dict[str, Any]:
    """Convert football-data.org's v4 match response to HomeFlix's stable model."""
    status = str(match.get('status') or 'UNKNOWN').upper()
    score_data = match.get('score') or {}
    full_time = score_data.get('fullTime') or {}
    half_time = score_data.get('halfTime') or {}
    fallback = half_time if status in _LIVE_STATUSES else {}
    score = {
        'home': _score_value(full_time.get('home'), fallback.get('home')),
        'away': _score_value(full_time.get('away'), fallback.get('away')),
    }
    if status not in _LIVE_STATUSES | _FINISHED_STATUSES:
        score = None
    elif score['home'] is None and score['away'] is None:
        score = None

    home = match.get('homeTeam') or {}
    away = match.get('awayTeam') or {}
    competition = match.get('competition') or {}
    raw_id = match.get('id')
    return {
        'id': f'football-data:{raw_id}' if raw_id is not None else None,
        'provider': 'football-data',
        'homeTeam': {
            'id': home.get('id'),
            'name': home.get('name') or 'Unknown team',
            'shortName': home.get('shortName'),
            'crest': home.get('crest'),
        },
        'awayTeam': {
            'id': away.get('id'),
            'name': away.get('name') or 'Unknown team',
            'shortName': away.get('shortName'),
            'crest': away.get('crest'),
        },
        'competition': {
            'id': competition.get('id'),
            'name': competition.get('name') or 'Competition',
            'code': competition.get('code'),
            'emblem': competition.get('emblem'),
        },
        'kickoff': match.get('utcDate'),
        'status': (
            'LIVE' if status in _LIVE_STATUSES else
            'FINISHED' if status in _FINISHED_STATUSES else
            'UPCOMING' if status in _UPCOMING_STATUSES else 'UNKNOWN'
        ),
        'statusDetail': status,
        'minute': _live_minute(match.get('minute')) if status in _LIVE_STATUSES else None,
        'score': score,
        'source': 'football-data',
        'lastUpdated': match.get('lastUpdated'),
        'events': _football_data_events(match),
        'videos': [],
        'playback': {
            'available': False,
            'type': None,
            'provider': None,
            'url': None,
            'embedAllowed': False,
        },
    }


def normalize_api_football_match(fixture: Dict[str, Any]) -> Dict[str, Any]:
    """Normalize one API-Football fixture without treating its metadata as a stream."""
    record = fixture.get('fixture') or {}
    teams = fixture.get('teams') or {}
    goals = fixture.get('goals') or {}
    league = fixture.get('league') or {}
    status_data = record.get('status') or {}
    raw_status = str(status_data.get('short') or 'UNKNOWN').upper()
    status = 'LIVE' if raw_status in _LIVE_STATUSES else (
        'FINISHED' if raw_status in _FINISHED_STATUSES else
        'UPCOMING' if raw_status in _UPCOMING_STATUSES else 'UNKNOWN'
    )
    return {
        'id': f"api-football:{record.get('id')}" if record.get('id') is not None else None,
        'provider': 'api-football',
        'homeTeam': _normalize_api_team(teams.get('home') or {}),
        'awayTeam': _normalize_api_team(teams.get('away') or {}),
        'competition': {
            'id': league.get('id'),
            'name': league.get('name') or 'Competition',
            'code': None,
            'emblem': league.get('logo'),
        },
        'kickoff': record.get('date'),
        'status': status,
        'statusDetail': status_data.get('long') or raw_status,
        'minute': _live_minute(status_data.get('elapsed')) if status == 'LIVE' else None,
        'source': 'api-football',
        'lastUpdated': None,
        'events': [],
        'score': {
            'home': goals.get('home') if isinstance(goals.get('home'), int) else None,
            'away': goals.get('away') if isinstance(goals.get('away'), int) else None,
        },
        'videos': [],
        'playback': {
            'available': False,
            'type': None,
            'provider': None,
            'url': None,
            'embedAllowed': False,
        },
    }


def _event(event_type: str, minute: Any, team: Dict[str, Any], player: Any,
           detail: Optional[str] = None, extra_minute: Any = None) -> Dict[str, Any]:
    return {
        'type': event_type,
        'detail': detail,
        'minute': minute if isinstance(minute, int) else None,
        'extraMinute': extra_minute if isinstance(extra_minute, int) else None,
        'teamId': (team or {}).get('id'),
        'teamName': (team or {}).get('name'),
        'playerName': player if isinstance(player, str) else None,
    }


def _football_data_events(match: Dict[str, Any]) -> List[Dict[str, Any]]:
    """Goals, cards and substitutions; football-data.org sends them only on plans that include them."""
    events = []
    for goal in match.get('goals') or []:
        events.append(_event('goal', goal.get('minute'), goal.get('team'),
                             (goal.get('scorer') or {}).get('name'), goal.get('type'), goal.get('injuryTime')))
    for booking in match.get('bookings') or []:
        events.append(_event('card', booking.get('minute'), booking.get('team'),
                             (booking.get('player') or {}).get('name'), booking.get('card')))
    for change in match.get('substitutions') or []:
        events.append(_event('substitution', change.get('minute'), change.get('team'),
                             (change.get('playerIn') or {}).get('name'), 'in'))
    return sorted(events, key=lambda event: (event['minute'] is None, event['minute'] or 0, event['extraMinute'] or 0))


def normalize_api_football_events(events: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """API-Football fixture events in the same shape as football-data.org's."""
    kinds = {'Goal': 'goal', 'Card': 'card', 'subst': 'substitution', 'Var': 'var'}
    normalized = []
    for event in events or []:
        if not isinstance(event, dict):
            continue
        timing = event.get('time') or {}
        normalized.append(_event(
            kinds.get(event.get('type'), str(event.get('type') or 'other').lower()),
            timing.get('elapsed'), event.get('team'), (event.get('player') or {}).get('name'),
            event.get('detail'), timing.get('extra'),
        ))
    return normalized


def normalize_football_data_team(team: Dict[str, Any], competition_id: Any = None) -> Dict[str, Any]:
    raw_id = team.get('id')
    return {
        'id': f'football-data:{raw_id}' if raw_id is not None else None,
        'provider': 'football-data',
        'competitionId': competition_id,
        'name': team.get('name') or 'Unknown team',
        'shortName': team.get('shortName'),
        'tla': team.get('tla'),
        'crest': team.get('crest'),
        'venue': team.get('venue'),
        'founded': team.get('founded') if isinstance(team.get('founded'), int) else None,
        'lastUpdated': team.get('lastUpdated'),
    }


def normalize_api_football_team(item: Dict[str, Any], competition_id: Any = None) -> Dict[str, Any]:
    team = item.get('team') or {}
    venue = item.get('venue') or {}
    raw_id = team.get('id')
    return {
        'id': f'api-football:{raw_id}' if raw_id is not None else None,
        'provider': 'api-football',
        'competitionId': competition_id,
        'name': team.get('name') or 'Unknown team',
        'shortName': team.get('code') or team.get('name'),
        'tla': team.get('code'),
        'crest': team.get('logo'),
        'venue': venue.get('name'),
        'founded': team.get('founded') if isinstance(team.get('founded'), int) else None,
        'lastUpdated': None,
    }


def _normalize_api_team(team: Dict[str, Any]) -> Dict[str, Any]:
    return {
        'id': team.get('id'),
        'name': team.get('name') or 'Unknown team',
        'shortName': team.get('name'),
        'crest': team.get('logo'),
    }


class FootballFixturesService:
    # Yesterday-to-tomorrow carries live scores: one football-data.org call a minute at most
    LIVE_TTL = 60
    # The Competitions page's data (teams, standings, scorers, fixtures, results) is kept saved
    # by a background job: one call at most every 20 seconds, only while fewer than half of
    # football-data.org's 10 calls a minute are in use, a round every 10 minutes
    WARM_PAUSE_SECONDS = 20
    WARM_ROUND_SECONDS = 600

    def __init__(self, football_data: Optional[FootballDataService] = None,
                 api_football: Optional[APIFootballProvider] = None,
                 store: Optional[FootballStore] = None):
        self.football_data = football_data or FootballDataService()
        self.api_football = api_football or APIFootballProvider()
        # Saved copies in the database; None (tests) keeps everything in memory
        self.store = store
        self._warm_lock = threading.Lock()
        self._warm_started = False
        self._warmed_once = set()  # (competition, dataset) of finished seasons: fetched once

    # -- saved copies -------------------------------------------------------

    def _save(self, key: str, provider: str, dataset: str, fetched: List[Dict[str, Any]],
              save, items: List[Dict[str, Any]]) -> None:
        """Saves freshly fetched data, at most once a minute per key. A stale copy is only logged."""
        if self.store is None or not items:
            return
        stale = [entry for entry in fetched if entry.get('stale')]
        if not self.store.due(f'{"stale" if stale else "save"}:{key}'):
            return
        if stale:
            self.store.log_sync(provider, dataset, 'stale', len(items), stale[0].get('error'))
            return
        self.store.log_sync(provider, dataset, 'ok', save(items))

    def _from_store(self, key: str, provider: str, dataset: str, load, exc: FootballProviderError):
        """The saved copy when a provider fails; the provider's error when there is none."""
        if self.store is None or exc.status_code in (400, 404):
            raise exc
        saved = load()
        if not saved:
            raise exc
        items = saved if isinstance(saved, list) else [saved]
        saved_at = min((item.get('savedAt') for item in items if item.get('savedAt')), default=None)
        note_source('database', dataset, saved_at, stale=True, error=str(exc))
        if self.store.due(f'failed:{key}'):
            self.store.log_sync(provider, dataset, 'failed', len(items), str(exc))
        logger.info('%s failed (%s); serving %s saved %s', provider, exc, dataset, saved_at)
        return saved

    # -- data ---------------------------------------------------------------

    def teams(self, competition_id: str) -> List[Dict[str, Any]]:
        """Teams of one competition, as its provider lists them."""
        provider = 'api-football' if competition_id.startswith('api-football:') else 'football-data'
        try:
            with collect_sources() as fetched:
                teams = self._fetch_teams(competition_id)
        except FootballProviderError as exc:
            return self._from_store(f'teams:{competition_id}', provider, 'teams',
                                    lambda: self.store.load_teams(competition_id), exc)
        self._save(f'teams:{competition_id}', provider, 'teams', fetched,
                   lambda items: self.store.save_teams(competition_id, items), teams)
        return teams

    def _fetch_teams(self, competition_id: str) -> List[Dict[str, Any]]:
        if competition_id.startswith('api-football:'):
            parts = competition_id.split(':')
            if len(parts) != 3 or not parts[1].isdigit() or not parts[2].isdigit():
                raise FootballProviderError('Invalid competition identifier', 400)
            return [normalize_api_football_team(item, competition_id)
                    for item in self.api_football.teams(int(parts[1]), int(parts[2]))]
        if not competition_id.isdigit():
            raise FootballProviderError('Invalid competition identifier', 400)
        payload = self.football_data.teams(int(competition_id))
        return [normalize_football_data_team(team, competition_id) for team in payload.get('teams') or []]

    def competitions(self) -> List[Dict[str, Any]]:
        try:
            with collect_sources() as fetched:
                competitions = self._fetch_competitions()
        except FootballProviderError as exc:
            competitions = self._from_store('competitions', 'football-data', 'competitions',
                                            self.store.load_competitions if self.store else list, exc)
            return self._with_team_counts(competitions)
        self._save('competitions', 'football-data', 'competitions', fetched,
                   self.store.save_competitions if self.store else None, competitions)
        competitions = self._with_team_counts(competitions)
        self._keep_competitions_saved()
        return competitions

    def _with_team_counts(self, competitions: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
        """Adds teamCount (None until the competition's team list has been saved)."""
        counts = self.store.team_counts() if self.store is not None else {}
        enriched = []
        for item in competitions:
            raw_id = str(item.get('id'))
            key = raw_id if raw_id.startswith('api-football:') else f'football-data:{raw_id}'
            enriched.append({**item, 'teamCount': counts.get(key)})
        return enriched

    def _keep_competitions_saved(self) -> None:
        """Starts, once, the background job that keeps every competition's tabs saved."""
        if self.store is None:
            return
        with self._warm_lock:
            if self._warm_started:
                return
            self._warm_started = True

        def run() -> None:
            while True:
                try:
                    self._save_competitions_round()
                except Exception as exc:  # a background job: log and go on
                    logger.info('Saving competition data paused: %s', exc)
                time.sleep(self.WARM_ROUND_SECONDS)

        threading.Thread(target=run, name='football-competitions', daemon=True).start()

    def _save_competitions_round(self) -> None:
        """One pass: each dataset is fetched only when its saved copy is older than its cache time."""
        today = datetime.now(timezone.utc).date().isoformat()
        for item in self.football_data.competitions():
            competition_id = item.get('id')
            if not isinstance(competition_id, int):
                continue
            key = str(competition_id)
            ended = ((item.get('currentSeason') or {}).get('endDate') or '9999') < today
            jobs = [
                ('teams', lambda: self.teams(key)),
                ('standings', lambda: self.football_data.standings(competition_id)),
                ('scorers', lambda: self.scorers(key)),
                ('recent', lambda: self.competition_matches(key, 'recent')),
            ]
            if not ended:
                jobs.append(('upcoming', lambda: self.competition_matches(key, 'upcoming')))
            for name, job in jobs:
                if (key, name) in self._warmed_once:
                    continue
                # Visitors come first: wait while half of this minute's calls are already used
                for _ in range(30):
                    if football_data_limiter.used() < football_data_limiter.limit // 2:
                        break
                    time.sleep(self.WARM_PAUSE_SECONDS / 2)
                calls_before = football_data_limiter.total
                try:
                    job()
                except Exception as exc:
                    logger.info('Competition %s %s not saved: %s', key, name, exc)
                else:
                    if ended:  # a finished season no longer changes
                        self._warmed_once.add((key, name))
                if football_data_limiter.total != calls_before:
                    time.sleep(self.WARM_PAUSE_SECONDS)

    def competition_matches(self, competition_id: str, kind: str, limit: int = 10) -> List[Dict[str, Any]]:
        """The next (kind='upcoming') or latest (kind='recent') matches of one competition."""
        if kind not in ('upcoming', 'recent'):
            raise FootballProviderError('kind must be upcoming or recent', 400)
        if not competition_id.isdigit():
            raise FootballProviderError('Fixtures are only available for football-data.org competitions', 404)
        raw = self.football_data.competition_matches(
            int(competition_id), 'SCHEDULED,TIMED' if kind == 'upcoming' else 'FINISHED')
        matches = [normalize_football_data_match(match) for match in raw]
        if kind == 'upcoming':
            started_by = datetime.now(timezone.utc) - _UPCOMING_GRACE
            matches = [match for match in matches
                       if match['status'] == 'UPCOMING' and not _kicked_off_before(match, started_by)]
            return sorted(matches, key=lambda match: match.get('kickoff') or '')[:limit]
        matches = [match for match in matches if match['status'] == 'FINISHED']
        return sorted(matches, key=lambda match: match.get('kickoff') or '', reverse=True)[:limit]

    def scorers(self, competition_id: str) -> List[Dict[str, Any]]:
        """Top scorers of one competition, when its provider supplies them."""
        if not competition_id.isdigit():
            raise FootballProviderError('Top scorers are only available for football-data.org competitions', 404)
        payload = self.football_data.scorers(int(competition_id))
        scorers = []
        for item in payload.get('scorers') or []:
            player, team = item.get('player') or {}, item.get('team') or {}
            scorers.append({
                'playerName': player.get('name') or 'Unknown player',
                'nationality': player.get('nationality'),
                'team': {'id': team.get('id'), 'name': team.get('name'), 'shortName': team.get('shortName'),
                         'crest': team.get('crest')},
                'goals': item.get('goals') if isinstance(item.get('goals'), int) else None,
                'assists': item.get('assists') if isinstance(item.get('assists'), int) else None,
                'penalties': item.get('penalties') if isinstance(item.get('penalties'), int) else None,
                'playedMatches': item.get('playedMatches') if isinstance(item.get('playedMatches'), int) else None,
            })
        return scorers

    def _fetch_competitions(self) -> List[Dict[str, Any]]:
        try:
            competitions = self.football_data.competitions()
        except FootballProviderError:
            if not self.api_football.enabled:
                raise
            competitions = []
        if not self.api_football.enabled:
            return competitions
        try:
            secondary = self.api_football.competitions()
        except FootballProviderError as exc:
            if not competitions:
                raise
            logger.info('Using football-data.org competitions only: %s', exc)
            return competitions

        known = {
            ((item.get('name') or '').casefold(), ((item.get('area') or {}).get('name') or '').casefold())
            for item in competitions
        }
        for item in secondary:
            league = item.get('league') or {}
            country = item.get('country') or {}
            seasons = item.get('seasons') or []
            current = next((season for season in seasons if season.get('current')), None)
            name, area = league.get('name') or 'Competition', country.get('name') or ''
            league_id, season_year = league.get('id'), (current or {}).get('year')
            if not isinstance(league_id, int) or not isinstance(season_year, int):
                continue
            key = (name.casefold(), area.casefold())
            if key in known:
                continue
            known.add(key)
            competitions.append({
                'id': f'api-football:{league_id}:{season_year}',
                'provider': 'api-football',
                'name': name,
                'emblem': league.get('logo'),
                'area': {'name': area},
                'plan': None,
                'currentSeason': {
                    'startDate': (current or {}).get('start'),
                    'endDate': (current or {}).get('end'),
                },
            })
        return competitions

    def matches(self, window: str = 'upcoming') -> List[Dict[str, Any]]:
        date_from, date_to = self._date_window(window)
        try:
            with collect_sources() as fetched:
                matches = self.football_data.matches(date_from.isoformat(), date_to.isoformat())
                # football-data.org sometimes answers a long date range with a saved copy that is hours or a
                # day old (finished games still "scheduled"). Short ranges come back current, so yesterday to
                # tomorrow is asked for on its own and its newer copies of those matches win.
                today = datetime.now(timezone.utc).date()
                try:
                    around_today = self.football_data.matches(
                        (today - timedelta(days=1)).isoformat(), (today + timedelta(days=1)).isoformat(),
                        cache_seconds=self.LIVE_TTL)
                except FootballProviderError as exc:
                    logger.info('Using the long-range football-data.org answer only: %s', exc)
                    around_today = []
                matches = _newest_copies(matches, around_today)
        except FootballProviderError as exc:
            if window == 'live':
                # A saved live score would be out of date: live scores come from a provider or not at all
                if not self.api_football.enabled:
                    raise
                return [
                    normalize_api_football_match(fixture)
                    for fixture in self.api_football.live_fixtures()
                ]
            normalized = self._from_store(
                'matches', 'football-data', 'matches',
                lambda: self.store.load_matches(date_from, date_to), exc)
        else:
            if window == 'live' and fetched and all(entry.get('stale') for entry in fetched):
                # A saved copy can't tell which matches are being played now
                raise FootballProviderError(
                    'Live scores are unavailable right now: the football data provider limit was reached', 503)
            normalized = [normalize_football_data_match(match) for match in matches]
            self._save('matches', 'football-data', 'matches', fetched,
                       self.store.save_matches if self.store else None, normalized)
        if window == 'live':
            normalized = [match for match in normalized if match['status'] == 'LIVE']
            if self.api_football.enabled:
                try:
                    secondary = [
                        normalize_api_football_match(fixture)
                        for fixture in self.api_football.live_fixtures()
                    ]
                except FootballProviderError as exc:
                    logger.info('Using football-data.org live scores only: %s', exc)
                else:
                    seen = {
                        (match['homeTeam']['name'].casefold(), match['awayTeam']['name'].casefold())
                        for match in normalized
                    }
                    for match in secondary:
                        teams = (
                            match['homeTeam']['name'].casefold(),
                            match['awayTeam']['name'].casefold(),
                        )
                        if teams not in seen:
                            normalized.append(match)
                            seen.add(teams)
        elif window in ('upcoming', 'week'):
            # Never list a match whose kickoff has clearly passed, whatever the provider's status says
            started_by = datetime.now(timezone.utc) - _UPCOMING_GRACE
            normalized = [match for match in normalized
                          if match['status'] == 'UPCOMING' and not _kicked_off_before(match, started_by)]
        elif window == 'recent':
            normalized = [match for match in normalized if match['status'] == 'FINISHED']
        return sorted(normalized, key=lambda match: match.get('kickoff') or '')

    def match(self, provider_match_id: str) -> Dict[str, Any]:
        provider_match_id = provider_match_id.strip()
        if provider_match_id.isdigit():
            # A link with only the number: football-data.org is the main source of match ids
            provider_match_id = f'football-data:{provider_match_id}'
        provider, separator, raw_id = provider_match_id.partition(':')
        if not separator or provider not in ('football-data', 'api-football') or not raw_id.isdigit():
            raise FootballProviderError('This match link is not valid. Open the match from the fixtures list.', 404)
        try:
            with collect_sources() as fetched:
                match = self._fetch_match(provider, int(raw_id))
        except FootballProviderError as exc:
            return self._from_store(f'match:{provider_match_id}', provider, 'match',
                                    lambda: self.store.load_match(provider_match_id), exc)
        self._save(f'match:{provider_match_id}', provider, 'match', fetched,
                   self.store.save_matches if self.store else None, [match])
        return match

    def _fetch_match(self, provider: str, raw_id: int) -> Dict[str, Any]:
        if provider == 'api-football':
            details = self.api_football.match_details(raw_id)
            match = normalize_api_football_match(details['fixture'])
            match.update({
                'events': normalize_api_football_events(details['events']),
                'lineups': details['lineups'],
                'statistics': details['statistics'],
            })
            return match
        match = self.football_data.match(raw_id)
        if not match:
            raise FootballProviderError('Match not found', 404)
        return normalize_football_data_match(match)

    def standings(self, competition_id: str) -> Dict[str, Any]:
        if competition_id.startswith('api-football:'):
            parts = competition_id.split(':')
            if len(parts) != 3 or not parts[1].isdigit() or not parts[2].isdigit():
                raise FootballProviderError('Invalid competition identifier', 400)
            payload = self.api_football.standings(int(parts[1]), int(parts[2]))
            league = ((payload[0].get('league') or {}) if payload else {})
            tables = league.get('standings') or []
            rows = tables[0] if tables else []
            return {
                'provider': 'api-football',
                'standings': [{
                    'type': 'TOTAL',
                    'table': [{
                        'position': row.get('rank'),
                        'team': {'name': (row.get('team') or {}).get('name'),
                                 'crest': (row.get('team') or {}).get('logo')},
                        'playedGames': ((row.get('all') or {}).get('played')),
                        'points': row.get('points'),
                    } for row in rows],
                }],
            }
        if not competition_id.isdigit():
            raise FootballProviderError('Invalid competition identifier', 400)
        return self.football_data.standings(int(competition_id))

    @staticmethod
    def _date_window(window: str) -> Tuple[Any, Any]:
        if window not in ('live', 'upcoming', 'recent', 'week'):
            raise FootballProviderError('window must be live, upcoming, recent, or week', 400)
        today = datetime.now(timezone.utc).date()
        # All dashboard panels share the same date window and provider cache entries.
        return today - timedelta(days=7), today + timedelta(days=7)


class LiveScoreService:
    def __init__(self, fixtures_service: Optional[FootballFixturesService] = None):
        self.fixtures_service = fixtures_service or FootballFixturesService()

    def live_matches(self) -> List[Dict[str, Any]]:
        return self.fixtures_service.matches('live')


class VideoProviderService:
    def __init__(self, scorebat: Optional[ScoreBatProvider] = None):
        self.scorebat = scorebat or ScoreBatProvider()

    def videos(self) -> List[Dict[str, Any]]:
        return self.scorebat.feed()


class MatchAvailabilityService:
    """Playback for a match: only streams an admin verified and football_streaming.authorize() accepts."""

    def __init__(self, registry=None):
        self._registry = registry

    @property
    def registry(self):
        if self._registry is None:
            from football_streaming import streaming_registry
            self._registry = streaming_registry
        return self._registry

    def availability(self, match: Dict[str, Any], country: Optional[str] = None) -> Dict[str, Any]:
        return self.registry.availability(match, country)


_football_store = FootballStore()
# Every provider answer is also saved in the database (served after restarts and when limits are reached)
football_providers.snapshot_store = _football_store
football_fixtures_service = FootballFixturesService(store=_football_store)
live_score_service = LiveScoreService(football_fixtures_service)
video_provider_service = VideoProviderService()
match_availability_service = MatchAvailabilityService()


def sports_provider_registry() -> List[Dict[str, Any]]:
    providers = [provider for provider in provider_registry()
                 if provider.get('type') != 'official_viewing_link']  # listed by streamingProviders
    store = football_fixtures_service.store
    if store is not None:
        for provider in providers:
            if provider.get('id') in ('football-data', 'api-football'):
                provider['lastSync'] = store.last_sync(provider['id'])
    return providers
