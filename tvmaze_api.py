"""When the next episode of a show airs, from TVmaze (https://www.tvmaze.com/api).

Free and keyless, about 20 calls per 10 seconds. Its data is licensed CC BY-SA, so pages
using it must link back to TVmaze. TVmaze numbers some seasons differently from TMDB, whose
numbers HomeFlix uses everywhere: only the date and time are returned, never the number.
"""
from typing import Any, Dict, Optional
from urllib.parse import urlparse

import requests

from config import api_config

_TIMEOUT = 6  # the page is already on screen; a slow answer is not worth waiting for


class TvMazeError(Exception):
    pass


def _get(url: str, params: Optional[dict] = None) -> Optional[Dict[str, Any]]:
    """The JSON answer, or None when TVmaze doesn't have it (404)"""
    try:
        response = requests.get(url, params=params, timeout=_TIMEOUT)
        if response.status_code == 404:
            return None
        response.raise_for_status()
        return response.json()
    except (requests.RequestException, ValueError) as exc:
        raise TvMazeError(f'TVmaze lookup failed: {exc}') from exc


def next_episode(imdb_id: Optional[str] = None, tvdb_id: Optional[int] = None) -> Optional[Dict[str, Any]]:
    """{'date', 'airs_at', 'url'} of the next episode, or None when no date is known.

    `airs_at` is None when only the day is known: TVmaze then fills in midday, which isn't real.
    """
    show = None
    for name, value in (('imdb', imdb_id), ('thetvdb', tvdb_id)):
        if value and not show:
            show = _get(f'{api_config.TVMAZE_API_BASE_URL}/lookup/shows', {name: value})
    link = (((show or {}).get('_links') or {}).get('nextepisode') or {}).get('href')
    # The link comes from the answer: only follow it to TVmaze itself
    if not link or urlparse(link).netloc != urlparse(api_config.TVMAZE_API_BASE_URL).netloc:
        return None
    episode = _get(link)
    if not episode or not episode.get('airdate'):
        return None
    return {
        'date': episode['airdate'],
        'airs_at': episode.get('airstamp') if episode.get('airtime') else None,
        'url': show.get('url'),
    }
