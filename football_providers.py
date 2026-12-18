"""Adapters for football data and officially published video destinations."""
import hashlib
import logging
import random
import threading
import time
from collections import OrderedDict, deque
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import datetime, timedelta, timezone
from html.parser import HTMLParser
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import urlparse

import requests
from sqlalchemy.dialects.postgresql import insert as postgres_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert

from config import api_config
from database import ProviderApiUsage, close_db, get_db
from utils import cache_manager

logger = logging.getLogger(__name__)

FOOTBALL_DATA_BASE_URL = 'https://api.football-data.org/v4'
API_FOOTBALL_BASE_URL = 'https://v3.football.api-sports.io'
SPORTMONKS_BASE_URL = 'https://api.sportmonks.com/v3/football'
SCOREBAT_FREE_FEED_URL = 'https://www.scorebat.com/video-api/v3/free-feed/'
SCOREBAT_TOKEN_FEED_URL = 'https://www.scorebat.com/video-api/v3/feed/'


class FootballProviderError(Exception):
    def __init__(self, message: str, status_code: int = 502):
        super().__init__(message)
        self.status_code = status_code


# ---------------------------------------------------------------------------
# Shared request machinery for the data providers: rate limits, retries with
# growing waits, one upstream call per cache key at a time, the last good copy
# of every answer (served, marked stale, when a provider fails or a quota is
# reached), provider health, and the source and fetch time of each dataset.
# ---------------------------------------------------------------------------

def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace('+00:00', 'Z')


class SlidingWindowLimiter:
    """At most `limit` calls in any `window` seconds, across all threads of this process."""

    def __init__(self, limit: int, window: float):
        self.limit = limit
        self.window = window
        self._calls: deque = deque()
        self._blocked_until = 0.0
        self._lock = threading.Lock()
        self.total = 0  # calls made since start; tells a caller whether it caused one

    def acquire(self, max_wait: float) -> bool:
        """Takes a slot, waiting up to `max_wait` seconds for one; False when none frees up in time."""
        deadline = time.monotonic() + max_wait
        while True:
            with self._lock:
                now = time.monotonic()
                while self._calls and now - self._calls[0] >= self.window:
                    self._calls.popleft()
                wait = self._blocked_until - now
                if wait <= 0 and len(self._calls) < self.limit:
                    self._calls.append(now)
                    self.total += 1
                    return True
                if wait <= 0:
                    wait = self._calls[0] + self.window - now
            if now + wait > deadline:
                return False
            time.sleep(max(wait, 0.01))

    def block_for(self, seconds: float) -> None:
        """The provider said its counter resets in `seconds`: make no call before then."""
        with self._lock:
            self._blocked_until = max(self._blocked_until, time.monotonic() + max(seconds, 0))

    def used(self) -> int:
        with self._lock:
            now = time.monotonic()
            return sum(1 for moment in self._calls if now - moment < self.window)

    def reset(self) -> None:
        with self._lock:
            self._calls.clear()
            self._blocked_until = 0.0


class ProviderHealth:
    """Success and failure record per provider, shown in the provider registry."""

    def __init__(self):
        self._lock = threading.Lock()
        self._state: Dict[str, Dict[str, Any]] = {}

    def _entry(self, provider: str) -> Dict[str, Any]:
        return self._state.setdefault(provider, {
            'lastSuccessAt': None, 'lastFailureAt': None, 'lastError': None,
            'consecutiveFailures': 0, 'requests': 0, 'failures': 0,
        })

    def success(self, provider: str) -> None:
        with self._lock:
            entry = self._entry(provider)
            entry.update(lastSuccessAt=_utc_now_iso(), consecutiveFailures=0)
            entry['requests'] += 1

    def failure(self, provider: str, message: str) -> None:
        with self._lock:
            entry = self._entry(provider)
            entry.update(lastFailureAt=_utc_now_iso(), lastError=message)
            entry['consecutiveFailures'] += 1
            entry['requests'] += 1
            entry['failures'] += 1

    def snapshot(self, provider: str) -> Dict[str, Any]:
        with self._lock:
            entry = dict(self._entry(provider))
        failures = entry['consecutiveFailures']
        entry['status'] = ('unused' if not entry['requests'] else
                           'down' if failures >= 3 else 'degraded' if failures else 'ok')
        return entry

    def reset(self) -> None:
        with self._lock:
            self._state.clear()


class _LastGoodStore:
    """Most recent successful answer per cache key (bounded), for use when a provider fails."""

    def __init__(self, max_entries: int = 400):
        self.max_entries = max_entries
        self._items: 'OrderedDict[str, Tuple[Any, str, float]]' = OrderedDict()
        self._lock = threading.Lock()

    def put(self, key: str, payload: Any, fetched_at: str) -> None:
        with self._lock:
            self._items[key] = (payload, fetched_at, time.time())
            self._items.move_to_end(key)
            while len(self._items) > self.max_entries:
                self._items.popitem(last=False)

    def get(self, key: str, max_age: float) -> Optional[Tuple[Any, str]]:
        with self._lock:
            item = self._items.get(key)
        if item is None or time.time() - item[2] > max_age:
            return None
        return item[0], item[1]

    def reset(self) -> None:
        with self._lock:
            self._items.clear()


provider_health = ProviderHealth()
_last_good = _LastGoodStore()
# The database copy of every answer (football_store.FootballStore), set by football_service for the
# app. None keeps everything in memory (tests).
snapshot_store = None
# Saved answers are served for this long when the provider fails, whatever the dataset
SNAPSHOT_MAX_AGE = 7 * 86400
# A request the provider answered 404 (e.g. standings of a finished tournament) isn't repeated for this long
NOT_AVAILABLE_SECONDS = 6 * 3600
_not_available: Dict[str, float] = {}
# football-data.org's free plan allows 10 calls a minute
football_data_limiter = SlidingWindowLimiter(limit=10, window=60.0)
# Sportmonks allows 3,000 calls an hour per entity on the Free plan (fixtures and livescores share one
# entity); this single guard keeps all its calls under 2,500 an hour, whatever the plan
sportmonks_limiter = SlidingWindowLimiter(limit=2500, window=3600.0)
_key_locks: Dict[str, threading.Lock] = {}
_key_locks_guard = threading.Lock()
_sources: ContextVar[Optional[List[Dict[str, Any]]]] = ContextVar('football_sources', default=None)


@contextmanager
def collect_sources():
    """Collects the source of every dataset read inside the block (provider, fetch time, stale).

    Blocks can be nested: what an inner block collects is also added to the outer one.
    """
    outer = _sources.get()
    token = _sources.set([])
    try:
        yield _sources.get()
    finally:
        inner = _sources.get() or []
        _sources.reset(token)
        if outer is not None:
            outer.extend(entry for entry in inner if entry not in outer)


def note_source(provider: str, dataset: str, fetched_at: str, stale: bool = False,
                error: Optional[str] = None) -> None:
    """Records where a dataset came from, for the `sources` list of the current API answer."""
    _note_source(provider, dataset, fetched_at, stale, error)


def _note_source(provider: str, dataset: str, fetched_at: str, stale: bool = False,
                 error: Optional[str] = None) -> None:
    sources = _sources.get()
    if sources is None:
        return
    entry = {'provider': provider, 'dataset': dataset, 'fetchedAt': fetched_at, 'stale': stale}
    if error:
        entry['error'] = error
    if entry not in sources:
        sources.append(entry)


def _key_lock(key: str) -> threading.Lock:
    with _key_locks_guard:
        return _key_locks.setdefault(key, threading.Lock())


def reset_provider_state() -> None:
    """Clears caches, saved copies, limits and health (tests, or after changing keys)."""
    cache_manager.clear('football_data')
    cache_manager.clear('api_football')
    cache_manager.clear('sportmonks')
    _last_good.reset()
    _not_available.clear()
    provider_health.reset()
    football_data_limiter.reset()
    sportmonks_limiter.reset()


def _snapshot(full_key: str) -> Optional[Dict[str, Any]]:
    if snapshot_store is None:
        return None
    try:
        return snapshot_store.load_snapshot(full_key)
    except Exception:  # the database must never break the sports pages
        logger.warning('Could not read a saved football answer')
        return None


def _save_snapshot(full_key: str, provider: str, dataset: str, payload: Any, fetched_at: str) -> None:
    if snapshot_store is None:
        return
    try:
        snapshot_store.save_snapshot(full_key, provider, dataset, payload, fetched_at)
    except Exception:
        logger.warning('Could not save a football answer')


def _cached_dataset(provider: str, cache_name: str, key: str, ttl: int, max_stale: float,
                    dataset: str, loader) -> Any:
    """The freshest answer that keeps within the provider's limits:

    1. this process's cache, while it is within `ttl`;
    2. the database copy, while it is within `ttl` (after a restart, no call is needed);
    3. one upstream call per key at a time, saved in memory and in the database;
    4. when that call fails or a limit is reached: the last good copy, from memory or the
       database (up to SNAPSHOT_MAX_AGE), marked stale in `sources`.
    """
    full_key = f'{cache_name}:{key}'
    hit = cache_manager.get(cache_name, key, ttl)
    if hit is None:
        with _key_lock(full_key):
            hit = cache_manager.get(cache_name, key, ttl)  # another thread may have just fetched it
            if hit is None:
                refused_at = _not_available.get(full_key)
                if refused_at is not None and time.monotonic() - refused_at < NOT_AVAILABLE_SECONDS:
                    raise FootballProviderError(f'{provider} has no {dataset} for this request', 404)
                saved = _snapshot(full_key)
                if saved is not None and saved['age'] < ttl:
                    hit = (saved['payload'], saved['fetchedAt'])
                    cache_manager.set(cache_name, key, hit)
                    _last_good.put(full_key, *hit)
                else:
                    try:
                        payload = loader()
                    except FootballProviderError as exc:
                        if exc.status_code == 404:
                            _not_available[full_key] = time.monotonic()
                            raise
                        last = _last_good.get(full_key, max_stale)
                        if last is None and saved is not None and saved['age'] <= max(max_stale, SNAPSHOT_MAX_AGE):
                            last = (saved['payload'], saved['fetchedAt'])
                        if last is None:
                            raise
                        logger.info('%s failed (%s); serving the copy fetched at %s', provider, exc, last[1])
                        _note_source(provider, dataset, last[1], stale=True, error=str(exc))
                        return last[0]
                    hit = (payload, _utc_now_iso())
                    cache_manager.set(cache_name, key, hit)
                    _last_good.put(full_key, *hit)
                    _save_snapshot(full_key, provider, dataset, *hit)
    payload, fetched_at = hit
    _note_source(provider, dataset, fetched_at)
    return payload


def _dataset_name(path: str) -> str:
    """'competitions/2021/teams' -> 'teams', 'matches/501' -> 'match', 'fixtures/events' -> 'events'."""
    parts = [part for part in path.strip('/').split('/') if part]
    words = [part for part in parts if not part.isdigit()]
    name = words[-1] if words else path
    return name[:-2] if parts and parts[-1].isdigit() and name.endswith('es') else name


def _retry_wait(attempt: int) -> float:
    return min(0.5 * (2 ** attempt), 4.0) + random.uniform(0, 0.25)


def _fetch_json(provider: str, url: str, headers: Dict[str, str], params: Dict[str, Any],
                attempts: int = 3, limiter: Optional[SlidingWindowLimiter] = None,
                before_attempt=None, max_total_wait: float = 6.0, label: Optional[str] = None) -> Any:
    """GET with retries for network errors, 5xx and 429; raises FootballProviderError.

    `provider` is the registry id (health records); `label` names it in messages.
    """
    name = label or provider
    waited = 0.0
    last_error = FootballProviderError(f'{name} is unavailable')
    for attempt in range(attempts):
        if limiter is not None and not limiter.acquire(max_wait=max(0.0, max_total_wait - waited)):
            last_error = FootballProviderError(f'{name} request limit reached; try again shortly', 429)
            break
        if before_attempt is not None:
            before_attempt()  # e.g. API-Football's daily budget; raises when used up
        response = None
        try:
            response = requests.get(url, headers=headers, params=params, timeout=api_config.REQUEST_TIMEOUT)
            status = response.status_code
            if status == 429:
                reset = _reset_seconds(response)
                if limiter is not None and reset is not None:
                    limiter.block_for(reset)
                last_error = FootballProviderError(f'{name} request limit reached', 429)
                wait = reset if reset is not None else _retry_wait(attempt)
            elif status >= 500:
                last_error = FootballProviderError(f'{name} is unavailable', status)
                wait = _retry_wait(attempt)
            else:
                response.raise_for_status()
                payload = response.json()
                provider_health.success(provider)
                return payload
        except requests.RequestException as exc:
            status = response.status_code if response is not None else 502
            if response is not None and 400 <= status < 500:
                reason = _provider_reason(response)
                detail = f'HTTP {status}: {reason}' if reason else f'HTTP {status}'
                provider_health.failure(provider, detail)
                logger.warning('%s request failed (%s)', name, detail)
                raise FootballProviderError(f'{name} rejected the request ({detail})', status) from exc
            last_error = FootballProviderError(f'{name} is unavailable', 502)
            wait = _retry_wait(attempt)
        except ValueError as exc:
            provider_health.failure(provider, 'invalid JSON')
            raise FootballProviderError(f'{name} returned invalid JSON') from exc
        if attempt == attempts - 1 or waited + wait > max_total_wait:
            break
        time.sleep(wait)
        waited += wait
    provider_health.failure(provider, str(last_error))
    logger.warning('%s request failed: %s', name, last_error)
    raise last_error


def _provider_reason(response) -> Optional[str]:
    """The provider's own short explanation of a refused request ("Your API token is invalid." ...).

    Shown to visitors and logged, so any configured key is cut out and the text is kept short.
    """
    try:
        body = response.json()
    except Exception:  # no JSON body: the status code alone will do
        return None
    if not isinstance(body, dict):
        return None
    reason = next((body[key] for key in ('message', 'error') if isinstance(body.get(key), str)), None)
    if not reason:
        return None
    for secret in (api_config.FOOTBALL_DATA_API_KEY, api_config.SPORTMONKS_API_TOKEN, api_config.API_FOOTBALL_KEY):
        if secret and secret.strip():
            reason = reason.replace(secret.strip(), '[key]')
    reason = ' '.join(reason.split())
    return reason[:160] + ('…' if len(reason) > 160 else '')


def _reset_seconds(response) -> Optional[float]:
    """Seconds until the provider's request counter resets (football-data.org and Retry-After headers)."""
    headers = getattr(response, 'headers', None) or {}
    for name in ('X-RequestCounter-Reset', 'Retry-After'):
        value = headers.get(name) if hasattr(headers, 'get') else None
        if isinstance(value, str) and value.strip().isdigit():
            return float(value.strip())
    return None


def _safe_provider_url(value: Any, hosts: tuple) -> Optional[str]:
    if not isinstance(value, str):
        return None
    try:
        parsed = urlparse(value.strip())
        port = parsed.port
    except ValueError:
        return None
    if (
        parsed.scheme != 'https'
        or (parsed.hostname or '').lower() not in hosts
        or parsed.username is not None
        or parsed.password is not None
        or port not in (None, 443)
    ):
        return None
    return value.strip()


class _EmbedParser(HTMLParser):
    def __init__(self):
        super().__init__()
        self.urls: List[str] = []

    def handle_starttag(self, tag: str, attrs: list) -> None:
        if tag.lower() != 'iframe':
            return
        src = dict(attrs).get('src')
        embed_url = _safe_provider_url(src, ('scorebat.com', 'www.scorebat.com'))
        if embed_url and not urlparse(embed_url).path.startswith('/embed/'):
            embed_url = None
        if embed_url and embed_url not in self.urls:
            self.urls.append(embed_url)


class FootballDataService:
    """Cached football-data.org client; its API key is only sent server-side."""

    MAX_MATCH_RANGE_DAYS = 10

    # Cache times: competitions and teams 24 h; standings 1 h; the shared 14-day match window 15 min;
    # yesterday-to-tomorrow 1 min (live scores; the free plan allows 10 calls a minute in all).
    COMPETITIONS_TTL = 86400
    TEAMS_TTL = 86400
    STANDINGS_TTL = 3600
    MATCHES_TTL = 900
    MATCH_TTL = 120
    # One competition's season fixtures or results, and its top scorers (Competitions page)
    COMPETITION_MATCHES_TTL = 1800
    SCORERS_TTL = 3 * 3600

    def _get(self, path: str, params: Optional[Dict[str, Any]] = None,
             cache_seconds: int = 300, max_stale: float = 6 * 3600) -> Dict[str, Any]:
        if not api_config.FOOTBALL_DATA_API_KEY:
            raise FootballProviderError('FOOTBALL_DATA_API_KEY is not configured', 503)

        params = params or {}
        key = f'{path}?{sorted(params.items())}'
        url = f'{FOOTBALL_DATA_BASE_URL}/{path.lstrip("/")}'

        def load() -> Dict[str, Any]:
            payload = _fetch_json(
                'football-data', url, {'X-Auth-Token': api_config.FOOTBALL_DATA_API_KEY}, params,
                limiter=football_data_limiter, label='football-data.org',
            )
            if not isinstance(payload, dict):
                raise FootballProviderError('football-data.org returned an unexpected response')
            return payload

        return _cached_dataset('football-data', 'football_data', key, cache_seconds, max_stale,
                               _dataset_name(path), load)

    def competitions(self) -> List[Dict[str, Any]]:
        return self._get('competitions', cache_seconds=self.COMPETITIONS_TTL,
                         max_stale=7 * 86400).get('competitions') or []

    def teams(self, competition_id: int) -> Dict[str, Any]:
        return self._get(f'competitions/{competition_id}/teams', cache_seconds=self.TEAMS_TTL,
                         max_stale=7 * 86400)

    def matches(self, date_from: str, date_to: str, status: Optional[str] = None,
                cache_seconds: Optional[int] = None) -> List[Dict[str, Any]]:
        try:
            range_start = datetime.strptime(date_from, '%Y-%m-%d').date()
            range_end = datetime.strptime(date_to, '%Y-%m-%d').date()
        except ValueError as exc:
            raise FootballProviderError('Invalid match date range', 400) from exc
        if range_end <= range_start:
            raise FootballProviderError('dateTo must be after dateFrom', 400)

        matches = []
        chunk_start = range_start
        while chunk_start < range_end:
            chunk_end = min(
                chunk_start + timedelta(days=self.MAX_MATCH_RANGE_DAYS),
                range_end,
            )
            params = {
                'dateFrom': chunk_start.isoformat(),
                'dateTo': chunk_end.isoformat(),
            }
            if status:
                params['status'] = status
            matches.extend(self._get('matches', params, cache_seconds=cache_seconds or self.MATCHES_TTL)
                           .get('matches') or [])
            chunk_start = chunk_end

        # Chunks share their boundary day; keep the most recently updated copy of each match
        unique_matches = {}
        for match in matches:
            match_id = match.get('id')
            if match_id is None:
                unique_matches[f'no-id:{len(unique_matches)}'] = match
                continue
            existing = unique_matches.get(match_id)
            if existing is None or (match.get('lastUpdated') or '') >= (existing.get('lastUpdated') or ''):
                unique_matches[match_id] = match
        return list(unique_matches.values())

    def match(self, match_id: int) -> Dict[str, Any]:
        payload = self._get(f'matches/{match_id}', cache_seconds=self.MATCH_TTL, max_stale=3600)
        # v4 answers with the match itself; some older answers wrapped it in "match"
        return payload.get('match') or (payload if payload.get('id') is not None else {})

    def standings(self, competition_id: int) -> Dict[str, Any]:
        return self._get(f'competitions/{competition_id}/standings', cache_seconds=self.STANDINGS_TTL,
                         max_stale=86400)

    def competition_matches(self, competition_id: int, status: str) -> List[Dict[str, Any]]:
        """The season's matches of one competition with these statuses (e.g. 'SCHEDULED,TIMED')."""
        return self._get(f'competitions/{competition_id}/matches', {'status': status},
                         cache_seconds=self.COMPETITION_MATCHES_TTL).get('matches') or []

    def scorers(self, competition_id: int, limit: int = 10) -> Dict[str, Any]:
        return self._get(f'competitions/{competition_id}/scorers', {'limit': limit},
                         cache_seconds=self.SCORERS_TTL, max_stale=86400)


class ScoreBatProvider:
    """ScoreBat's video feed; videos are highlights, never live broadcasts.

    With SCOREBAT_TOKEN set, the developer-plan feed is requested with the token as the
    `token` query parameter; without it, the public free feed. The token is never logged
    and never placed in an error: request errors are re-raised without their cause,
    because a requests exception carries the full URL.
    """

    def feed(self) -> List[Dict[str, Any]]:
        token = api_config.SCOREBAT_TOKEN.strip()
        cache_key = 'token_feed' if token else 'free_feed'
        cached = cache_manager.get('scorebat', cache_key, 21600)
        if cached is not None:
            return cached
        url, params = (SCOREBAT_TOKEN_FEED_URL, {'token': token}) if token else (SCOREBAT_FREE_FEED_URL, None)
        feed_name = 'token feed' if token else 'free feed'
        try:
            response = requests.get(url, params=params, timeout=api_config.REQUEST_TIMEOUT)
            response.raise_for_status()
            payload = response.json()
        except requests.RequestException as exc:
            status_code = exc.response.status_code if exc.response is not None else None
            logger.warning('ScoreBat %s request failed (upstream HTTP %s)', feed_name, status_code or 'network error')
            detail = f' (upstream HTTP {status_code})' if status_code else ''
            raise FootballProviderError(f'ScoreBat video feed is unavailable{detail}') from None
        except ValueError:
            raise FootballProviderError('ScoreBat returned invalid JSON') from None

        items = payload.get('response', []) if isinstance(payload, dict) else []
        if not isinstance(items, list):
            raise FootballProviderError('ScoreBat returned an unexpected feed')

        videos = []
        for item in items:
            if not isinstance(item, dict):
                continue
            title = item.get('title') or ''
            event_date = item.get('date')
            event_url = _safe_provider_url(item.get('url'), ('scorebat.com', 'www.scorebat.com'))
            embed_parser = _EmbedParser()
            embed_html = item.get('embed') or ''
            if isinstance(embed_html, str):
                embed_parser.feed(embed_html)
            videos.append({
                'id': hashlib.sha256(
                    f'{title}|{event_date}|{event_url or ""}'.encode('utf-8')
                ).hexdigest()[:20],
                'title': title,
                'competition': _name(item.get('competition')),
                'homeTeam': _name(item.get('side1')),
                'awayTeam': _name(item.get('side2')),
                'date': event_date,
                'thumbnail': _https_url(item.get('thumbnail')),
                'url': event_url,
                'embedUrl': embed_parser.urls[0] if embed_parser.urls else None,
                'provider': 'scorebat',
                'contentType': 'historical_highlight',
                'isLive': False,
            })
        cache_manager.set('scorebat', cache_key, videos)
        return videos


def _name(value: Any) -> Optional[str]:
    if isinstance(value, str):
        return value
    if isinstance(value, dict):
        name = value.get('name')
        return name if isinstance(name, str) else None
    return None


def _https_url(value: Any) -> Optional[str]:
    if not isinstance(value, str):
        return None
    try:
        parsed = urlparse(value.strip())
    except ValueError:
        return None
    return value.strip() if parsed.scheme == 'https' and parsed.hostname else None


class APIFootballProvider:
    """Optional live-data adapter with a shared, conservative daily request cap."""

    DAILY_REQUEST_CAP = 80
    CACHE_SECONDS = 1800

    @property
    def enabled(self) -> bool:
        return bool(api_config.API_FOOTBALL_ENABLED and api_config.API_FOOTBALL_KEY)

    def live_fixtures(self) -> List[Dict[str, Any]]:
        if not self.enabled:
            return []
        return self._get('fixtures', {'live': 'all'}, 'live_fixtures', self.CACHE_SECONDS)

    def competitions(self) -> List[Dict[str, Any]]:
        return self._get('leagues', {'current': 'true'}, 'competitions', 21600)

    def standings(self, league_id: int, season: int) -> List[Dict[str, Any]]:
        return self._get(
            'standings',
            {'league': league_id, 'season': season},
            f'standings_{league_id}_{season}',
            21600,
        )

    def match_details(self, fixture_id: int) -> Dict[str, Any]:
        fixtures = self._get(
            'fixtures', {'id': fixture_id}, f'fixture_{fixture_id}', 3600,
        )
        if not fixtures:
            raise FootballProviderError('Match not found', 404)
        return {
            'fixture': fixtures[0],
            'events': self._get('fixtures/events', {'fixture': fixture_id}, f'events_{fixture_id}', self.CACHE_SECONDS),
            'lineups': self._get('fixtures/lineups', {'fixture': fixture_id}, f'lineups_{fixture_id}', self.CACHE_SECONDS),
            'statistics': self._get('fixtures/statistics', {'fixture': fixture_id}, f'statistics_{fixture_id}', self.CACHE_SECONDS),
        }

    def _get(self, path: str, params: Dict[str, Any], cache_key: str,
             cache_seconds: int, max_stale: float = 6 * 3600) -> List[Dict[str, Any]]:
        if not self.enabled:
            raise FootballProviderError('API-Football is not enabled', 503)

        def load() -> List[Dict[str, Any]]:
            # Two attempts at most: every attempt spends one call of the daily budget
            payload = _fetch_json(
                'api-football', f'{API_FOOTBALL_BASE_URL}/{path}',
                {'x-apisports-key': api_config.API_FOOTBALL_KEY}, params,
                attempts=2, before_attempt=self._reserve_daily_request, label='API-Football',
            )
            errors = payload.get('errors') if isinstance(payload, dict) else None
            if errors:
                quota = isinstance(errors, dict) and ('requests' in errors or 'rateLimit' in errors)
                provider_health.failure('api-football', 'quota reached' if quota else 'request rejected')
                raise FootballProviderError(
                    'API-Football request limit reached' if quota else 'API-Football rejected the request',
                    429 if quota else 502)
            items = payload.get('response', []) if isinstance(payload, dict) else []
            if not isinstance(items, list):
                raise FootballProviderError('API-Football returned an unexpected response')
            return items

        return _cached_dataset('api-football', 'api_football', cache_key, cache_seconds, max_stale,
                               _dataset_name(path), load)

    def teams(self, league_id: int, season: int) -> List[Dict[str, Any]]:
        return self._get('teams', {'league': league_id, 'season': season},
                         f'teams_{league_id}_{season}', 86400, max_stale=7 * 86400)

    def _reserve_daily_request(self) -> None:
        """Atomically reserve a call so workers share API-Football's daily budget."""
        db = get_db()
        try:
            usage_date = datetime.now(timezone.utc).date().isoformat()
            values = {
                'provider': 'api-football',
                'usage_date': usage_date,
                'request_count': 1,
            }
            dialect = db.get_bind().dialect.name
            if dialect == 'sqlite':
                statement = sqlite_insert(ProviderApiUsage).values(**values)
            elif dialect == 'postgresql':
                statement = postgres_insert(ProviderApiUsage).values(**values)
            else:
                raise FootballProviderError('API-Football quota tracking requires SQLite or PostgreSQL', 503)

            statement = statement.on_conflict_do_update(
                index_elements=['provider', 'usage_date'],
                set_={'request_count': ProviderApiUsage.request_count + 1},
                where=ProviderApiUsage.request_count < self.DAILY_REQUEST_CAP,
            )
            result = db.execute(statement)
            db.commit()
            if result.rowcount != 1:
                raise FootballProviderError('API-Football daily request budget reached', 429)
        except Exception:
            db.rollback()
            raise
        finally:
            close_db(db)


class SportmonksProvider:
    """Cached Sportmonks Football API v3 client (my.sportmonks.com); the token stays server-side.

    The token goes in the Authorization header (a raw token, no "Bearer"), never in the URL, so it
    cannot end up in a log line or an error message. Includes are joined with ";" as v3 requires.
    Which leagues answer depends on the Sportmonks plan: a league outside it is a 403 (or an empty
    answer), and the service then falls back to football-data.org.
    """

    FIXTURE_INCLUDES = 'participants;scores;state;league;periods'
    MAX_PAGES = 6        # 50 items a page: more than any window or competition list we ask for
    PER_PAGE = 50
    LIVE_TTL = 60        # in-play scores, and yesterday-to-tomorrow
    MATCHES_TTL = 900    # the shared 14-day window
    MATCH_TTL = 120
    COMPETITIONS_TTL = 86400
    TEAMS_TTL = 86400
    STANDINGS_TTL = 3600
    COMPETITION_MATCHES_TTL = 1800
    SCORERS_TTL = 3 * 3600

    @property
    def enabled(self) -> bool:
        return bool(api_config.SPORTMONKS_API_TOKEN.strip())

    def live_fixtures(self) -> List[Dict[str, Any]]:
        """Matches being played right now."""
        return self._get('livescores/inplay', {'include': self.FIXTURE_INCLUDES}, self.LIVE_TTL, 'matches', max_stale=300)

    def fixtures_between(self, date_from: str, date_to: str, league_id: Optional[int] = None,
                         cache_seconds: Optional[int] = None) -> List[Dict[str, Any]]:
        """Fixtures kicking off from date_from to date_to (YYYY-MM-DD, at most 100 days apart)."""
        try:
            start = datetime.strptime(date_from, '%Y-%m-%d').date()
            end = datetime.strptime(date_to, '%Y-%m-%d').date()
        except ValueError as exc:
            raise FootballProviderError('Invalid match date range', 400) from exc
        if end < start or (end - start).days > 100:
            raise FootballProviderError('Sportmonks date ranges are at most 100 days', 400)
        params: Dict[str, Any] = {'include': self.FIXTURE_INCLUDES}
        if league_id is not None:
            params['filters'] = f'fixtureLeagues:{int(league_id)}'
        return self._get(f'fixtures/between/{date_from}/{date_to}', params,
                         cache_seconds or (self.COMPETITION_MATCHES_TTL if league_id is not None else self.MATCHES_TTL),
                         'matches')

    def fixture(self, fixture_id: int) -> Dict[str, Any]:
        data = self._get(f'fixtures/{int(fixture_id)}', {'include': self.FIXTURE_INCLUDES + ';events'},
                         self.MATCH_TTL, 'match', max_stale=3600)
        if not isinstance(data, dict) or data.get('id') is None:
            raise FootballProviderError('Match not found', 404)
        return data

    def leagues(self) -> List[Dict[str, Any]]:
        """Leagues in the plan, each with its current season and country."""
        return self._get('leagues', {'include': 'currentSeason;country'}, self.COMPETITIONS_TTL,
                         'competitions', max_stale=7 * 86400)

    def standings(self, season_id: int) -> List[Dict[str, Any]]:
        return self._get(f'standings/seasons/{int(season_id)}', {'include': 'participant;details;group'},
                         self.STANDINGS_TTL, 'standings', max_stale=86400)

    def topscorers(self, season_id: int) -> List[Dict[str, Any]]:
        return self._get(f'topscorers/seasons/{int(season_id)}', {'include': 'player;participant'},
                         self.SCORERS_TTL, 'scorers', max_stale=86400)

    def teams(self, season_id: int) -> List[Dict[str, Any]]:
        return self._get(f'teams/seasons/{int(season_id)}', {'include': 'venue'}, self.TEAMS_TTL,
                         'teams', max_stale=7 * 86400)

    def _get(self, path: str, params: Dict[str, Any], cache_seconds: int, dataset: str,
             max_stale: float = 6 * 3600) -> Any:
        token = api_config.SPORTMONKS_API_TOKEN.strip()
        if not token:
            raise FootballProviderError('SPORTMONKS_API_TOKEN is not configured', 503)
        key = f'{path}?{sorted(params.items())}'
        url = f'{SPORTMONKS_BASE_URL}/{path.lstrip("/")}'

        def load() -> Any:
            collected: List[Any] = []
            for page in range(1, self.MAX_PAGES + 1):
                payload = _fetch_json(
                    'sportmonks', url, {'Authorization': token},
                    {**params, 'per_page': self.PER_PAGE, 'page': page},
                    limiter=sportmonks_limiter, label='Sportmonks',
                )
                if not isinstance(payload, dict):
                    raise FootballProviderError('Sportmonks returned an unexpected response')
                limit = payload.get('rate_limit')
                if isinstance(limit, dict) and limit.get('remaining') == 0:
                    sportmonks_limiter.block_for(float(limit.get('resets_in_seconds') or 60))
                data = payload.get('data')
                # A request outside the plan can answer 200 with a message and no data
                if data is None:
                    return collected
                if not isinstance(data, list):
                    return data
                collected.extend(data)
                if not (payload.get('pagination') or {}).get('has_more'):
                    break
            return collected

        return _cached_dataset('sportmonks', 'sportmonks', key, cache_seconds, max_stale, dataset, load)


class FIFAProvider:
    # FIFA+ moved into DAZN in May-June 2026; FIFA's page explains how to watch it there
    id = 'fifa-plus'
    name = 'FIFA+ on DAZN'
    url = 'https://www.fifa.com/en/dazn'


class UEFATVProvider:
    id = 'uefa-tv'
    name = 'UEFA.tv'
    url = 'https://www.uefa.tv/'


class SNRTProvider:
    id = 'snrt-live'
    name = 'SNRT Live / Arryadia'
    url = 'https://snrtlive.ma/'


def provider_registry() -> List[Dict[str, Any]]:
    sportmonks_enabled = SportmonksProvider().enabled
    return [
        {
            'id': 'sportmonks',
            'name': 'Sportmonks',
            'type': 'match_data',
            'supportedContentTypes': ['competitions', 'fixtures', 'live_scores', 'match_events', 'standings',
                                      'top_scorers', 'teams'],
            'apiAvailable': sportmonks_enabled,
            'playbackAvailable': False,
            'geographicRestrictions': 'Competition coverage depends on the Sportmonks plan.',
            'embeddingPermission': 'not_applicable',
            'attributionRequirements': 'Follow Sportmonks terms.',
            'termsUrl': 'https://www.sportmonks.com/',
            'enabled': sportmonks_enabled,
            'health': provider_health.snapshot('sportmonks'),
            'rateLimit': {'perHour': sportmonks_limiter.limit, 'usedLastHour': sportmonks_limiter.used()},
            'reason': None if sportmonks_enabled else 'Optional; configure SPORTMONKS_API_TOKEN to make it the main football source.',
        },
        {
            'id': 'football-data',
            'name': 'football-data.org',
            'type': 'match_data',
            'supportedContentTypes': ['competitions', 'fixtures', 'scores', 'standings', 'match_information'],
            'apiAvailable': bool(api_config.FOOTBALL_DATA_API_KEY),
            'playbackAvailable': False,
            'geographicRestrictions': 'Competition coverage depends on the API plan.',
            'embeddingPermission': 'not_applicable',
            'attributionRequirements': 'Credit football-data.org.',
            'termsUrl': 'https://www.football-data.org/',
            'enabled': True,
            'health': provider_health.snapshot('football-data'),
            'rateLimit': {'perMinute': football_data_limiter.limit, 'usedLastMinute': football_data_limiter.used()},
            'reason': None if api_config.FOOTBALL_DATA_API_KEY else 'Configure FOOTBALL_DATA_API_KEY to load match data.',
        },
        {
            'id': 'api-football',
            'name': 'API-Football',
            'type': 'match_data',
            'supportedContentTypes': ['competitions', 'live_scores', 'match_events', 'lineups', 'statistics', 'standings'],
            'apiAvailable': APIFootballProvider().enabled,
            'playbackAvailable': False,
            'geographicRestrictions': 'Competition coverage depends on the API plan and territory.',
            'embeddingPermission': 'not_applicable',
            'attributionRequirements': 'Follow API-Football terms.',
            'termsUrl': 'https://www.api-football.com/',
            'enabled': APIFootballProvider().enabled,
            'health': provider_health.snapshot('api-football'),
            'rateLimit': {'perDay': APIFootballProvider.DAILY_REQUEST_CAP},
            'reason': None if APIFootballProvider().enabled else 'Optional; requires API_FOOTBALL_KEY and API_FOOTBALL_ENABLED=true.',
        },
        {
            'id': 'scorebat',
            'name': 'ScoreBat',
            'type': 'video_highlights',
            'supportedContentTypes': ['historical_highlights'],
            'apiAvailable': True,
            'playbackAvailable': True,
            'playbackMode': 'official_embed_only',
            'geographicRestrictions': 'Provider and rights-holder restrictions may apply.',
            'embeddingPermission': 'official_embed_only',
            'attributionRequirements': 'Link to ScoreBat and retain provider attribution.',
            'termsUrl': 'https://www.scorebat.com/video-api/docs/',
            'enabled': api_config.SCOREBAT_ENABLED,
            'reason': ('Free-feed content is historical and is not live streaming.' if api_config.SCOREBAT_ENABLED
                       else 'Off: the free feed now requires a ScoreBat developer-plan token (SCOREBAT_ENABLED=false).'),
        },
        {
            'id': FIFAProvider.id,
            'name': FIFAProvider.name,
            'type': 'official_viewing_link',
            'supportedContentTypes': ['official_destination'],
            'apiAvailable': False,
            'playbackAvailable': False,
            'playbackMode': 'official_link_only',
            'geographicRestrictions': 'Match availability varies by territory and rights.',
            'embeddingPermission': 'not_verified_external_link_only',
            'attributionRequirements': 'Link to FIFA+ on DAZN; no HomeFlix embedding.',
            'termsUrl': 'https://www.fifa.com/en/dazn',
            'enabled': True,
            'reason': ('FIFA+ moved into DAZN in 2026; FIFA says its free content stays free there. '
                       'Official destination only; DAZN offers no public streaming API.'),
        },
        {
            'id': UEFATVProvider.id,
            'name': UEFATVProvider.name,
            'type': 'official_viewing_link',
            'supportedContentTypes': ['selected_free_live_competitions', 'highlights'],
            'apiAvailable': False,
            'playbackAvailable': False,
            'playbackMode': 'official_link_only',
            'geographicRestrictions': 'UEFA.tv states that selected live content is available; availability varies by territory.',
            'embeddingPermission': 'not_verified_external_link_only',
            'attributionRequirements': 'Link to UEFA.tv; no HomeFlix embedding.',
            'termsUrl': 'https://www.uefa.tv/',
            'enabled': True,
            'reason': 'Selected live content is advertised officially; match and Morocco availability must be checked on UEFA.tv.',
        },
        {
            'id': SNRTProvider.id,
            'name': SNRTProvider.name,
            'type': 'official_viewing_link',
            'supportedContentTypes': ['official_destination'],
            'apiAvailable': False,
            'playbackAvailable': False,
            'playbackMode': 'official_link_only',
            'geographicRestrictions': 'Broadcast and platform availability may vary.',
            'embeddingPermission': 'not_verified_external_link_only',
            'attributionRequirements': 'Link to SNRT Live; no HomeFlix embedding.',
            'termsUrl': 'https://snrtlive.ma/',
            'enabled': True,
            'reason': 'Official destination only; public embed permission and specific match feeds were not verified.',
        },
    ]
