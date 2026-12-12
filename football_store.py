"""Saved copies of football provider data (the football_* tables in database.py).

Matches, competitions and teams are saved as they are fetched, at most once a minute per
dataset, and read back when a provider fails, so the sports pages survive restarts and
outages. A saved copy never replaces a newer one: matches compare the provider's
lastUpdated. Saving never breaks a page: database errors are logged and ignored.
"""
import logging
import threading
import time
from datetime import datetime, timedelta, timezone
from typing import Any, Callable, Dict, Iterable, List, Optional

from database import (
    FootballApiSnapshot,
    FootballCompetition,
    FootballCompetitionTeam,
    FootballMatch,
    FootballMatchEvent,
    FootballSyncLog,
    FootballTeam,
    SessionLocal,
)

logger = logging.getLogger(__name__)

SAVE_INTERVAL_SECONDS = 60
_CHUNK = 200


def parse_utc(value: Any) -> Optional[datetime]:
    """'2026-12-11T19:30:00Z' -> naive UTC datetime; None when it isn't a date."""
    if not isinstance(value, str) or not value:
        return None
    try:
        parsed = datetime.fromisoformat(value.replace('Z', '+00:00'))
    except ValueError:
        return None
    if parsed.tzinfo is not None:
        parsed = parsed.astimezone(timezone.utc).replace(tzinfo=None)
    return parsed


def utc_iso(value: Optional[datetime]) -> Optional[str]:
    return value.replace(microsecond=0).isoformat() + 'Z' if value else None


def _chunks(items: List[Any]) -> Iterable[List[Any]]:
    for start in range(0, len(items), _CHUNK):
        yield items[start:start + _CHUNK]


def _team_ref(provider: str, team: Dict[str, Any]) -> Optional[str]:
    raw = (team or {}).get('id')
    return f'{provider}:{raw}' if raw is not None else None


def _int(value: Any) -> Optional[int]:
    return value if isinstance(value, int) and not isinstance(value, bool) else None


class FootballStore:
    def __init__(self, session_factory: Callable = SessionLocal,
                 save_interval: float = SAVE_INTERVAL_SECONDS):
        self._session_factory = session_factory
        self.save_interval = save_interval
        self._last_saved: Dict[str, float] = {}
        self._lock = threading.Lock()

    # -- throttling ---------------------------------------------------------

    def due(self, key: str) -> bool:
        """True at most once per save_interval for each key (claims the slot)."""
        now = time.monotonic()
        with self._lock:
            last = self._last_saved.get(key)
            if last is not None and now - last < self.save_interval:
                return False
            self._last_saved[key] = now
            return True

    def _run(self, action: str, work: Callable[[Any], Any], default: Any = None) -> Any:
        session = self._session_factory()
        try:
            result = work(session)
            session.commit()
            return result
        except Exception as exc:  # the database must never break the sports pages
            session.rollback()
            logger.warning('Football store could not %s: %s', action, exc.__class__.__name__)
            return default
        finally:
            session.close()

    # -- matches ------------------------------------------------------------

    def save_matches(self, matches: List[Dict[str, Any]]) -> int:
        """Inserts or updates matches; an older copy never overwrites a newer one. Returns rows written."""
        by_id = {match['id']: match for match in matches if match.get('id')}
        if not by_id:
            return 0

        def work(session) -> int:
            written = 0
            now = datetime.utcnow()
            for ids in _chunks(list(by_id)):
                existing = {row.id: row for row in session.query(FootballMatch).filter(FootballMatch.id.in_(ids))}
                for match_id in ids:
                    match = by_id[match_id]
                    row = existing.get(match_id)
                    incoming = match.get('lastUpdated')
                    if row is not None and row.provider_updated_at and incoming and incoming < row.provider_updated_at:
                        continue  # what we hold is newer
                    if row is None:
                        row = FootballMatch(id=match_id)
                        session.add(row)
                    self._fill_match(row, match, now)
                    written += 1
                    if match.get('events'):
                        session.query(FootballMatchEvent).filter(FootballMatchEvent.match_id == match_id).delete()
                        session.add_all(self._events(match_id, match))
            return written

        return self._run('save matches', work, 0)

    @staticmethod
    def _fill_match(row: FootballMatch, match: Dict[str, Any], now: datetime) -> None:
        provider = match.get('provider') or 'football-data'
        score = match.get('score') or {}
        competition = match.get('competition') or {}
        data = {key: value for key, value in match.items() if key not in ('events', 'playback', 'videos')}
        row.provider = provider
        row.competition_id = (f'{provider}:{competition["id"]}'
                              if competition.get('id') is not None else None)
        row.competition_name = competition.get('name')
        row.home_team_id = _team_ref(provider, match.get('homeTeam'))
        row.away_team_id = _team_ref(provider, match.get('awayTeam'))
        row.home_team_name = (match.get('homeTeam') or {}).get('name')
        row.away_team_name = (match.get('awayTeam') or {}).get('name')
        row.kickoff = parse_utc(match.get('kickoff'))
        row.status = match.get('status') or 'UNKNOWN'
        row.status_detail = match.get('statusDetail')
        row.minute = _int(match.get('minute'))
        row.score_home = _int(score.get('home'))
        row.score_away = _int(score.get('away'))
        row.provider_updated_at = match.get('lastUpdated')
        row.data = data
        row.synced_at = now

    @staticmethod
    def _events(match_id: str, match: Dict[str, Any]) -> List[FootballMatchEvent]:
        provider = match.get('provider') or 'football-data'
        return [FootballMatchEvent(
            match_id=match_id,
            event_type=event.get('type') or 'other',
            detail=event.get('detail'),
            minute=_int(event.get('minute')),
            extra_minute=_int(event.get('extraMinute')),
            team_id=f'{provider}:{event["teamId"]}' if event.get('teamId') is not None else None,
            team_name=event.get('teamName'),
            player_name=event.get('playerName'),
        ) for event in match.get('events') or []]

    def load_matches(self, date_from, date_to) -> List[Dict[str, Any]]:
        """Saved matches kicking off from date_from to date_to (dates, both included)."""
        start = datetime(date_from.year, date_from.month, date_from.day)
        end = datetime(date_to.year, date_to.month, date_to.day) + timedelta(days=1)

        def work(session) -> List[Dict[str, Any]]:
            rows = (session.query(FootballMatch)
                    .filter(FootballMatch.kickoff >= start, FootballMatch.kickoff < end)
                    .order_by(FootballMatch.kickoff).all())
            return [self._saved_match(row, session) for row in rows]

        return self._run('read matches', work, [])

    def load_match(self, match_id: str) -> Optional[Dict[str, Any]]:
        def work(session) -> Optional[Dict[str, Any]]:
            row = session.get(FootballMatch, match_id)
            return self._saved_match(row, session, with_events=True) if row else None

        return self._run('read a match', work)

    @staticmethod
    def _saved_match(row: FootballMatch, session, with_events: bool = False) -> Dict[str, Any]:
        match = dict(row.data or {})
        match['savedAt'] = utc_iso(row.synced_at)
        match['events'] = []
        match['videos'] = []
        match['playback'] = {'available': False, 'type': None, 'provider': None, 'url': None,
                             'embedAllowed': False}
        if with_events:
            events = (session.query(FootballMatchEvent).filter(FootballMatchEvent.match_id == row.id)
                      .order_by(FootballMatchEvent.minute, FootballMatchEvent.extra_minute, FootballMatchEvent.id))
            match['events'] = [{
                'type': event.event_type, 'detail': event.detail, 'minute': event.minute,
                'extraMinute': event.extra_minute,
                'teamId': _raw_id(event.team_id), 'teamName': event.team_name, 'playerName': event.player_name,
            } for event in events]
        return match

    # -- competitions and teams ----------------------------------------------

    def save_competitions(self, competitions: List[Dict[str, Any]]) -> int:
        items = [item for item in competitions if item.get('id') is not None]

        def work(session) -> int:
            now = datetime.utcnow()
            for item in items:
                provider = item.get('provider') or 'football-data'
                key = str(item['id']) if str(item['id']).startswith(provider) else f'{provider}:{item["id"]}'
                season = item.get('currentSeason') or {}
                row = session.get(FootballCompetition, key) or FootballCompetition(id=key)
                row.provider = provider
                row.name = item.get('name') or 'Competition'
                row.code = item.get('code')
                row.area = (item.get('area') or {}).get('name')
                row.emblem = item.get('emblem')
                row.season_start = season.get('startDate')
                row.season_end = season.get('endDate')
                row.data = item
                row.synced_at = now
                session.merge(row)
            return len(items)

        return self._run('save competitions', work, 0)

    def load_competitions(self) -> List[Dict[str, Any]]:
        def work(session) -> List[Dict[str, Any]]:
            rows = session.query(FootballCompetition).order_by(FootballCompetition.name).all()
            return [dict(row.data or {}, savedAt=utc_iso(row.synced_at)) for row in rows]

        return self._run('read competitions', work, [])

    def save_teams(self, competition_id: str, teams: List[Dict[str, Any]]) -> int:
        items = [team for team in teams if team.get('id')]
        competition_key = competition_id if ':' in competition_id else f'football-data:{competition_id}'

        def work(session) -> int:
            now = datetime.utcnow()
            for team in items:
                row = session.get(FootballTeam, team['id']) or FootballTeam(id=team['id'])
                row.provider = team.get('provider') or 'football-data'
                row.name = team.get('name') or 'Unknown team'
                row.short_name = team.get('shortName')
                row.tla = team.get('tla')
                row.crest = team.get('crest')
                row.venue = team.get('venue')
                row.founded = _int(team.get('founded'))
                row.provider_updated_at = team.get('lastUpdated')
                row.synced_at = now
                session.merge(row)
            session.query(FootballCompetitionTeam).filter(
                FootballCompetitionTeam.competition_id == competition_key).delete()
            session.add_all(FootballCompetitionTeam(competition_id=competition_key, team_id=team['id'])
                            for team in items)
            return len(items)

        return self._run('save teams', work, 0)

    def load_teams(self, competition_id: str) -> List[Dict[str, Any]]:
        competition_key = competition_id if ':' in competition_id else f'football-data:{competition_id}'

        def work(session) -> List[Dict[str, Any]]:
            rows = (session.query(FootballTeam)
                    .join(FootballCompetitionTeam, FootballCompetitionTeam.team_id == FootballTeam.id)
                    .filter(FootballCompetitionTeam.competition_id == competition_key)
                    .order_by(FootballTeam.name).all())
            return [{
                'id': row.id, 'provider': row.provider, 'competitionId': competition_id,
                'name': row.name, 'shortName': row.short_name, 'tla': row.tla, 'crest': row.crest,
                'venue': row.venue, 'founded': row.founded, 'lastUpdated': row.provider_updated_at,
                'savedAt': utc_iso(row.synced_at),
            } for row in rows]

        return self._run('read teams', work, [])

    def team_counts(self) -> Dict[str, int]:
        """{'football-data:2021': 20, ...}: how many teams each saved competition lists."""
        from sqlalchemy import func

        def work(session) -> Dict[str, int]:
            rows = (session.query(FootballCompetitionTeam.competition_id, func.count(FootballCompetitionTeam.team_id))
                    .group_by(FootballCompetitionTeam.competition_id).all())
            return {competition_id: count for competition_id, count in rows}

        return self._run('count teams', work, {})

    # -- provider answers -----------------------------------------------------

    def load_snapshot(self, key: str) -> Optional[Dict[str, Any]]:
        """{'payload', 'fetchedAt', 'age'} of the saved answer for a provider request, or None."""
        def work(session) -> Optional[Dict[str, Any]]:
            row = session.get(FootballApiSnapshot, key[:255])
            if row is None:
                return None
            return {'payload': row.payload, 'fetchedAt': utc_iso(row.fetched_at),
                    'age': (datetime.utcnow() - row.fetched_at).total_seconds()}

        return self._run('read a saved answer', work)

    def save_snapshot(self, key: str, provider: str, dataset: str, payload: Any, fetched_at: str) -> None:
        def work(session) -> None:
            session.merge(FootballApiSnapshot(
                cache_key=key[:255], provider=provider, dataset=dataset[:40], payload=payload,
                fetched_at=parse_utc(fetched_at) or datetime.utcnow()))

        self._run('save an answer', work)

    # -- sync log -----------------------------------------------------------

    def log_sync(self, provider: str, dataset: str, status: str, items: int = 0,
                 error: Optional[str] = None) -> None:
        def work(session) -> None:
            session.add(FootballSyncLog(provider=provider, dataset=dataset, status=status,
                                        items=items, error=(error or '')[:500] or None))

        self._run('write the sync log', work)

    def recent_syncs(self, limit: int = 50) -> List[Dict[str, Any]]:
        def work(session) -> List[Dict[str, Any]]:
            rows = session.query(FootballSyncLog).order_by(FootballSyncLog.id.desc()).limit(limit).all()
            return [{'provider': row.provider, 'dataset': row.dataset, 'status': row.status,
                     'items': row.items, 'error': row.error, 'at': utc_iso(row.created_at)} for row in rows]

        return self._run('read the sync log', work, [])

    def last_sync(self, provider: str) -> Optional[Dict[str, Any]]:
        def work(session) -> Optional[Dict[str, Any]]:
            row = (session.query(FootballSyncLog).filter(FootballSyncLog.provider == provider)
                   .order_by(FootballSyncLog.id.desc()).first())
            return {'dataset': row.dataset, 'status': row.status, 'items': row.items,
                    'error': row.error, 'at': utc_iso(row.created_at)} if row else None

        return self._run('read the sync log', work)


def _raw_id(value: Optional[str]) -> Any:
    if not value:
        return None
    raw = value.rpartition(':')[2]
    return int(raw) if raw.isdigit() else raw
