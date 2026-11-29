"""Free anime metadata providers for HomeFlix.

AniList is the primary catalog and Kitsu is the fallback. Neither endpoint provides
anime playback and neither proves that a stream has Arabic audio or subtitles.
"""
import time
from typing import Any, Dict, List, Optional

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
        media(search: $search, type: ANIME) {
          id
          idMal
          format
          status
          seasonYear
          episodes
          popularity
          averageScore
          genres
          isAdult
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
        query = query.strip()
        if len(query) < 2:
            return []
        limit = max(1, min(limit, 50))
        cache_key = f'{query.lower()}:{limit}'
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
                        'page': 1,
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
                media = (payload.get('data') or {}).get('Page', {}).get('media') or []
                normalized = [_normalize_anilist_media(item) for item in media]
                normalized = [item for item in normalized if not item['is_adult']]
                cache_manager.set('anilist', cache_key, normalized)
                return normalized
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
            id idMal format status seasonYear episodes popularity averageScore genres isAdult
            title { romaji english native }
            coverImage { large extraLarge }
            bannerImage
            siteUrl
            externalLinks { id site url language type }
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
                params={'filter[text]': query, 'page[limit]': limit},
                timeout=self.timeout,
            )
            response.raise_for_status()
            payload = response.json()
        except (requests.RequestException, ValueError) as exc:
            raise AnimeMetadataError('Kitsu fallback lookup failed') from exc

        normalized = []
        for item in payload.get('data') or []:
            attributes = item.get('attributes') or {}
            titles = attributes.get('titles') or {}
            canonical = attributes.get('canonicalTitle') or titles.get('en') or titles.get('en_jp') or ''
            poster = (attributes.get('posterImage') or {}).get('large')
            normalized.append({
                'provider': 'kitsu',
                'id': int(item['id']) if str(item.get('id', '')).isdigit() else item.get('id'),
                'mal_id': None,
                'anilist_id': None,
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
            })
        normalized = [item for item in normalized if not item['is_adult']]
        cache_manager.set('kitsu', cache_key, normalized)
        return normalized


class AnimeMetadataClient:
    """Search AniList first and use Kitsu only when AniList fails or has no result."""

    def __init__(self) -> None:
        self.anilist = AniListClient(timeout=api_config.REQUEST_TIMEOUT)
        self.kitsu = KitsuClient(timeout=api_config.REQUEST_TIMEOUT)

    def search(self, query: str, limit: int = 15) -> Dict[str, Any]:
        errors: List[str] = []
        try:
            results = self.anilist.search(query, limit)
            if results:
                return {'source': 'anilist', 'results': results, 'fallback': False, 'errors': errors}
            errors.append('AniList returned no anime')
        except AnimeMetadataError as exc:
            errors.append(str(exc))

        try:
            results = self.kitsu.search(query, limit)
            return {
                'source': 'kitsu',
                'results': results,
                'fallback': True,
                'errors': errors,
            }
        except AnimeMetadataError as exc:
            errors.append(str(exc))
            return {'source': 'none', 'results': [], 'fallback': True, 'errors': errors}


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
        'popularity': item.get('popularity'),
        'average_score': item.get('averageScore'),
        'genres': item.get('genres') or [],
        'poster': cover.get('extraLarge') or cover.get('large'),
        'banner': item.get('bannerImage'),
        'url': item.get('siteUrl'),
        'is_adult': bool(item.get('isAdult')),
        # Explicit values are not inferred from AniList SUB/DUB labels.
        'audio_languages': [],
        'subtitle_languages': [],
    }


def _kitsu_rating(value: Optional[str]) -> Optional[float]:
    if not value:
        return None
    try:
        rating = float(value)
        return round(rating * 10 / 8.407, 1)
    except (TypeError, ValueError):
        return None
