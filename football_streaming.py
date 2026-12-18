"""Football streaming providers and the check every playback option must pass.

None of the official providers (FIFA+ on DAZN, UEFA.tv, SNRT, official YouTube channels)
offers HomeFlix a public streaming API. So no provider here fetches or builds stream
URLs: an admin records each way to watch a match (a football_streams row), and a stream
reaches viewers only when `authorize()` accepts it:

- its provider is enabled and allows that playback type;
- an admin marked it `verified` and wrote down who authorized it;
- it has not expired (HLS and DASH feeds must carry an expiry);
- its URL is https on one of the provider's hosts (HLS ends in .m3u8, DASH in .mpd);
- the viewer's country is on its list, or the list is empty (worldwide).

HLS and DASH options exist only for providers an admin added with the hosts their
rights-holder supplied ("authorized feeds"). Nothing is cached: expiry and country are
checked on every request.
"""
import logging
import re
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Callable, Dict, List, Optional, Tuple
from urllib.parse import parse_qs, urlparse

import requests

from config import api_config
from database import FootballStream, FootballStreamProvider, SessionLocal

logger = logging.getLogger(__name__)

NO_STREAM_MESSAGE = 'No free authorized stream is currently available for this match.'

PLAYBACK_TYPES = ('official_external', 'official_embed', 'authorized_hls', 'authorized_dash')
AUTHORIZATION_STATUSES = ('pending', 'verified', 'rejected', 'expired')
_COUNTRY = re.compile(r'^[A-Z]{2}$')
_YOUTUBE_ID = re.compile(r'^[A-Za-z0-9_-]{11}$')
_PROVIDER_ID = re.compile(r'^[a-z0-9][a-z0-9-]{1,38}$')


class StreamValidationError(ValueError):
    """A stream or provider an admin submitted is not acceptable; the message says why."""


@dataclass
class PlaybackOption:
    provider_id: str
    provider_name: str
    event_id: str
    playback_type: str
    playback_url: str
    availability_countries: List[str] = field(default_factory=list)
    language: Optional[str] = None
    authorization_status: str = 'verified'
    expires_at: Optional[datetime] = None
    stream_id: Optional[int] = None

    def to_dict(self) -> Dict[str, Any]:
        return {
            'streamId': self.stream_id,
            'providerId': self.provider_id,
            'providerName': self.provider_name,
            'eventId': self.event_id,
            'playbackType': self.playback_type,
            'playbackUrl': self.playback_url,
            'availabilityCountries': self.availability_countries,
            'language': self.language,
            'authorizationStatus': self.authorization_status,
            'expiresAt': _iso(self.expires_at),
        }


def _iso(value: Optional[datetime]) -> Optional[str]:
    return value.replace(microsecond=0).isoformat() + 'Z' if value else None


def normalize_countries(value: Any) -> List[str]:
    """'ma, fr' or ['MA','FR'] -> ['FR', 'MA']; raises on anything that isn't a 2-letter code."""
    if value in (None, '', []):
        return []
    items = value.split(',') if isinstance(value, str) else value
    if not isinstance(items, list):
        raise StreamValidationError('availabilityCountries must be a list of 2-letter country codes')
    codes = set()
    for item in items:
        code = str(item).strip().upper()
        if not _COUNTRY.match(code):
            raise StreamValidationError(f'"{item}" is not a 2-letter country code')
        codes.add(code)
    return sorted(codes)


def viewer_country(headers) -> Optional[str]:
    """The visitor's country from Cloudflare's header, only on requests that came through Cloudflare."""
    if not headers.get('Cf-Connecting-IP'):
        return None
    code = (headers.get('CF-IPCountry') or '').strip().upper()
    return code if _COUNTRY.match(code) and code not in ('XX', 'T1') else None


def _https_on(url: Any, hosts: List[str]) -> Optional[Any]:
    if not isinstance(url, str) or len(url) > 2000:
        return None
    try:
        parsed = urlparse(url.strip())
        port = parsed.port
    except ValueError:
        return None
    host = (parsed.hostname or '').lower()
    if (parsed.scheme != 'https' or not host or host not in hosts or parsed.username or parsed.password
            or port not in (None, 443)):
        return None
    return parsed


# ---------------------------------------------------------------------------
# Providers
# ---------------------------------------------------------------------------

class StreamingProvider:
    """The contract every streaming provider follows (the brief's names in brackets):

    get_available_events   [getAvailableEvents]     matches this provider has a usable stream for
    get_event_details      [getEventDetails]        one match's streams, with why each is or isn't shown
    check_availability     [checkAvailability]      whether a viewer in a country can watch a match
    get_playback_options   [getPlaybackOptions]     the options that passed authorize()
    get_provider_information [getProviderInformation] what the provider is and what it allows
    """

    id = ''
    name = ''
    kind = 'official_link'           # official_link, official_embed or authorized_feed
    website_url = ''
    terms_url = ''
    hosts: List[str] = []
    playback_types: Tuple[str, ...] = ('official_external',)
    public_api = False
    notes = ''

    def __init__(self, row: Optional[FootballStreamProvider] = None,
                 streams: Optional['StreamRepository'] = None):
        self.row = row
        self.streams = streams

    @property
    def enabled(self) -> bool:
        return bool(self.row.enabled) if self.row is not None else False

    def allowed_hosts(self) -> List[str]:
        return list(self.hosts)

    def normalize_url(self, url: Any, playback_type: str) -> str:
        """The URL to store and serve; raises StreamValidationError when it isn't acceptable."""
        if playback_type not in self.playback_types:
            raise StreamValidationError(f'{self.name} does not allow {playback_type} playback')
        parsed = _https_on(url, self.allowed_hosts())
        if parsed is None:
            raise StreamValidationError(
                f'The URL must be https on {", ".join(self.allowed_hosts()) or "a host the provider lists"}')
        return url.strip()

    def verify(self, url: str, playback_type: str) -> Optional[str]:
        """Checks the provider itself can make before a stream is marked verified; returns a problem or None."""
        return None

    # -- the contract ---------------------------------------------------------

    def get_provider_information(self) -> Dict[str, Any]:
        return {
            'id': self.id,
            'name': self.name,
            'kind': self.kind,
            'enabled': self.enabled,
            'websiteUrl': self.website_url,
            'termsUrl': self.terms_url,
            'allowedHosts': self.allowed_hosts(),
            'playbackTypes': list(self.playback_types),
            'publicStreamingApi': self.public_api,
            'notes': self.notes,
        }

    def get_available_events(self, country: Optional[str] = None,
                             now: Optional[datetime] = None) -> List[str]:
        if self.streams is None:
            return []
        events = []
        for stream in self.streams.for_provider(self.id):
            if authorize(stream, self, country, now)[0] and stream.match_id not in events:
                events.append(stream.match_id)
        return events

    def get_event_details(self, event_id: str, country: Optional[str] = None,
                          now: Optional[datetime] = None) -> Dict[str, Any]:
        rows = self.streams.for_match(event_id, self.id) if self.streams else []
        details = []
        for stream in rows:
            allowed, reason = authorize(stream, self, country, now)
            details.append({**self._option(stream).to_dict(), 'shown': allowed, 'reason': reason})
        return {'eventId': event_id, 'providerId': self.id, 'streams': details}

    def check_availability(self, event_id: str, country: Optional[str] = None,
                           now: Optional[datetime] = None) -> Dict[str, Any]:
        options = self.get_playback_options(event_id, country, now)
        return {'eventId': event_id, 'providerId': self.id, 'available': bool(options),
                'message': None if options else NO_STREAM_MESSAGE}

    def get_playback_options(self, event_id: str, country: Optional[str] = None,
                             now: Optional[datetime] = None) -> List[PlaybackOption]:
        rows = self.streams.for_match(event_id, self.id) if self.streams else []
        return [self._option(stream) for stream in rows if authorize(stream, self, country, now)[0]]

    def _option(self, stream: FootballStream) -> PlaybackOption:
        return PlaybackOption(
            stream_id=stream.id,
            provider_id=self.id,
            provider_name=self.name,
            event_id=stream.match_id,
            playback_type=stream.playback_type,
            playback_url=stream.playback_url,
            availability_countries=list(stream.availability_countries or []),
            language=stream.language,
            authorization_status=stream.authorization_status,
            expires_at=stream.expires_at,
        )


class FIFAPlusProvider(StreamingProvider):
    id = 'fifa-plus'
    name = 'FIFA+ on DAZN'
    website_url = 'https://www.fifa.com/en/dazn'
    terms_url = 'https://www.fifa.com/en/dazn'
    hosts = ['www.fifa.com', 'www.dazn.com']
    notes = ('FIFA+ moved into DAZN in 2026; FIFA says its free content stays free there. '
             'DAZN offers no public streaming API: links to its own pages only.')


class UEFATVProvider(StreamingProvider):
    id = 'uefa-tv'
    name = 'UEFA.tv'
    website_url = 'https://www.uefa.tv/'
    terms_url = 'https://www.uefa.tv/'
    hosts = ['www.uefa.tv', 'uefa.tv']
    notes = ('Selected free live and replay content, by territory, after sign-in on UEFA.tv. '
             'No public streaming API: links to its own pages only.')


class SNRTProvider(StreamingProvider):
    id = 'snrt-live'
    name = 'SNRT Live / Arryadia'
    website_url = 'https://snrtlive.ma/'
    terms_url = 'https://snrtlive.ma/'
    hosts = ['snrtlive.ma', 'www.snrtlive.ma']
    notes = 'Moroccan public broadcaster. No public streaming API: links to its own pages only.'


class OfficialYouTubeProvider(StreamingProvider):
    """Videos and live streams on a league's or federation's own YouTube channel."""

    id = 'youtube-official'
    name = 'Official YouTube channels'
    kind = 'official_embed'
    website_url = 'https://www.youtube.com/'
    terms_url = 'https://developers.google.com/youtube/terms/api-services-terms-of-service'
    hosts = ['www.youtube.com', 'youtube.com', 'm.youtube.com', 'youtu.be', 'www.youtube-nocookie.com']
    playback_types = ('official_embed', 'official_external')
    notes = ('Only videos on official league or federation channels. With YOUTUBE_API_KEY set, a video '
             'is verified only if it is embeddable and its channel is in FOOTBALL_YOUTUBE_CHANNEL_IDS.')
    API_URL = 'https://www.googleapis.com/youtube/v3/videos'

    @staticmethod
    def video_id(url: Any) -> Optional[str]:
        parsed = _https_on(url, OfficialYouTubeProvider.hosts)
        if parsed is None:
            return None
        host, path = (parsed.hostname or '').lower(), parsed.path.strip('/').split('/')
        if host == 'youtu.be':
            candidate = path[0] if path else ''
        elif path and path[0] in ('embed', 'live', 'shorts') and len(path) > 1:
            candidate = path[1]
        elif path == ['watch']:
            candidate = (parse_qs(parsed.query).get('v') or [''])[0]
        else:
            return None
        return candidate if _YOUTUBE_ID.match(candidate) else None

    def normalize_url(self, url: Any, playback_type: str) -> str:
        if playback_type not in self.playback_types:
            raise StreamValidationError(f'{self.name} does not allow {playback_type} playback')
        video = self.video_id(url)
        if video is None:
            raise StreamValidationError('Give the link of one YouTube video or live stream')
        if playback_type == 'official_embed':
            return f'https://www.youtube-nocookie.com/embed/{video}'
        return f'https://www.youtube.com/watch?v={video}'

    def verify(self, url: str, playback_type: str) -> Optional[str]:
        if not api_config.YOUTUBE_API_KEY:
            return None  # the admin's written authorization is the check
        channels = {item.strip() for item in api_config.FOOTBALL_YOUTUBE_CHANNEL_IDS.split(',') if item.strip()}
        if not channels:
            return 'FOOTBALL_YOUTUBE_CHANNEL_IDS lists no approved official channel'
        try:
            response = requests.get(self.API_URL, params={
                'id': self.video_id(url), 'part': 'snippet,status', 'key': api_config.YOUTUBE_API_KEY,
            }, timeout=api_config.REQUEST_TIMEOUT)
            response.raise_for_status()
            items = response.json().get('items') or []
        except (requests.RequestException, ValueError):
            logger.warning('YouTube video check failed')
            return 'YouTube could not be reached to check the video; try again'
        if not items:
            return 'YouTube has no public video with that id'
        video = items[0]
        if (video.get('snippet') or {}).get('channelId') not in channels:
            return 'The video is not on an approved official channel'
        status = video.get('status') or {}
        if playback_type == 'official_embed' and not status.get('embeddable'):
            return 'The channel does not allow this video to be embedded'
        if status.get('privacyStatus') not in ('public', 'unlisted'):
            return 'The video is not public'
        return None


class AuthorizedFeedProvider(StreamingProvider):
    """A rights-holder that gave HomeFlix its own playback access; an admin adds it with its hosts."""

    kind = 'authorized_feed'
    playback_types = PLAYBACK_TYPES
    public_api = False

    def __init__(self, row: FootballStreamProvider, streams: Optional['StreamRepository'] = None):
        super().__init__(row, streams)
        self.id = row.id
        self.name = row.name
        self.website_url = row.website_url or ''
        self.terms_url = row.terms_url or ''
        self.notes = row.notes or ''

    def allowed_hosts(self) -> List[str]:
        return [str(host).lower() for host in (self.row.allowed_hosts or [])]

    def normalize_url(self, url: Any, playback_type: str) -> str:
        url = super().normalize_url(url, playback_type)
        path = urlparse(url).path.lower()
        if playback_type == 'authorized_hls' and not path.endswith('.m3u8'):
            raise StreamValidationError('An HLS stream URL must point to an .m3u8 playlist')
        if playback_type == 'authorized_dash' and not path.endswith('.mpd'):
            raise StreamValidationError('A DASH stream URL must point to an .mpd manifest')
        return url


BUILT_IN_PROVIDERS = (FIFAPlusProvider, UEFATVProvider, SNRTProvider, OfficialYouTubeProvider)
_BUILT_IN = {provider.id: provider for provider in BUILT_IN_PROVIDERS}


# ---------------------------------------------------------------------------
# The check
# ---------------------------------------------------------------------------

def effective_status(stream: FootballStream, now: Optional[datetime] = None) -> str:
    now = now or datetime.utcnow()
    if stream.authorization_status == 'verified' and stream.expires_at and stream.expires_at <= now:
        return 'expired'
    return stream.authorization_status


def authorize(stream: FootballStream, provider: StreamingProvider, country: Optional[str],
              now: Optional[datetime] = None) -> Tuple[bool, Optional[str]]:
    """(True, None) when viewers in `country` may be shown this stream; otherwise (False, why)."""
    now = now or datetime.utcnow()
    if not provider.enabled:
        return False, f'{provider.name} is turned off'
    status = effective_status(stream, now)
    if status != 'verified':
        return False, f'authorization is {status}'
    if not (stream.authorization_note or '').strip():
        return False, 'no record of who authorized it'
    if stream.playback_type in ('authorized_hls', 'authorized_dash') and stream.expires_at is None:
        return False, 'an HLS or DASH stream needs an expiry time'
    try:
        if provider.normalize_url(stream.playback_url, stream.playback_type) != stream.playback_url:
            return False, 'its URL is not in the form the provider allows'
    except StreamValidationError as exc:
        return False, str(exc)
    countries = list(stream.availability_countries or [])
    if countries:
        if country is None:
            return False, 'the viewer\'s country is unknown and the stream is limited to some countries'
        if country not in countries:
            return False, f'not available in {country}'
    return True, None


# ---------------------------------------------------------------------------
# Storage and registry
# ---------------------------------------------------------------------------

class StreamRepository:
    """Reads football_streams; each call uses and closes its own session (rows are detached copies)."""

    def __init__(self, session_factory: Callable = SessionLocal):
        self.session_factory = session_factory

    def _all(self, query) -> List[Any]:
        session = self.session_factory()
        try:
            rows = query(session).all()
            session.expunge_all()
            return rows
        finally:
            session.close()

    def for_match(self, match_id: str, provider_id: Optional[str] = None) -> List[FootballStream]:
        def query(session):
            q = session.query(FootballStream).filter(FootballStream.match_id == match_id)
            if provider_id:
                q = q.filter(FootballStream.provider_id == provider_id)
            return q.order_by(FootballStream.id)
        return self._all(query)

    def for_provider(self, provider_id: str) -> List[FootballStream]:
        return self._all(lambda session: session.query(FootballStream)
                         .filter(FootballStream.provider_id == provider_id).order_by(FootballStream.id))

    def providers(self) -> List[FootballStreamProvider]:
        return self._all(lambda session: session.query(FootballStreamProvider).order_by(FootballStreamProvider.id))


class StreamingRegistry:
    def __init__(self, session_factory: Callable = SessionLocal):
        self.session_factory = session_factory
        self.streams = StreamRepository(session_factory)
        self._seeded = False

    def ensure_built_in(self) -> None:
        """Adds a row for each built-in provider the first time (on); an admin can turn it off later."""
        if self._seeded:
            return
        session = self.session_factory()
        try:
            for provider in BUILT_IN_PROVIDERS:
                if session.get(FootballStreamProvider, provider.id) is None:
                    session.add(FootballStreamProvider(
                        id=provider.id, name=provider.name, provider_type=provider.kind,
                        website_url=provider.website_url, terms_url=provider.terms_url,
                        allowed_hosts=list(provider.hosts), enabled=True, notes=provider.notes))
            session.commit()
            self._seeded = True
        except Exception as exc:
            session.rollback()
            logger.warning('Could not add the built-in football stream providers: %s', exc.__class__.__name__)
        finally:
            session.close()

    def providers(self) -> List[StreamingProvider]:
        self.ensure_built_in()
        return [self._adapter(row) for row in self.streams.providers()]

    def provider(self, provider_id: str) -> Optional[StreamingProvider]:
        return next((provider for provider in self.providers() if provider.id == provider_id), None)

    def _adapter(self, row: FootballStreamProvider) -> StreamingProvider:
        built_in = _BUILT_IN.get(row.id)
        return built_in(row, self.streams) if built_in else AuthorizedFeedProvider(row, self.streams)

    def playback_options(self, match_id: str, country: Optional[str],
                         now: Optional[datetime] = None) -> List[PlaybackOption]:
        options = []
        for provider in self.providers():
            options.extend(provider.get_playback_options(match_id, country, now))
        # In-page playback first, then official pages
        order = {'authorized_hls': 0, 'authorized_dash': 1, 'official_embed': 2, 'official_external': 3}
        return sorted(options, key=lambda option: order.get(option.playback_type, 9))

    def official_links(self) -> List[Dict[str, Any]]:
        """Each enabled official provider's own website: where to look when HomeFlix has no stream."""
        return [{'provider': provider.id, 'name': provider.name, 'url': provider.website_url}
                for provider in self.providers()
                if provider.enabled and provider.kind == 'official_link' and provider.website_url]

    def availability(self, match: Dict[str, Any], country: Optional[str],
                     now: Optional[datetime] = None) -> Dict[str, Any]:
        """The `playback` block of a match: verified options for this viewer, or the no-stream message."""
        options = self.playback_options(match.get('id') or '', country, now) if match.get('id') else []
        first = options[0] if options else None
        return {
            'available': bool(options),
            'type': first.playback_type if first else None,
            'provider': first.provider_id if first else None,
            'url': first.playback_url if first else None,
            'embedAllowed': bool(first and first.playback_type != 'official_external'),
            'options': [option.to_dict() for option in options],
            'message': None if options else NO_STREAM_MESSAGE,
            'officialViewingLinks': self.official_links(),
            'viewerCountry': country,
        }


# ---------------------------------------------------------------------------
# Admin changes
# ---------------------------------------------------------------------------

def _parse_time(value: Any, label: str) -> Optional[datetime]:
    if value in (None, ''):
        return None
    if not isinstance(value, str):
        raise StreamValidationError(f'{label} must be a date and time such as 2026-12-13T19:00:00Z')
    try:
        parsed = datetime.fromisoformat(value.strip().replace('Z', '+00:00'))
    except ValueError as exc:
        raise StreamValidationError(f'{label} must be a date and time such as 2026-12-13T19:00:00Z') from exc
    if parsed.tzinfo is not None:
        parsed = parsed.astimezone(timezone.utc).replace(tzinfo=None)
    return parsed


class StreamAdmin:
    """Changes admins make to stream providers and streams. Every write is validated here."""

    def __init__(self, registry: StreamingRegistry):
        self.registry = registry

    def _session(self):
        return self.registry.session_factory()

    # -- providers ------------------------------------------------------------

    def list_providers(self) -> List[Dict[str, Any]]:
        return [provider.get_provider_information() for provider in self.registry.providers()]

    def create_provider(self, data: Dict[str, Any]) -> Dict[str, Any]:
        provider_id = str(data.get('id') or '').strip().lower()
        if not _PROVIDER_ID.match(provider_id):
            raise StreamValidationError('id must be 2-39 lowercase letters, digits or dashes')
        if provider_id in _BUILT_IN:
            raise StreamValidationError(f'{provider_id} is a built-in provider')
        name = str(data.get('name') or '').strip()
        if not name:
            raise StreamValidationError('name is required')
        hosts = self._hosts(data.get('allowedHosts'))
        website = self._optional_https(data.get('websiteUrl'), 'websiteUrl')
        terms = self._optional_https(data.get('termsUrl'), 'termsUrl')
        session = self._session()
        try:
            if session.get(FootballStreamProvider, provider_id) is not None:
                raise StreamValidationError(f'{provider_id} already exists')
            session.add(FootballStreamProvider(
                id=provider_id, name=name[:120], provider_type='authorized_feed', website_url=website,
                terms_url=terms, allowed_hosts=hosts, enabled=bool(data.get('enabled', False)),
                notes=str(data.get('notes') or '')[:2000] or None))
            session.commit()
        finally:
            session.close()
        return self.registry.provider(provider_id).get_provider_information()

    def update_provider(self, provider_id: str, data: Dict[str, Any]) -> Dict[str, Any]:
        session = self._session()
        try:
            row = session.get(FootballStreamProvider, provider_id)
            if row is None:
                raise LookupError(provider_id)
            if 'enabled' in data:
                row.enabled = bool(data['enabled'])
            if 'notes' in data:
                row.notes = str(data.get('notes') or '')[:2000] or None
            if provider_id not in _BUILT_IN:  # built-in names, links and hosts are fixed in code
                if 'name' in data:
                    name = str(data.get('name') or '').strip()
                    if not name:
                        raise StreamValidationError('name is required')
                    row.name = name[:120]
                if 'allowedHosts' in data:
                    row.allowed_hosts = self._hosts(data.get('allowedHosts'))
                if 'websiteUrl' in data:
                    row.website_url = self._optional_https(data.get('websiteUrl'), 'websiteUrl')
                if 'termsUrl' in data:
                    row.terms_url = self._optional_https(data.get('termsUrl'), 'termsUrl')
            elif set(data) - {'enabled', 'notes'}:
                raise StreamValidationError('Only enabled and notes can be changed on a built-in provider')
            session.commit()
        finally:
            session.close()
        return self.registry.provider(provider_id).get_provider_information()

    @staticmethod
    def _hosts(value: Any) -> List[str]:
        items = value.split(',') if isinstance(value, str) else value or []
        if not isinstance(items, list):
            raise StreamValidationError('allowedHosts must be a list of host names')
        hosts = []
        for item in items:
            host = str(item).strip().lower()
            if not re.match(r'^(?=.{4,253}$)([a-z0-9-]{1,63}\.)+[a-z]{2,63}$', host):
                raise StreamValidationError(f'"{item}" is not a host name')
            if host not in hosts:
                hosts.append(host)
        return hosts

    @staticmethod
    def _optional_https(value: Any, label: str) -> Optional[str]:
        if value in (None, ''):
            return None
        parsed = _https_on(value, [urlparse(str(value).strip()).hostname or ''])
        if parsed is None:
            raise StreamValidationError(f'{label} must be an https link')
        return str(value).strip()

    # -- streams --------------------------------------------------------------

    def list_streams(self, match_id: Optional[str] = None, country: Optional[str] = None) -> List[Dict[str, Any]]:
        providers = {provider.id: provider for provider in self.registry.providers()}
        session = self._session()
        try:
            query = session.query(FootballStream)
            if match_id:
                query = query.filter(FootballStream.match_id == match_id)
            rows = query.order_by(FootballStream.id.desc()).limit(500).all()
            session.expunge_all()
        finally:
            session.close()
        return [self._describe(row, providers.get(row.provider_id), country) for row in rows]

    def _describe(self, row: FootballStream, provider: Optional[StreamingProvider],
                  country: Optional[str]) -> Dict[str, Any]:
        shown, reason = authorize(row, provider, country) if provider else (False, 'unknown provider')
        return {
            'id': row.id, 'matchId': row.match_id, 'providerId': row.provider_id,
            'providerName': provider.name if provider else row.provider_id,
            'playbackType': row.playback_type, 'playbackUrl': row.playback_url,
            'availabilityCountries': list(row.availability_countries or []), 'language': row.language,
            'authorizationStatus': row.authorization_status, 'effectiveStatus': effective_status(row),
            'authorizationNote': row.authorization_note,
            'startsAt': _iso(row.starts_at), 'expiresAt': _iso(row.expires_at),
            'createdBy': row.created_by, 'createdAt': _iso(row.created_at), 'updatedAt': _iso(row.updated_at),
            'shownToViewers': shown, 'reason': reason,
        }

    def create_stream(self, data: Dict[str, Any], user_id: Optional[int]) -> Dict[str, Any]:
        row = FootballStream(created_by=user_id)
        self._apply(row, data, creating=True)
        session = self._session()
        try:
            session.add(row)
            session.commit()
            session.refresh(row)
            session.expunge(row)
        finally:
            session.close()
        return self._describe(row, self.registry.provider(row.provider_id), None)

    def update_stream(self, stream_id: int, data: Dict[str, Any]) -> Dict[str, Any]:
        session = self._session()
        try:
            row = session.get(FootballStream, stream_id)
            if row is None:
                raise LookupError(stream_id)
            self._apply(row, data, creating=False)
            session.commit()
            session.refresh(row)
            session.expunge(row)
        finally:
            session.close()
        return self._describe(row, self.registry.provider(row.provider_id), None)

    def delete_stream(self, stream_id: int) -> None:
        session = self._session()
        try:
            row = session.get(FootballStream, stream_id)
            if row is None:
                raise LookupError(stream_id)
            session.delete(row)
            session.commit()
        finally:
            session.close()

    def _apply(self, row: FootballStream, data: Dict[str, Any], creating: bool) -> None:
        def value(key, current):
            return data[key] if key in data else current

        match_id = str(value('matchId', row.match_id) or '').strip()
        if not re.match(r'^(football-data|api-football|sportmonks):\d+$', match_id):
            raise StreamValidationError('matchId must be a HomeFlix match id such as football-data:501')
        provider_id = str(value('providerId', row.provider_id) or '').strip()
        provider = self.registry.provider(provider_id)
        if provider is None:
            raise StreamValidationError(f'Unknown provider {provider_id or "(none)"}')
        playback_type = str(value('playbackType', row.playback_type) or '')
        if playback_type not in PLAYBACK_TYPES:
            raise StreamValidationError(f'playbackType must be one of {", ".join(PLAYBACK_TYPES)}')
        url = provider.normalize_url(value('playbackUrl', row.playback_url), playback_type)
        countries = normalize_countries(value('availabilityCountries', row.availability_countries))
        language = str(value('language', row.language) or '').strip().lower() or None
        if language and not re.match(r'^[a-z]{2,3}(-[a-z0-9]{2,8})?$', language):
            raise StreamValidationError('language must be a code such as en, ar or fr')
        starts_at = _parse_time(data['startsAt'], 'startsAt') if 'startsAt' in data else row.starts_at
        expires_at = _parse_time(data['expiresAt'], 'expiresAt') if 'expiresAt' in data else row.expires_at
        if starts_at and expires_at and expires_at <= starts_at:
            raise StreamValidationError('expiresAt must be after startsAt')
        note = str(value('authorizationNote', row.authorization_note) or '').strip()[:2000] or None
        status = str(value('authorizationStatus', row.authorization_status) or 'pending')
        if status not in AUTHORIZATION_STATUSES:
            raise StreamValidationError(f'authorizationStatus must be one of {", ".join(AUTHORIZATION_STATUSES)}')
        if status == 'verified':
            if not note:
                raise StreamValidationError('Write who authorized this stream (authorizationNote) before verifying it')
            if playback_type in ('authorized_hls', 'authorized_dash') and expires_at is None:
                raise StreamValidationError('An HLS or DASH stream needs expiresAt before it is verified')
            if expires_at is not None and expires_at <= datetime.utcnow():
                raise StreamValidationError('expiresAt is in the past')
            problem = provider.verify(url, playback_type)
            if problem:
                raise StreamValidationError(problem)
        row.match_id, row.provider_id, row.playback_type, row.playback_url = match_id, provider_id, playback_type, url
        row.availability_countries, row.language = countries, language
        row.starts_at, row.expires_at = starts_at, expires_at
        row.authorization_note, row.authorization_status = note, status


streaming_registry = StreamingRegistry()
stream_admin = StreamAdmin(streaming_registry)
