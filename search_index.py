"""
Elasticsearch search for movies and TV shows, tolerant of typos ("intersteller" finds "Interstellar").

Vercel cannot run Elasticsearch itself, so HomeFlix talks to a hosted cluster (Elastic Cloud, Bonsai...)
over HTTPS. Everything here is optional: without ELASTICSEARCH_URL, or when the cluster does not answer,
search() returns None and the caller uses the database search instead.

Fill the index once with:  python search_index.py --recreate
Each sync (sync_data.py, and the Vercel cron) then sends the titles it added or changed.
"""
import logging
import os
from datetime import datetime
from typing import Any, Dict, Iterable, List, Optional

import requests

logger = logging.getLogger(__name__)

# Suggestions are fetched on each key press: a slow cluster must not hold up the page
SEARCH_TIMEOUT = float(os.getenv('ELASTICSEARCH_TIMEOUT', '2'))
INDEX_TIMEOUT = 60
BULK_CHUNK = 500

_MAPPING = {
    'settings': {
        'analysis': {
            # "Pokémon" and "pokemon" match each other
            'analyzer': {
                'folded': {'type': 'custom', 'tokenizer': 'standard', 'filter': ['lowercase', 'asciifolding']},
            },
        },
    },
    'mappings': {
        # Only these fields are searchable; the rest of the title (poster, overview...) is stored as-is
        # so results come straight from Elasticsearch, without a database query
        'dynamic': False,
        'properties': {
            'type': {'type': 'keyword'},
            'imdb_id': {'type': 'keyword'},
            'title': {'type': 'search_as_you_type', 'analyzer': 'folded'},
            'popularity': {'type': 'float'},
        },
    },
}


def _url() -> str:
    return os.getenv('ELASTICSEARCH_URL', '').rstrip('/')


def _index() -> str:
    return os.getenv('ELASTICSEARCH_INDEX', 'homeflix-titles')


def enabled() -> bool:
    return bool(_url())


def _headers() -> Dict[str, str]:
    headers = {'Content-Type': 'application/json'}
    api_key = os.getenv('ELASTICSEARCH_API_KEY', '')
    if api_key:
        headers['Authorization'] = f'ApiKey {api_key}'
    # Without an API key, a user:password in ELASTICSEARCH_URL (as Bonsai gives it) is used by requests
    return headers


def _request(method: str, path: str, timeout: float, **kwargs) -> requests.Response:
    return requests.request(method, f'{_url()}/{path}', headers=_headers(), timeout=timeout, **kwargs)


def _query(query: str, kind: str) -> Dict[str, Any]:
    return {
        'function_score': {
            'query': {
                'bool': {
                    'filter': [{'term': {'type': kind}}],
                    'should': [
                        # While typing: "breaking b" matches "Breaking Bad"
                        {'multi_match': {
                            'query': query,
                            'type': 'bool_prefix',
                            'fields': ['title', 'title._2gram', 'title._3gram'],
                            'boost': 3,
                        }},
                        # Typos: up to 1 wrong letter in words of 3-5 letters, 2 in longer ones
                        {'match': {'title': {'query': query, 'fuzziness': 'AUTO', 'prefix_length': 1}}},
                        # Exact title wins
                        {'match_phrase': {'title': {'query': query, 'boost': 5}}},
                    ],
                    'minimum_should_match': 1,
                },
            },
            # Among equally good matches, the popular title comes first
            'field_value_factor': {'field': 'popularity', 'modifier': 'log2p', 'missing': 0},
            'boost_mode': 'multiply',
        },
    }


def search(query: str, kind: str, page: int = 1, per_page: int = 15) -> Optional[List[Dict[str, Any]]]:
    """Titles of one kind ('movie' or 'series') matching query, or None when Elasticsearch can't answer"""
    if not enabled() or not query.strip():
        return None
    body = {
        'query': _query(query.strip(), kind),
        'from': max(page - 1, 0) * per_page,
        'size': per_page,
    }
    try:
        response = _request('POST', f'{_index()}/_search', SEARCH_TIMEOUT, json=body)
        response.raise_for_status()
        return [hit['_source'] for hit in response.json()['hits']['hits']]
    except (requests.RequestException, KeyError, ValueError) as exc:
        logger.warning('Elasticsearch search failed, using the database search: %s', exc)
        return None


def ensure_index(recreate: bool = False) -> None:
    if recreate:
        response = _request('DELETE', _index(), INDEX_TIMEOUT)
        if response.status_code not in (200, 404):
            response.raise_for_status()
    elif _request('HEAD', _index(), INDEX_TIMEOUT).status_code == 200:
        return
    _request('PUT', _index(), INDEX_TIMEOUT, json=_MAPPING).raise_for_status()


def index_titles(titles: Iterable[Dict[str, Any]]) -> int:
    """Add or replace titles (the to_dict() of a Movie or TVShow); returns how many were sent"""
    import json

    sent = 0
    lines: List[str] = []

    def flush() -> None:
        if not lines:
            return
        response = _request('POST', '_bulk', INDEX_TIMEOUT, data='\n'.join(lines) + '\n',
                            params={'filter_path': 'errors,items.*.error'})
        response.raise_for_status()
        result = response.json()
        if result.get('errors'):
            failed = [item for item in result.get('items', []) if any('error' in v for v in item.values())]
            logger.error('Elasticsearch refused %d titles, first: %s', len(failed), failed[:1])
        lines.clear()

    for title in titles:
        doc_id = f"{title['type']}:{title['imdb_id']}"
        lines.append(json.dumps({'index': {'_index': _index(), '_id': doc_id}}))
        lines.append(json.dumps(title, default=str))
        sent += 1
        if len(lines) >= BULK_CHUNK * 2:
            flush()
    flush()
    return sent


def _rows(since: Optional[datetime]) -> Iterable[Dict[str, Any]]:
    from database import Movie, TVShow
    from db_service import DatabaseService

    with DatabaseService() as db_service:
        for model in (Movie, TVShow):
            rows = db_service.db.query(model)
            if since is not None:
                rows = rows.filter((model.updated_at >= since) | (model.created_at >= since))
            for row in rows.order_by(model.id).yield_per(BULK_CHUNK):
                yield row.to_dict()


def sync_from_database(since: Optional[datetime] = None, recreate: bool = False) -> int:
    """Send the database's titles (only those changed since `since`, if given) to Elasticsearch"""
    if not enabled():
        return 0
    ensure_index(recreate=recreate)
    count = index_titles(_rows(since))
    _request('POST', f'{_index()}/_refresh', INDEX_TIMEOUT)
    return count


if __name__ == '__main__':
    import argparse

    parser = argparse.ArgumentParser(description='Copy movies and TV shows from the database into Elasticsearch')
    parser.add_argument('--recreate', action='store_true',
                        help='delete the index and build it again (needed after changing the mapping)')
    args = parser.parse_args()
    import config  # noqa: F401  reads ELASTICSEARCH_* from .env
    if not enabled():
        raise SystemExit('Set ELASTICSEARCH_URL (and ELASTICSEARCH_API_KEY if your cluster needs one) first')
    print(f'Indexed {sync_from_database(recreate=args.recreate)} titles into {_index()}')
