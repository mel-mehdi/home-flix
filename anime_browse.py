"""The Anime page's Browse grid (templates/anime.html), filtered on AniList.

TMDB has no anime demographics or themes (Shōnen, Isekai, Mecha…), AniList has them as genres and
tags. Cards open /anime/details/<AniList id>, which finds the title's HomeFlix page.
"""
import time
from typing import Any, Dict, List, Optional, Tuple

import requests

from config import api_config
from utils import cache_manager

SORTS = {'popular': 'POPULARITY_DESC', 'top': 'SCORE_DESC', 'new': 'START_DATE_DESC'}

# key -> (label, AniList formats)
FORMATS = {
    'tv': ('TV Series', ['TV', 'TV_SHORT']),
    'movie': ('Movie', ['MOVIE']),
    'ova': ('OVA', ['OVA']),
    'ona': ('ONA', ['ONA']),
    'special': ('Special', ['SPECIAL']),
}
FORMAT_BADGES = {'TV': 'TV', 'TV_SHORT': 'TV Short', 'MOVIE': 'Movie', 'OVA': 'OVA', 'ONA': 'ONA',
                 'SPECIAL': 'Special', 'MUSIC': 'Music'}

# Filter rows: (key, label, options). An option is (key, label, 'genre' or 'tag', AniList name).
# One choice per row; choices in different rows combine (Shōnen + Isekai = shōnen isekai).
FILTER_GROUPS = [
    ('demographic', 'Demographic', [
        ('shounen', 'Shōnen', 'tag', 'Shounen'),
        ('shoujo', 'Shōjo', 'tag', 'Shoujo'),
        ('seinen', 'Seinen', 'tag', 'Seinen'),
        ('josei', 'Josei', 'tag', 'Josei'),
        ('kodomomuke', 'Kodomomuke', 'tag', 'Kids'),
    ]),
    ('genre', 'Genre', [
        ('action', 'Action', 'genre', 'Action'),
        ('adventure', 'Adventure', 'genre', 'Adventure'),
        ('comedy', 'Comedy', 'genre', 'Comedy'),
        ('drama', 'Drama', 'genre', 'Drama'),
        ('fantasy', 'Fantasy', 'genre', 'Fantasy'),
        ('horror', 'Horror', 'genre', 'Horror'),
        ('mystery', 'Mystery', 'genre', 'Mystery'),
        ('romance', 'Romance', 'genre', 'Romance'),
        ('sci-fi', 'Sci-Fi', 'genre', 'Sci-Fi'),
        ('slice-of-life', 'Slice of Life', 'genre', 'Slice of Life'),
        ('sports', 'Sports', 'genre', 'Sports'),
        ('supernatural', 'Supernatural', 'genre', 'Supernatural'),
        ('thriller', 'Suspense / Thriller', 'genre', 'Thriller'),
    ]),
    ('theme', 'Theme', [
        ('isekai', 'Isekai', 'tag', 'Isekai'),
        ('mecha', 'Mecha', 'genre', 'Mecha'),
        ('magical-girl', 'Mahō Shōjo', 'genre', 'Mahou Shoujo'),
        ('iyashikei', 'Iyashikei', 'tag', 'Iyashikei'),
        ('psychological', 'Psychological', 'genre', 'Psychological'),
        ('cyberpunk', 'Cyberpunk', 'tag', 'Cyberpunk'),
        ('steampunk', 'Steampunk', 'tag', 'Steampunk'),
        ('post-apocalyptic', 'Post-Apocalyptic', 'tag', 'Post-Apocalyptic'),
        ('historical', 'Historical', 'tag', 'Historical'),
        ('martial-arts', 'Martial Arts', 'tag', 'Martial Arts'),
        ('military', 'Military', 'tag', 'Military'),
        ('music', 'Music / Idol', 'genre', 'Music'),
        ('cooking', 'Gourmet / Cooking', 'tag', 'Food'),
        ('school', 'School', 'tag', 'School'),
        ('workplace', 'Workplace', 'tag', 'Work'),
        ('harem', 'Harem', 'tag', 'Female Harem'),
        ('reverse-harem', 'Reverse Harem', 'tag', 'Male Harem'),
        ('boys-love', "Boys' Love", 'tag', "Boys' Love"),
        ('girls-love', "Girls' Love", 'tag', 'Yuri'),
        ('ecchi', 'Ecchi', 'genre', 'Ecchi'),
    ]),
]
_OPTIONS = {group: {key: (kind, name) for key, _, kind, name in options} for group, _, options in FILTER_GROUPS}

# Options only some accounts see (lower-case usernames); for everyone else they are not offered or accepted
PRIVATE_OPTIONS = {('theme', 'ecchi'): frozenset({'melmehdi'})}


def _allowed(group: str, key: str, username: Optional[str]) -> bool:
    users = PRIVATE_OPTIONS.get((group, key))
    return users is None or (username or '').lower() in users

# AniList ranks how strongly a tag fits a title (0-100); weaker ones would put Bleach under Isekai
MIN_TAG_RANK = 70
PER_PAGE = 30

_QUERY = '''
query Browse($page: Int, $perPage: Int, $sort: [MediaSort], $formats: [MediaFormat], $genres: [String],
             $tags: [String], $minRank: Int, $minPopularity: Int) {
  Page(page: $page, perPage: $perPage) {
    pageInfo { hasNextPage }
    media(type: ANIME, isAdult: false, sort: $sort, format_in: $formats, genre_in: $genres, tag_in: $tags,
          minimumTagRank: $minRank, popularity_greater: $minPopularity, status_not: NOT_YET_RELEASED) {
      id format seasonYear averageScore
      startDate { year }
      title { romaji english }
      coverImage { large extraLarge }
    }
  }
}
'''


class BrowseError(Exception):
    pass


def filter_groups(username: Optional[str] = None) -> List[Dict[str, Any]]:
    """The filter rows this user sees: [{key, label, options: [[key, label], ...]}]"""
    return [{'key': group, 'label': label,
             'options': [[key, text] for key, text, _, _ in options if _allowed(group, key, username)]}
            for group, label, options in FILTER_GROUPS]


def formats() -> List[List[str]]:
    return [[key, label] for key, (label, _) in FORMATS.items()]


def check(fmt: str, sort: str, filters: Dict[str, str], username: Optional[str] = None) -> Optional[str]:
    """Why these Browse parameters are wrong for this user, or None when they are fine"""
    if fmt and fmt not in FORMATS:
        return f'format must be one of {", ".join(FORMATS)}'
    if sort not in SORTS:
        return f'sort must be one of {", ".join(SORTS)}'
    for group, value in filters.items():
        if value and (value not in _OPTIONS[group] or not _allowed(group, value, username)):
            return f'unknown {group}: {value}'
    return None


def variables(fmt: str, sort: str, filters: Dict[str, str], page: int) -> Dict[str, Any]:
    """The AniList query variables for one Browse page"""
    genres, tags = [], []
    for group, value in filters.items():
        if value:
            kind, name = _OPTIONS[group][value]
            (genres if kind == 'genre' else tags).append(name)
    found = {'page': page, 'perPage': PER_PAGE, 'sort': [SORTS[sort], 'ID_DESC']}
    if fmt:
        found['formats'] = FORMATS[fmt][1]
    if genres:
        found['genres'] = genres  # AniList keeps titles that have all of them
    if tags:
        found['tags'] = tags
        found['minRank'] = MIN_TAG_RANK
    if sort == 'top':
        found['minPopularity'] = 1000  # a high score from a handful of votes is not "top rated"
    return found


def card(media: Dict[str, Any]) -> Dict[str, Any]:
    titles = media.get('title') or {}
    cover = media.get('coverImage') or {}
    score = media.get('averageScore')
    return {
        'anilist_id': media['id'],
        'title': titles.get('english') or titles.get('romaji') or '',
        'poster': cover.get('extraLarge') or cover.get('large'),
        'year': media.get('seasonYear') or (media.get('startDate') or {}).get('year'),
        'rating': round(score / 10, 1) if score else None,
        'badge': FORMAT_BADGES.get(media.get('format') or '', ''),
        'url': f"/anime/details/{media['id']}",
    }


def browse(fmt: str, sort: str, filters: Dict[str, str], page: int, timeout: int = 10) -> Dict[str, Any]:
    """One page of the Browse grid: {'items': [card, ...], 'has_more': bool}. Kept for an hour."""
    query_vars = variables(fmt, sort, filters, page)
    cache_key = repr(sorted(query_vars.items()))
    cached = cache_manager.get('anime_browse', cache_key, 3600)
    if cached is not None:
        return cached
    media, has_more = _fetch(query_vars, timeout)
    result = {'items': [card(m) for m in media if m.get('id')], 'has_more': has_more}
    cache_manager.set('anime_browse', cache_key, result)
    return result


def _fetch(query_vars: Dict[str, Any], timeout: int) -> Tuple[List[Dict[str, Any]], bool]:
    last_problem = 'network error'
    for attempt in range(3):
        try:
            response = requests.post(api_config.ANILIST_GRAPHQL_URL,
                                     json={'query': _QUERY, 'variables': query_vars}, timeout=timeout)
        except requests.RequestException as exc:
            last_problem = f'network error ({exc.__class__.__name__})'
            time.sleep(attempt + 1)
            continue
        if response.status_code == 429:  # AniList allows about 30 requests a minute
            last_problem = 'HTTP 429'
            time.sleep(min(5, max(1, int(response.headers.get('Retry-After', '1') or 1))))
            continue
        if response.status_code >= 500:
            last_problem = f'HTTP {response.status_code}'
            time.sleep(attempt + 1)
            continue
        try:
            payload = response.json()
        except ValueError as exc:
            raise BrowseError('AniList returned invalid JSON') from exc
        if payload.get('errors'):
            raise BrowseError(str(payload['errors'][0].get('message') or 'AniList query failed'))
        page = (payload.get('data') or {}).get('Page') or {}
        return page.get('media') or [], bool((page.get('pageInfo') or {}).get('hasNextPage'))
    raise BrowseError(f'AniList is unavailable ({last_problem})')
