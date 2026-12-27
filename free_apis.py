"""The list of free public APIs from https://www.freepublicapis.com/api.

Keyless, 1,000 requests a day, so the whole list is fetched once and then searched here.
"""
import re
from typing import Any, Dict, List

import requests

from config import api_config
from utils import cache_manager

_LIST_SECONDS = 6 * 3600
_ADULT = re.compile(r'hentai|nsfw|porn', re.IGNORECASE)


class FreeApisError(Exception):
    pass


def _web_link(value: Any) -> str:
    """The address when it is a normal web page, so a listed link can't run a script"""
    value = str(value or '').strip()
    return value if value.lower().startswith(('https://', 'http://')) else ''


def all_apis() -> List[Dict[str, Any]]:
    """Every listed API, best first (the service returns at most 1,000); adult ones left out"""
    cached = cache_manager.get('free_apis', 'list', _LIST_SECONDS)
    if cached is not None:
        return cached
    try:
        response = requests.get(api_config.FREE_PUBLIC_APIS_URL, params={'limit': 1000, 'sort': 'best'},
                                timeout=api_config.REQUEST_TIMEOUT)
        response.raise_for_status()
        rows = response.json()
    except (requests.RequestException, ValueError) as exc:
        raise FreeApisError(f'Free Public APIs list failed: {exc}') from exc
    if not isinstance(rows, list):
        raise FreeApisError('Free Public APIs sent something other than a list')

    apis = [{
        'emoji': row.get('emoji') or '',
        'title': row['title'],
        'description': row.get('description') or '',
        'docs': _web_link(row.get('documentation')),
        'source': _web_link(row.get('source')),
        'health': row.get('health'),
    } for row in rows if isinstance(row, dict) and row.get('title')
        and not _ADULT.search(f"{row['title']} {row.get('description') or ''}")]
    cache_manager.set('free_apis', 'list', apis)
    return apis


def search(query: str) -> List[Dict[str, Any]]:
    """APIs whose name or description holds every word of the query; all of them for an empty one"""
    words = query.lower().split()
    return [api for api in all_apis()
            if all(word in f"{api['title']} {api['description']}".lower() for word in words)]
