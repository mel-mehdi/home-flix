"""Arabic subtitles for anime whose stream has none.

Tried in this order, first hit wins (each source is skipped when its key is not set):
  1. SubDL         - Arabic files uploaded by people, searched by TMDB id + season/episode
  2. OpenSubtitles - same idea; downloads need a free account (about 20 a day)
  3. DeepL         - translates the stream's English subtitles into Arabic

Whatever is found or made is stored as WebVTT in the subtitle_tracks table, so an episode is
downloaded or translated only once, and served by HomeFlix itself (/subtitles/<id>.vtt).
A source that has nothing for an episode is not asked again for MISS_TTL.

Files from SubDL/OpenSubtitles may be timed for another release of the episode, so the
player has a timing control (Subtitles > Timing).
"""
import hashlib
import io
import logging
import re
import time
import zipfile
from dataclasses import dataclass
from typing import Dict, List, Optional, Tuple
from urllib.parse import urlsplit

import requests
from sqlalchemy.exc import IntegrityError

from config import api_config
from database import SubtitleTrack, close_db, get_db
from utils import cache_manager

logger = logging.getLogger(__name__)

TIMEOUT = 10          # seconds per request
MISS_TTL = 12 * 3600  # don't ask a source again for an episode it didn't have
MISS_CACHE_VERSION = 'v2'
USER_AGENT = 'HomeFlix v1.0'

SUBDL_SEARCH = 'https://api.subdl.com/api/v1/subtitles'
SUBDL_DOWNLOAD = 'https://dl.subdl.com'
OPENSUBTITLES_API = 'https://api.opensubtitles.com/api/v1'
DEEPL_FREE = 'https://api-free.deepl.com/v2/translate'
DEEPL_PRO = 'https://api.deepl.com/v2/translate'


@dataclass
class Episode:
    """What is being watched. TMDB numbering (season/episode) is what subtitle sites use."""
    kind: str                    # 'tv' or 'movie'
    tmdb_id: int
    season: Optional[int] = None
    episode: Optional[int] = None

    @property
    def key(self) -> str:
        if self.kind == 'movie':
            return f'ar:movie:{self.tmdb_id}'
        return f'ar:tv:{self.tmdb_id}:{self.season}:{self.episode}'


# ---- Subtitle formats ------------------------------------------------------------------

_TIME = re.compile(r'(\d{1,2}:)?(\d{1,2}):(\d{2})[.,](\d{1,3})')


def decode_text(raw: bytes) -> str:
    """Arabic .srt files are often Windows-1256 rather than UTF-8"""
    for encoding in ('utf-8-sig', 'utf-16'):
        try:
            text = raw.decode(encoding)
            if encoding == 'utf-16' and '-->' not in text and 'Dialogue:' not in text:
                continue
            return text
        except UnicodeDecodeError:
            continue
    return raw.decode('cp1256', errors='replace')


def _vtt_time(match: re.Match) -> str:
    hours = int((match.group(1) or '0:')[:-1])
    millis = match.group(4).ljust(3, '0')
    return f'{hours:02d}:{int(match.group(2)):02d}:{int(match.group(3)):02d}.{millis}'


_ASS_TAGS = re.compile(r'\{\\[^}]*\}')                      # {\an8}, {\i1}...
_OTHER_TAGS = re.compile(r'</?(?!(?:i|b|u)\b)[a-zA-Z][^>]*>')  # <font ...>, <span>... (WebVTT keeps i/b/u)


def clean_cue_text(text: str) -> str:
    """Formatting players can't show (SRT <font> tags, ASS overrides) removed; text kept"""
    return _OTHER_TAGS.sub('', _ASS_TAGS.sub('', text)).strip()


def parse_cues(text: str) -> List[Tuple[str, str, str]]:
    """(start, end, text) for each cue of an SRT or WebVTT file; times as HH:MM:SS.mmm"""
    cues = []
    blocks = re.split(r'\r?\n\s*\r?\n', text.replace('﻿', '').strip())
    for block in blocks:
        lines = [l for l in block.splitlines()]
        timing_index = next((i for i, l in enumerate(lines) if '-->' in l), None)
        if timing_index is None:
            continue  # WEBVTT header, NOTE or STYLE block
        times = list(_TIME.finditer(lines[timing_index]))
        if len(times) < 2:
            continue
        body = clean_cue_text('\n'.join(lines[timing_index + 1:]))
        if body:
            cues.append((_vtt_time(times[0]), _vtt_time(times[1]), body))
    return cues


_ASS_TIME = re.compile(r'(\d+):(\d{1,2}):(\d{1,2})[.:](\d{1,3})$')
_ASS_BLOCK = re.compile(r'\{[^}]*\}')
_ASS_SIGN = re.compile(r'\\(?:pos|move|k|K|kf|ko|p[1-9])(?![a-z])')  # placed signs, karaoke, drawings
_BIDI_MARKS = re.compile('[\u200e\u200f\u202a-\u202e\u2066-\u2069]')


def parse_ass_cues(text: str) -> List[Tuple[str, str, str]]:
    """The dialogue of an .ass/.ssa file (most Arabic anime files), as parse_cues returns it.

    Signs placed on the picture, karaoke and drawings are left out: as plain lines they would
    cover the dialogue. A file made of nothing else keeps its placed lines.
    """
    dialogue, everything = [], []
    fields: List[str] = []
    in_events = False
    for line in text.splitlines():
        line = line.strip()
        if line.startswith('['):
            in_events = line.lower() == '[events]'
        elif in_events and line.lower().startswith('format:'):
            fields = [name.strip().lower() for name in line.split(':', 1)[1].split(',')]
        elif in_events and line.lower().startswith('dialogue:') and fields:
            # Text is the last field, and the only one that may hold commas
            values = dict(zip(fields, line.split(':', 1)[1].split(',', len(fields) - 1)))
            start = _ASS_TIME.match(values.get('start', '').strip())
            end = _ASS_TIME.match(values.get('end', '').strip())
            raw = values.get('text', '')
            if not (start and end) or re.search(r'\\p[1-9]', raw):
                continue
            body = _ASS_BLOCK.sub('', raw).replace('\\N', '\n').replace('\\n', '\n').replace('\\h', ' ')
            body = clean_cue_text(_BIDI_MARKS.sub('', body))  # the player sets the direction itself
            body = '\n'.join(part.strip() for part in body.splitlines() if part.strip())
            if not body:
                continue
            cue = (_ass_time(start), _ass_time(end), body)
            everything.append(cue)
            if not any(_ASS_SIGN.search(block) for block in _ASS_BLOCK.findall(raw)):
                dialogue.append(cue)
    # Layers repeat a line for its outline or shadow; lines may be stored out of order
    return sorted(dict.fromkeys(dialogue if len(dialogue) >= 5 else everything))


def _ass_time(match: re.Match) -> str:
    hours, minutes, seconds, fraction = match.groups()
    return f'{int(hours):02d}:{int(minutes):02d}:{int(seconds):02d}.{fraction.ljust(3, "0")}'


def to_vtt(cues: List[Tuple[str, str, str]]) -> str:
    parts = ['WEBVTT', '']
    for start, end, body in cues:
        parts += [f'{start} --> {end}', body, '']
    return '\n'.join(parts)


def _pick_file(names: List[str], episode: Optional[int]) -> Optional[str]:
    """The subtitle file in a ZIP: the one naming this episode when there are several"""
    subs = [n for n in names if n.lower().endswith(('.srt', '.vtt'))] \
        or [n for n in names if n.lower().endswith(('.ass', '.ssa'))]
    if len(subs) <= 1 or episode is None:
        return subs[0] if subs else None
    pattern = re.compile(rf'(?:e|ep|episode|[\s._-])0*{episode}(?!\d)', re.I)
    return next((n for n in subs if pattern.search(n)), None)


def _subtitle_from_download(content: bytes, episode: Optional[int]) -> Optional[str]:
    """WebVTT from a downloaded .srt/.vtt/.ass, or from the right file inside a .zip"""
    if content[:2] == b'PK':
        with zipfile.ZipFile(io.BytesIO(content)) as archive:
            name = _pick_file(archive.namelist(), episode)
            if not name:
                return None
            content = archive.read(name)
    text = decode_text(content)
    cues = parse_ass_cues(text) if re.search(r'^\[Events\]', text, re.M | re.I) else parse_cues(text)
    return to_vtt(cues) if len(cues) >= 5 else None  # a handful of lines is not a real file


# ---- Storage -----------------------------------------------------------------------------

def stored_track(cache_key: str) -> Optional[dict]:
    db = get_db()
    try:
        row = db.query(SubtitleTrack).filter(SubtitleTrack.cache_key == cache_key).first()
        return _track_info(row) if row else None
    finally:
        close_db(db)


def _store(cache_key: str, source: str, label: str, vtt: str) -> dict:
    db = get_db()
    try:
        row = SubtitleTrack(cache_key=cache_key, source=source, language='ar', label=label, vtt=vtt)
        db.add(row)
        db.commit()
        return _track_info(row)
    except IntegrityError:  # another viewer stored it a moment ago
        db.rollback()
        row = db.query(SubtitleTrack).filter(SubtitleTrack.cache_key == cache_key).first()
        return _track_info(row)
    finally:
        close_db(db)


def _track_info(row: SubtitleTrack) -> dict:
    return {'id': row.id, 'label': row.label, 'source': row.source, 'url': f'/subtitles/{row.id}.vtt'}


def track_vtt(track_id: int) -> Optional[str]:
    db = get_db()
    try:
        row = db.query(SubtitleTrack).filter(SubtitleTrack.id == track_id).first()
        return row.vtt if row else None
    finally:
        close_db(db)


def _missed(source: str, key: str) -> bool:
    return cache_manager.get('arabic_subtitle_miss', f'{MISS_CACHE_VERSION}:{source}:{key}', MISS_TTL) is not None


def _remember_miss(source: str, key: str) -> None:
    cache_manager.set('arabic_subtitle_miss', f'{MISS_CACHE_VERSION}:{source}:{key}', True)


# ---- 1. SubDL -------------------------------------------------------------------------------

def from_subdl(ep: Episode, language: str = 'AR') -> Optional[str]:
    """A subtitle file in `language` (SubDL code: AR, EN...) as WebVTT, or None"""
    params = {'api_key': api_config.SUBDL_API_KEY, 'tmdb_id': ep.tmdb_id, 'type': ep.kind,
              'languages': language, 'subs_per_page': 30, 'unpack': 1, 'client': 'custom_integration'}
    if ep.kind == 'tv':
        params.update(season_number=ep.season, episode_number=ep.episode)
    response = requests.get(SUBDL_SEARCH, params=params, headers={'Accept': 'application/json'},
                            timeout=TIMEOUT)
    response.raise_for_status()
    data = response.json()
    if not data.get('status'):
        if data.get('error'):
            raise RuntimeError('SubDL subtitle search failed')
        logger.info('SubDL: no result')
        return None

    # SubDL widens the search when nothing matches exactly, so check the episode again.
    # Single files from season packs (unpack=1) first, then single-episode uploads.
    downloads = []
    for sub in data.get('subtitles') or []:
        for f in sub.get('unpack_files') or []:
            if (f.get('language') or language).upper() == language and _same_episode(ep, f.get('season'), f.get('episode')) \
                    and (f.get('format') or 'srt').lower() in ('srt', 'vtt', 'ass', 'ssa') and f.get('url'):
                downloads.append((bool(f.get('hi')), f['url']))
        if not sub.get('url'):
            continue
        if not sub.get('full_season') and _same_episode(ep, sub.get('season'), sub.get('episode')):
            downloads.append((bool(sub.get('hi')), sub['url']))
        elif sub.get('full_season') and not sub.get('unpack_files') and _in_pack(ep, sub):
            # A season pack SubDL didn't unpack: the episode's file is picked by name in the ZIP
            downloads.append((True, sub['url']))
    # Not hearing-impaired first, packs last; a few tries at most (each is a download)
    refused = None
    for _, path in sorted(downloads, key=lambda d: d[0])[:6]:
        # SubDL appends the API key to its links, but a free key on a download counts as a
        # paid download and is refused (429). Without it the anonymous allowance applies
        # (300 a day per IP), and the key never travels in a download URL.
        path = urlsplit(path).path
        response = requests.get(SUBDL_DOWNLOAD + path, headers={'User-Agent': USER_AGENT}, timeout=TIMEOUT)
        if response.status_code == 404:
            continue
        if response.status_code == 403:  # some files need a paid SubDL key; the others may not
            refused = response
            continue
        response.raise_for_status()
        if response.ok:
            vtt = _subtitle_from_download(response.content, ep.episode)
            if vtt:
                return vtt
    if refused is not None:
        refused.raise_for_status()  # not a miss: the file exists, so ask again another time
    return None


def _in_pack(ep: Episode, sub: dict) -> bool:
    try:
        return (int(sub.get('season')) == ep.season
                and int(sub.get('episode_from') or 1) <= ep.episode <= int(sub.get('episode_end') or 0))
    except (TypeError, ValueError):
        return False


def _same_episode(ep: Episode, season, episode) -> bool:
    if ep.kind == 'movie':
        return True
    try:
        return int(season) == ep.season and int(episode) == ep.episode
    except (TypeError, ValueError):
        return False


# ---- 2. OpenSubtitles ---------------------------------------------------------------------

def _opensubtitles_headers(auth: bool = False) -> Dict[str, str]:
    headers = {'Api-Key': api_config.OPENSUBTITLES_API_KEY, 'User-Agent': USER_AGENT,
               'Accept': 'application/json'}
    if auth:
        token = _opensubtitles_token()
        if token:
            headers['Authorization'] = f'Bearer {token}'
    return headers


def _opensubtitles_token() -> Optional[str]:
    if not (api_config.OPENSUBTITLES_USERNAME and api_config.OPENSUBTITLES_PASSWORD):
        return None
    token = cache_manager.get('opensubtitles', 'token', 12 * 3600)
    if token:
        return token
    response = requests.post(f'{OPENSUBTITLES_API}/login', headers=_opensubtitles_headers(),
                             json={'username': api_config.OPENSUBTITLES_USERNAME,
                                   'password': api_config.OPENSUBTITLES_PASSWORD}, timeout=TIMEOUT)
    if not response.ok:
        logger.warning('OpenSubtitles login failed: HTTP %s', response.status_code)
        response.raise_for_status()
    token = response.json().get('token')
    if token:
        cache_manager.set('opensubtitles', 'token', token)
    return token


def from_opensubtitles(ep: Episode) -> Optional[str]:
    # The API asks for parameters in alphabetical order
    params = [('languages', 'ar'), ('order_by', 'download_count')]
    if ep.kind == 'tv':
        params += [('episode_number', ep.episode), ('parent_tmdb_id', ep.tmdb_id), ('season_number', ep.season)]
    else:
        params += [('tmdb_id', ep.tmdb_id)]
    params.sort()
    response = requests.get(f'{OPENSUBTITLES_API}/subtitles', params=params,
                            headers=_opensubtitles_headers(), timeout=TIMEOUT)
    response.raise_for_status()
    data = response.json()
    if data.get('errors'):
        raise RuntimeError('OpenSubtitles search failed')

    for item in data.get('data') or []:
        attrs = item.get('attributes') or {}
        details = attrs.get('feature_details') or {}
        if attrs.get('language') != 'ar' or attrs.get('machine_translated') or attrs.get('ai_translated'):
            continue  # DeepL below does machine translation already, from a better-timed file
        if ep.kind == 'tv' and not _same_episode(ep, details.get('season_number'), details.get('episode_number')):
            continue
        files = attrs.get('files') or []
        if not files:
            continue
        response = requests.post(f'{OPENSUBTITLES_API}/download', headers=_opensubtitles_headers(auth=True),
                                 json={'file_id': files[0].get('file_id'), 'sub_format': 'srt'}, timeout=TIMEOUT)
        if response.status_code in (401, 403, 406, 429):
            # No login, or the daily download allowance is used up: stop asking today
            logger.warning('OpenSubtitles download refused: HTTP %s', response.status_code)
        response.raise_for_status()
        link = response.json().get('link') if response.ok else None
        if link:
            download = requests.get(link, timeout=TIMEOUT)
            download.raise_for_status()
            vtt = _subtitle_from_download(download.content, ep.episode)
            if vtt:
                return vtt
    return None


# ---- 3. DeepL ----------------------------------------------------------------------------

_DEEPL_BATCH = 50        # texts per request
_DEEPL_BATCH_CHARS = 30000


def translate_vtt(english_vtt: str) -> Optional[str]:
    """English WebVTT -> Arabic WebVTT, cue by cue (timings unchanged)"""
    cues = parse_cues(english_vtt)
    if len(cues) < 5:
        return None
    key = api_config.DEEPL_API_KEY
    endpoint = DEEPL_FREE if key.endswith(':fx') else DEEPL_PRO
    texts = [body.replace('\n', '<br>') for _, _, body in cues]  # keep line breaks through HTML mode
    translated: List[str] = []
    batch: List[str] = []

    def flush():
        if not batch:
            return
        response = requests.post(endpoint, headers={'Authorization': f'DeepL-Auth-Key {key}', 'User-Agent': USER_AGENT},
                                 json={'text': batch, 'source_lang': 'EN', 'target_lang': 'AR',
                                       'tag_handling': 'html'}, timeout=30)
        if not response.ok:
            raise RuntimeError(f'DeepL HTTP {response.status_code}: {response.text[:200]}')
        translated.extend(t['text'] for t in response.json()['translations'])
        batch.clear()

    for text in texts:
        if len(batch) >= _DEEPL_BATCH or sum(map(len, batch)) + len(text) > _DEEPL_BATCH_CHARS:
            flush()
        batch.append(text)
    flush()
    if len(translated) != len(cues):
        return None
    return to_vtt([(start, end, re.sub(r'<br\s*/?>', '\n', text))
                   for (start, end, _), text in zip(cues, translated)])


# ---- Finding a track ---------------------------------------------------------------------------

# Each source gives its own Arabic version; the viewer can switch between them in the player.
SOURCES = ('subdl', 'opensubtitles', 'deepl')  # default order
LABELS = {'subdl': 'Arabic (SubDL)', 'opensubtitles': 'Arabic (OpenSubtitles)', 'deepl': 'Arabic (auto-translated)'}


def _source_key(source: str) -> str:
    return {'subdl': api_config.SUBDL_API_KEY, 'opensubtitles': api_config.OPENSUBTITLES_API_KEY,
            'deepl': api_config.DEEPL_API_KEY}[source]


def stored_versions(ep: Episode) -> Dict[str, dict]:
    """Arabic versions already stored for this episode, by source (newest kept per source)"""
    db = get_db()
    try:
        rows = (db.query(SubtitleTrack)
                .filter((SubtitleTrack.cache_key == ep.key) | SubtitleTrack.cache_key.like(f'{ep.key}:%'))
                .order_by(SubtitleTrack.id).all())
        return {row.source: _track_info(row) for row in rows}
    finally:
        close_db(db)


def versions(ep: Episode, english_vtt_url: Optional[str] = None) -> List[dict]:
    """Every Arabic version the player can offer for this episode, without fetching anything:
    state 'loaded' (stored), 'available' (can be fetched now) or 'none' (the source had nothing)."""
    stored = stored_versions(ep)
    result = []
    for source in SOURCES:
        if source in stored:
            result.append({**stored[source], 'state': 'loaded'})  # with its url: no extra request
            continue
        if not _source_key(source) or (source == 'deepl' and not (english_vtt_url or api_config.SUBDL_API_KEY)):
            continue  # not set up, or nothing to translate from
        state = 'none' if _missed(source, ep.key) else 'available'
        result.append({'source': source, 'label': LABELS[source], 'state': state})
    return result


def find_arabic_track(ep: Episode, english_vtt_url: Optional[str] = None,
                      source: Optional[str] = None, prefer: Optional[str] = None) -> Optional[dict]:
    """An Arabic track for this episode: stored, downloaded, or translated. None if none is found.

    source: only that source (the viewer picked it). prefer: that source first, then the others
    (the viewer's usual choice). Otherwise SubDL, OpenSubtitles, DeepL; the first one found wins.
    """
    stored = stored_versions(ep)
    if source in SOURCES:
        return stored.get(source) or _fetch_version(source, ep, english_vtt_url)
    if prefer in SOURCES:
        track = stored.get(prefer) or _fetch_version(prefer, ep, english_vtt_url)
        if track:
            return track
    # Something already stored opens at once; fetching happens only when nothing is
    for name in SOURCES:
        if name in stored:
            return stored[name]
    for name in SOURCES:
        track = _fetch_version(name, ep, english_vtt_url)
        if track:
            return track
    return None


def _fetch_version(source: str, ep: Episode, english_vtt_url: Optional[str]) -> Optional[dict]:
    if not _source_key(source) or _missed(source, ep.key):
        return None
    if source == 'deepl':
        return _translate_version(ep, english_vtt_url)
    fetch = from_subdl if source == 'subdl' else from_opensubtitles
    started = time.monotonic()
    try:
        vtt = fetch(ep)
    except (requests.RequestException, RuntimeError, ValueError, zipfile.BadZipFile) as exc:
        logger.warning('%s failed for %s: %s', source, ep.key, exc.__class__.__name__)
        return None  # an error is not a miss: try again next time
    logger.info('%s for %s: %s (%.1fs)', source, ep.key, 'found' if vtt else 'none', time.monotonic() - started)
    if not vtt:
        _remember_miss(source, ep.key)
        return None
    return _store(f'{ep.key}:{source}', source, LABELS[source], vtt)


def _english_text(ep: Episode, english_vtt_url: Optional[str]) -> Optional[str]:
    """The English subtitles to translate: the stream's own (anime on Source 1), or for any
    other video an English file from SubDL"""
    if english_vtt_url:
        response = requests.get(english_vtt_url, timeout=TIMEOUT)
        response.raise_for_status()
        return decode_text(response.content)
    if api_config.SUBDL_API_KEY:
        return from_subdl(ep, 'EN')
    return None


def _translate_version(ep: Episode, english_vtt_url: Optional[str]) -> Optional[dict]:
    try:
        english = _english_text(ep, english_vtt_url)
    except (requests.RequestException, RuntimeError, ValueError, zipfile.BadZipFile) as exc:
        logger.warning('English subtitles failed for %s: %s', ep.key, exc.__class__.__name__)
        return None
    if not english:
        _remember_miss('deepl', ep.key)  # no English file anywhere: nothing to translate
        return None
    # Keyed by the English file: another server's English file gets its own translation
    deepl_key = f'{ep.key}:deepl:{hashlib.sha1(english.encode()).hexdigest()[:16]}'
    found = stored_track(deepl_key)
    if found:
        return found
    try:
        vtt = translate_vtt(english)
    except (requests.RequestException, RuntimeError, KeyError, ValueError) as exc:
        logger.warning('DeepL failed for %s: %s', ep.key, exc)
        return None
    if not vtt:
        _remember_miss('deepl', ep.key)
        return None
    return _store(deepl_key, 'deepl', LABELS['deepl'], vtt)
