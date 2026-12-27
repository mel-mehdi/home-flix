"""Free, metadata-only anime providers for HomeFlix.

AniList and Kitsu provide catalog/episode metadata, not playable media. Their
records do not prove that Arabic audio or subtitles are available.
"""
import html
import re
import time
from typing import Any, Dict, List, Optional, Tuple

import requests

from config import api_config
from utils import cache_manager


class AnimeMetadataError(Exception):
    pass


def _status_code(response: requests.Response) -> int:
    return int(response.status_code)


def _anilist_search_query() -> str:
    return '''
    query SearchAnime($search: String, $page: Int, $perPage: Int) {
      Page(page: $page, perPage: $perPage) {
        pageInfo { hasNextPage }
        media(search: $search, type: ANIME) {
          id
          idMal
          format
          status
          seasonYear
          episodes
          duration
          popularity
          averageScore
          genres
          isAdult
          description(asHtml: false)
          title { romaji english native }
          coverImage { large extraLarge }
          bannerImage
          siteUrl
          externalLinks { id site url language type }
        }
      }
    }
    '''


class AniListClient:
    def __init__(self, timeout: int = 10) -> None:
        self.timeout = timeout

    def search(self, query: str, limit: int = 15) -> List[Dict[str, Any]]:
        return self.search_page(query, limit)[0]

    def search_page(self, query: str, limit: int = 15, page: int = 1) -> Tuple[List[Dict[str, Any]], bool]:
        query = query.strip()
        if len(query) < 2:
            return [], False
        limit = max(1, min(limit, 50))
        page = max(1, page)
        cache_key = f'{query.lower()}:{page}:{limit}'
        cached = cache_manager.get('anilist', cache_key, 3600)
        if cached is not None:
            return cached

        last_error: Optional[Exception] = None
        for attempt in range(3):
            try:
                response = requests.post(
                    api_config.ANILIST_GRAPHQL_URL,
                    json={'query': _anilist_search_query(), 'variables': {
                        'search': query,
                        'page': page,
                        'perPage': limit,
                    }},
                    timeout=self.timeout,
                )
                if response.status_code == 429:
                    retry_after = int(response.headers.get('Retry-After', '1'))
                    time.sleep(max(1, retry_after))
                    continue
                if response.status_code >= 500:
                    time.sleep(attempt + 1)
                    continue
                response.raise_for_status()
                payload = response.json()
                if payload.get('errors'):
                    raise AnimeMetadataError(str(payload['errors'][0].get('message', 'AniList query failed')))
                page_data = (payload.get('data') or {}).get('Page') or {}
                media = page_data.get('media') or []
                normalized = [_normalize_anilist_media(item) for item in media]
                normalized = [item for item in normalized if not item['is_adult']]
                result = (normalized, bool((page_data.get('pageInfo') or {}).get('hasNextPage')))
                cache_manager.set('anilist', cache_key, result)
                return result
            except requests.RequestException as exc:
                last_error = exc
                time.sleep(attempt + 1)
            except ValueError as exc:
                raise AnimeMetadataError('AniList returned invalid JSON') from exc

        raise AnimeMetadataError(
            f'AniList is unavailable (HTTP {_status_code(response) if "response" in locals() else "network error"})'
        ) from last_error

    def get(self, anilist_id: int) -> Optional[Dict[str, Any]]:
        cache_key = f'id:{anilist_id}'
        cached = cache_manager.get('anilist', cache_key, 3600)
        if cached is not None:
            return cached
        query = '''
        query AnimeById($id: Int) {
          Media(id: $id, type: ANIME) {
            id idMal format status seasonYear episodes duration popularity averageScore genres isAdult
            description(asHtml: false)
            title { romaji english native }
            coverImage { large extraLarge }
            bannerImage
            siteUrl
            externalLinks { id site url language type }
            nextAiringEpisode { airingAt episode }
          }
        }
        '''
        try:
            response = requests.post(
                api_config.ANILIST_GRAPHQL_URL,
                json={'query': query, 'variables': {'id': anilist_id}},
                timeout=self.timeout,
            )
            response.raise_for_status()
            payload = response.json()
            media = (payload.get('data') or {}).get('Media')
            if not media:
                return None
            normalized = _normalize_anilist_media(media)
            cache_manager.set('anilist', cache_key, normalized)
            return normalized
        except (requests.RequestException, ValueError) as exc:
            raise AnimeMetadataError('AniList lookup failed') from exc

    def season_entry(self, anilist_id: int) -> Optional[Dict[str, Any]]:
        """Episode count, status and related anime of one entry, to walk from season to season,
        with its titles and start date (year, month, day or None) to find it on another site.

        Same field names as EmnexAnime's /api/anime/<id>, which costs a request of its quota.
        """
        cache_key = f'season:{anilist_id}'
        cached = cache_manager.get('anilist', cache_key, 6 * 3600)
        if cached is not None:
            return cached
        query = '''
        query SeasonEntry($id: Int) {
          Media(id: $id, type: ANIME) {
            id status episodes
            title { romaji english }
            synonyms
            startDate { year month day }
            relations { edges { relationType(version: 2)
                                node { id type format seasonYear startDate { year } } } }
          }
        }
        '''
        try:
            response = requests.post(
                api_config.ANILIST_GRAPHQL_URL,
                json={'query': query, 'variables': {'id': anilist_id}},
                timeout=self.timeout,
            )
            response.raise_for_status()
            media = (response.json().get('data') or {}).get('Media')
        except (requests.RequestException, ValueError) as exc:
            raise AnimeMetadataError('AniList season lookup failed') from exc
        if not media:
            return None
        entry = {
            'id': media.get('id'),
            'status': media.get('status'),
            'episodes': media.get('episodes'),
            'titles': [title for title in ((media.get('title') or {}).get('english'),
                                           (media.get('title') or {}).get('romaji')) if title],
            'synonyms': media.get('synonyms') or [],
            'started': _full_date(media.get('startDate')),
            'relations': [{
                'relation': edge.get('relationType'),
                'id': node.get('id'),
                'format': node.get('format'),
                'year': node.get('seasonYear') or (node.get('startDate') or {}).get('year'),
            } for edge in (media.get('relations') or {}).get('edges') or []
                for node in [edge.get('node') or {}] if node.get('type') == 'ANIME'],
        }
        cache_manager.set('anilist', cache_key, entry)
        return entry


class KitsuClient:
    def __init__(self, timeout: int = 10) -> None:
        self.timeout = timeout

    def search(self, query: str, limit: int = 15) -> List[Dict[str, Any]]:
        query = query.strip()
        if len(query) < 2:
            return []
        limit = max(1, min(limit, 50))
        cache_key = f'{query.lower()}:{limit}'
        cached = cache_manager.get('kitsu', cache_key, 3600)
        if cached is not None:
            return cached

        try:
            response = requests.get(
                f'{api_config.KITSU_API_BASE_URL.rstrip("/")}/anime',
                params={
                    'filter[text]': query,
                    'page[limit]': limit,
                    'include': 'mappings',
                },
                timeout=self.timeout,
            )
            response.raise_for_status()
            payload = response.json()
        except (requests.RequestException, ValueError) as exc:
            raise AnimeMetadataError('Kitsu anime lookup failed') from exc

        mappings = {
            str(item.get('id')): item
            for item in payload.get('included') or []
            if item.get('type') == 'mappings'
        }
        normalized = []
        for item in payload.get('data') or []:
            attributes = item.get('attributes') or {}
            titles = attributes.get('titles') or {}
            canonical = attributes.get('canonicalTitle') or titles.get('en') or titles.get('en_jp') or ''
            poster = (attributes.get('posterImage') or {}).get('large')
            mapped_ids = _kitsu_external_ids(item, mappings)
            kitsu_id = _numeric_id(item.get('id'))
            normalized.append({
                'provider': 'kitsu',
                'id': kitsu_id,
                'kitsu_id': kitsu_id,
                'mal_id': mapped_ids.get('myanimelist/anime'),
                'anilist_id': mapped_ids.get('anilist/anime'),
                'provider_ids': {
                    'kitsu': kitsu_id,
                    **({'anilist': mapped_ids['anilist/anime']}
                       if mapped_ids.get('anilist/anime') is not None else {}),
                    **({'myanimelist': mapped_ids['myanimelist/anime']}
                       if mapped_ids.get('myanimelist/anime') is not None else {}),
                },
                'providers': ['kitsu'],
                'title': {
                    'romaji': titles.get('en_jp') or canonical,
                    'english': titles.get('en'),
                    'native': titles.get('ja_jp'),
                },
                'canonical_title': canonical,
                'format': (attributes.get('subtype') or '').upper(),
                'status': (attributes.get('status') or '').upper(),
                'year': int((attributes.get('startDate') or '0')[:4] or 0),
                'episodes': attributes.get('episodeCount'),
                'popularity': attributes.get('popularityRank'),
                'average_score': _kitsu_rating(attributes.get('averageRating')),
                'genres': [],
                'poster': poster,
                'banner': None,
                'url': f"https://kitsu.io/anime/{item.get('attributes', {}).get('slug', item['id'])}",
                'is_adult': attributes.get('ageRating') in ('R18', 'R18+'),
                'audio_languages': [],
                'subtitle_languages': [],
                'language_availability': _unknown_language_availability(),
                'playback_available': None,
            })
        normalized = [item for item in normalized if not item['is_adult']]
        cache_manager.set('kitsu', cache_key, normalized)
        return normalized

    def find_by_anilist_id(self, anime: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        """Find a Kitsu record only when its explicit mapping matches the AniList ID."""
        titles = anime.get('title') or {}
        names = [titles.get(key) for key in ('english', 'romaji', 'native')]
        names.append(anime.get('canonical_title'))
        seen = set()
        for name in names:
            if not name or name.strip().lower() in seen:
                continue
            seen.add(name.strip().lower())
            for candidate in self.search(name, 10):
                if candidate.get('anilist_id') == anime.get('anilist_id'):
                    return candidate
        return None

    def episodes(self, kitsu_id: int, page_size: int = 20) -> List[Dict[str, Any]]:
        cache_key = f'episodes:{kitsu_id}'
        cached = cache_manager.get('kitsu', cache_key, 3600)
        if cached is not None:
            return cached

        base_url = f'{api_config.KITSU_API_BASE_URL.rstrip("/")}/anime/{kitsu_id}/episodes'
        episodes = []
        offset = 0
        max_pages = 100
        for _ in range(max_pages):
            try:
                response = requests.get(
                    base_url,
                    params={'page[limit]': page_size, 'page[offset]': offset},
                    timeout=self.timeout,
                )
                response.raise_for_status()
                payload = response.json()
            except (requests.RequestException, ValueError) as exc:
                raise AnimeMetadataError('Kitsu episode lookup failed') from exc

            page = payload.get('data') or []
            for item in page:
                attributes = item.get('attributes') or {}
                titles = attributes.get('titles') or {}
                episodes.append({
                    'id': _numeric_id(item.get('id')),
                    'number': _numeric_id(attributes.get('number')),
                    'season_number': _numeric_id(attributes.get('seasonNumber')),
                    'relative_number': _numeric_id(attributes.get('relativeNumber')),
                    'title': attributes.get('canonicalTitle')
                             or titles.get('en_us')
                             or titles.get('en_jp')
                             or titles.get('ja_jp'),
                    'air_date': attributes.get('airdate'),
                    'duration_minutes': _numeric_id(attributes.get('length')),
                    'summary': attributes.get('synopsis'),
                    'thumbnail': (attributes.get('thumbnail') or {}).get('original'),
                    'source': 'kitsu',
                    'audio_languages': [],
                    'subtitle_languages': [],
                    'language_availability': _unknown_language_availability(),
                    'playback_available': None,
                })

            if len(page) < page_size:
                break
            offset += len(page)
        else:
            raise AnimeMetadataError('Kitsu episode pagination limit reached; roster is unverified')

        cache_manager.set('kitsu', cache_key, episodes)
        return episodes


class JikanClient:
    """MyAnimeList data via the free Jikan v4 API, used to enrich an AniList entry.

    Public rate limit: 3 req/sec, 60 req/min. We only call it once per details page
    and cache for a day, so the limit is not a concern in practice.
    """

    def __init__(self, timeout: int = 10) -> None:
        self.timeout = timeout

    def get_full(self, mal_id: int) -> Optional[Dict[str, Any]]:
        """Fetch /anime/{mal_id}/full and return a small normalized bundle, or None."""
        if not mal_id:
            return None
        cache_key = f'full:{mal_id}'
        cached = cache_manager.get('jikan', cache_key, 86400)
        if cached is not None:
            return cached

        url = f'{api_config.JIKAN_API_BASE_URL.rstrip("/")}/anime/{mal_id}/full'
        try:
            response = requests.get(url, timeout=self.timeout)
            if response.status_code == 404:
                cache_manager.set('jikan', cache_key, {})
                return {}
            if response.status_code == 429:
                return None  # rate-limited: don't cache, try again next visit
            response.raise_for_status()
            data = (response.json() or {}).get('data') or {}
        except (requests.RequestException, ValueError):
            return None

        result = _normalize_jikan(data)
        cache_manager.set('jikan', cache_key, result)
        return result

    def get_episodes(self, mal_id: int, max_pages: int = 3) -> List[Dict[str, Any]]:
        """Fetch /anime/{mal_id}/episodes (100 per page): title, air date, filler/recap flags."""
        if not mal_id:
            return []
        cache_key = f'episodes:{mal_id}'
        cached = cache_manager.get('jikan', cache_key, 86400)
        if cached is not None:
            return cached

        collected: List[Dict[str, Any]] = []
        for page in range(1, max_pages + 1):
            url = f'{api_config.JIKAN_API_BASE_URL.rstrip("/")}/anime/{mal_id}/episodes'
            try:
                response = requests.get(url, params={'page': page}, timeout=self.timeout)
                if response.status_code in (404, 429):
                    break
                response.raise_for_status()
                payload = response.json() or {}
            except (requests.RequestException, ValueError):
                break
            for ep in payload.get('data') or []:
                collected.append({
                    'number': ep.get('mal_id'),
                    'title': ep.get('title') or ep.get('title_romanji') or ep.get('title_japanese'),
                    'aired': (ep.get('aired') or '')[:10] if ep.get('aired') else None,
                    'filler': bool(ep.get('filler')),
                    'recap': bool(ep.get('recap')),
                    'score': ep.get('score'),
                })
            if not (payload.get('pagination') or {}).get('has_next_page'):
                break

        cache_manager.set('jikan', cache_key, collected)
        return collected


def _normalize_jikan(data: Dict[str, Any]) -> Dict[str, Any]:
    trailer = data.get('trailer') or {}
    aired = (data.get('aired') or {}).get('string')
    studios = [studio.get('name') for studio in (data.get('studios') or []) if studio.get('name')]
    producers = [p.get('name') for p in (data.get('producers') or []) if p.get('name')]
    source = data.get('source')
    rating = data.get('rating')  # e.g., 'PG-13 - Teens 13 or older'
    synopsis = (data.get('synopsis') or '').strip() or None
    background = (data.get('background') or '').strip() or None
    return {
        'mal_url': data.get('url'),
        'synopsis': synopsis,
        'background': background,
        'trailer_youtube_id': trailer.get('youtube_id'),
        'trailer_url': trailer.get('url'),
        'trailer_embed_url': trailer.get('embed_url'),
        'studios': studios,
        'producers': producers,
        'source': source,
        'rating': rating.split(' - ')[0] if rating else None,  # 'PG-13'
        'rating_full': rating,
        'aired': aired,
        'season_label': (
            f"{(data.get('season') or '').title()} {data.get('year')}"
            if data.get('season') and data.get('year') else None
        ),
    }


class AnimeMetadataClient:
    """Aggregate AniList, Kitsu and Jikan records, merging only on explicit IDs."""

    def __init__(self) -> None:
        self.anilist = AniListClient(timeout=api_config.REQUEST_TIMEOUT)
        self.kitsu = KitsuClient(timeout=api_config.REQUEST_TIMEOUT)
        self.jikan = JikanClient(timeout=api_config.REQUEST_TIMEOUT)

    def search(self, query: str, limit: int = 15) -> Dict[str, Any]:
        errors: List[str] = []
        anilist_results: List[Dict[str, Any]] = []
        kitsu_results: List[Dict[str, Any]] = []
        try:
            anilist_results = self.anilist.search(query, limit)
            if not anilist_results:
                errors.append('AniList returned no anime')
        except AnimeMetadataError as exc:
            errors.append(str(exc))

        try:
            kitsu_results = self.kitsu.search(query, limit)
            if not kitsu_results:
                errors.append('Kitsu returned no anime')
        except AnimeMetadataError as exc:
            errors.append(str(exc))

        results: List[Dict[str, Any]] = []
        by_anilist_id: Dict[int, Dict[str, Any]] = {}
        max_results = max(len(anilist_results), len(kitsu_results))
        for index in range(max_results):
            for provider_results in (anilist_results, kitsu_results):
                if index >= len(provider_results):
                    continue
                item = dict(provider_results[index])
                item.setdefault('providers', [item.get('provider')])
                item.setdefault('provider_ids', {
                    item.get('provider'): item.get('id')
                })
                anilist_id = item.get('anilist_id')
                existing = by_anilist_id.get(anilist_id) if anilist_id else None
                if existing:
                    for provider in item['providers']:
                        if provider not in existing['providers']:
                            existing['providers'].append(provider)
                    existing['provider_ids'].update(item['provider_ids'])
                    if not existing.get('mal_id') and item.get('mal_id'):
                        existing['mal_id'] = item['mal_id']
                elif len(results) < max(1, min(limit, 50)):
                    results.append(item)
                    if anilist_id:
                        by_anilist_id[anilist_id] = item

        source = 'aggregate' if anilist_results and kitsu_results else (
            'anilist' if anilist_results else 'kitsu' if kitsu_results else 'none'
        )
        return {
            'source': source,
            'results': results,
            'fallback': not bool(anilist_results),
            'errors': errors,
        }

    def episodes(self, anilist_id: int) -> Optional[Dict[str, Any]]:
        anime = self.anilist.get(anilist_id)
        if not anime:
            return None

        kitsu_anime = self.kitsu.find_by_anilist_id(anime)
        if not kitsu_anime:
            return {
                'anilist_id': anilist_id,
                'kitsu_id': None,
                'episodes': [],
                'expected_episode_count': anime.get('episodes'),
                'listed_episode_count': 0,
                'missing_episode_numbers': None,
                'episode_roster_status': 'unverified',
                'playback_coverage_status': 'unknown',
                'language_availability': _unknown_language_availability(),
                'playback_available': None,
                'source': None,
            }

        episodes = self.kitsu.episodes(kitsu_anime['kitsu_id'])
        expected = anime.get('episodes')
        episode_numbers = sorted({
            episode['number'] for episode in episodes
            if isinstance(episode.get('number'), int) and episode['number'] > 0
        })
        finished = anime.get('status') == 'FINISHED'
        missing = None
        complete = False
        if isinstance(expected, int) and expected > 0 and expected <= 10000:
            missing = sorted(set(range(1, expected + 1)) - set(episode_numbers))
            complete = finished and not missing and len(episode_numbers) == expected

        return {
            'anilist_id': anilist_id,
            'kitsu_id': kitsu_anime['kitsu_id'],
            'episodes': episodes,
            'expected_episode_count': expected,
            'listed_episode_count': len(episode_numbers),
            'missing_episode_numbers': missing,
            'episode_roster_status': 'verified_complete' if complete else 'unverified',
            'playback_coverage_status': 'unknown',
            'language_availability': _unknown_language_availability(),
            'playback_available': None,
            'source': 'kitsu',
        }


def _full_date(date: Optional[Dict[str, Any]]) -> Optional[Tuple[int, int, int]]:
    parts = tuple((date or {}).get(part) for part in ('year', 'month', 'day'))
    return parts if all(parts) else None


def _normalize_anilist_media(item: Dict[str, Any]) -> Dict[str, Any]:
    titles = item.get('title') or {}
    cover = item.get('coverImage') or {}
    return {
        'provider': 'anilist',
        'id': item.get('id'),
        'mal_id': item.get('idMal'),
        'anilist_id': item.get('id'),
        'title': titles,
        'canonical_title': titles.get('english') or titles.get('romaji') or titles.get('native') or '',
        'format': item.get('format'),
        'status': item.get('status'),
        'year': item.get('seasonYear'),
        'episodes': item.get('episodes'),
        'next_airing': item.get('nextAiringEpisode'),  # {'airingAt': unix time, 'episode': n}; get() only
        'episode_duration': item.get('duration'),
        'popularity': item.get('popularity'),
        'average_score': item.get('averageScore'),
        'genres': item.get('genres') or [],
        'description': _clean_anilist_description(item.get('description')),
        'poster': cover.get('extraLarge') or cover.get('large'),
        'banner': item.get('bannerImage'),
        'url': item.get('siteUrl'),
        'is_adult': bool(item.get('isAdult')),
        # Explicit values are not inferred from AniList SUB/DUB labels.
        'audio_languages': [],
        'subtitle_languages': [],
        'language_availability': _unknown_language_availability(),
        'playback_available': None,
        'providers': ['anilist'],
        'provider_ids': {'anilist': item.get('id')},
    }


_ANILIST_TAG = re.compile(r'<[^>]+>')
_ANILIST_SOURCE_NOTE = re.compile(r'\(\s*source\s*:[^)]*\)', re.IGNORECASE)


def _clean_anilist_description(text: Optional[str]) -> str:
    """Flatten AniList's HTML description to a readable plain-text synopsis."""
    if not text:
        return ''
    text = text.replace('<br>', '\n').replace('<br/>', '\n').replace('<br />', '\n')
    text = _ANILIST_TAG.sub('', text)
    text = html.unescape(text)
    text = _ANILIST_SOURCE_NOTE.sub('', text)
    return re.sub(r'\n{3,}', '\n\n', text).strip()


def _unknown_language_availability() -> Dict[str, str]:
    return {
        'arabic_dub': 'unknown',
        'arabic_sub': 'unknown',
        'english_sub': 'unknown',
        'japanese_audio': 'unknown',
    }


def _numeric_id(value: Any) -> Optional[int]:
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _kitsu_external_ids(
    anime: Dict[str, Any], included_mappings: Dict[str, Dict[str, Any]]
) -> Dict[str, int]:
    mapping_refs = (
        (anime.get('relationships') or {}).get('mappings') or {}
    ).get('data') or []
    external_ids = {}
    for reference in mapping_refs:
        mapping = included_mappings.get(str(reference.get('id')))
        attributes = (mapping or {}).get('attributes') or {}
        site = attributes.get('externalSite')
        external_id = _numeric_id(attributes.get('externalId'))
        if site and external_id is not None:
            external_ids[site] = external_id
    return external_ids


def _kitsu_rating(value: Optional[str]) -> Optional[float]:
    if not value:
        return None
    try:
        rating = float(value)
        return round(rating * 10 / 8.407, 1)
    except (TypeError, ValueError):
        return None
