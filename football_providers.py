"""Adapters for football data and officially published video destinations."""
import hashlib
import logging
from datetime import datetime, timedelta, timezone
from html.parser import HTMLParser
from typing import Any, Dict, List, Optional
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
SCOREBAT_FREE_FEED_URL = 'https://www.scorebat.com/video-api/v3/free-feed/'


class FootballProviderError(Exception):
    def __init__(self, message: str, status_code: int = 502):
        super().__init__(message)
        self.status_code = status_code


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

    def _get(self, path: str, params: Optional[Dict[str, Any]] = None,
             cache_seconds: int = 300) -> Dict[str, Any]:
        if not api_config.FOOTBALL_DATA_API_KEY:
            raise FootballProviderError('FOOTBALL_DATA_API_KEY is not configured', 503)

        params = params or {}
        key = f'{path}?{sorted(params.items())}'
        cached = cache_manager.get('football_data', key, cache_seconds)
        if cached is not None:
            return cached

        url = f'{FOOTBALL_DATA_BASE_URL}/{path.lstrip("/")}'
        response = None
        for attempt in range(2):
            try:
                response = requests.get(
                    url,
                    headers={'X-Auth-Token': api_config.FOOTBALL_DATA_API_KEY},
                    params=params,
                    timeout=api_config.REQUEST_TIMEOUT,
                )
                if response.status_code >= 500 and attempt == 0:
                    continue
                response.raise_for_status()
                payload = response.json()
                if not isinstance(payload, dict):
                    raise FootballProviderError('football-data.org returned an unexpected response')
                cache_manager.set('football_data', key, payload)
                return payload
            except requests.RequestException as exc:
                if attempt == 0 and (response is None or response.status_code >= 500):
                    continue
                status_code = response.status_code if response is not None else 502
                logger.warning('football-data.org request failed (%s)', status_code)
                raise FootballProviderError('football-data.org is unavailable', status_code) from exc
            except ValueError as exc:
                raise FootballProviderError('football-data.org returned invalid JSON') from exc
        raise FootballProviderError('football-data.org is unavailable')

    def competitions(self) -> List[Dict[str, Any]]:
        return self._get('competitions', cache_seconds=21600).get('competitions') or []

    def matches(self, date_from: str, date_to: str, status: Optional[str] = None) -> List[Dict[str, Any]]:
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
            matches.extend(self._get('matches', params, cache_seconds=120).get('matches') or [])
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
        return self._get(f'matches/{match_id}', cache_seconds=300).get('match') or {}

    def standings(self, competition_id: int) -> Dict[str, Any]:
        return self._get(f'competitions/{competition_id}/standings', cache_seconds=21600)


class ScoreBatProvider:
    """ScoreBat's public free feed; videos are highlights, never live broadcasts."""

    def feed(self) -> List[Dict[str, Any]]:
        cached = cache_manager.get('scorebat', 'free_feed', 21600)
        if cached is not None:
            return cached
        try:
            response = requests.get(SCOREBAT_FREE_FEED_URL, timeout=api_config.REQUEST_TIMEOUT)
            response.raise_for_status()
            payload = response.json()
        except requests.RequestException as exc:
            status_code = exc.response.status_code if exc.response is not None else None
            logger.warning('ScoreBat free feed request failed (upstream HTTP %s)', status_code or 'network error')
            detail = f' (upstream HTTP {status_code})' if status_code else ''
            raise FootballProviderError(f'ScoreBat video feed is unavailable{detail}') from exc
        except ValueError as exc:
            raise FootballProviderError('ScoreBat returned invalid JSON') from exc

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
        cache_manager.set('scorebat', 'free_feed', videos)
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
             cache_seconds: int) -> List[Dict[str, Any]]:
        if not self.enabled:
            raise FootballProviderError('API-Football is not enabled', 503)
        cached = cache_manager.get('api_football', cache_key, cache_seconds)
        if cached is not None:
            return cached
        self._reserve_daily_request()
        try:
            response = requests.get(
                f'{API_FOOTBALL_BASE_URL}/{path}',
                headers={'x-apisports-key': api_config.API_FOOTBALL_KEY},
                params=params,
                timeout=api_config.REQUEST_TIMEOUT,
            )
            response.raise_for_status()
            payload = response.json()
        except requests.RequestException as exc:
            logger.warning('API-Football request failed (%s)', exc.__class__.__name__)
            raise FootballProviderError('API-Football is unavailable') from exc
        except ValueError as exc:
            raise FootballProviderError('API-Football returned invalid JSON') from exc

        errors = payload.get('errors') if isinstance(payload, dict) else None
        if errors:
            raise FootballProviderError('API-Football rejected the request')
        fixtures = payload.get('response', []) if isinstance(payload, dict) else []
        if not isinstance(fixtures, list):
            raise FootballProviderError('API-Football returned an unexpected response')
        cache_manager.set('api_football', cache_key, fixtures)
        return fixtures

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


class FIFAProvider:
    id = 'fifa-plus'
    name = 'FIFA+'
    url = 'https://www.plus.fifa.com/'


class UEFATVProvider:
    id = 'uefa-tv'
    name = 'UEFA.tv'
    url = 'https://www.uefa.tv/'


class SNRTProvider:
    id = 'snrt-live'
    name = 'SNRT Live / Arryadia'
    url = 'https://snrtlive.ma/'


def provider_registry() -> List[Dict[str, Any]]:
    return [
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
            'attributionRequirements': 'Link to FIFA+; no HomeFlix embedding.',
            'termsUrl': 'https://www.plus.fifa.com/',
            'enabled': True,
            'reason': 'Official destination only; no authorized embed/API was verified.',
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
