from typing import Any, Dict, Optional
from urllib.parse import urlencode

import requests

from config import api_config
from source_health import emnex_breaker
from utils import cache_manager


class EmnexAnimeError(Exception):
    def __init__(self, message: str, status_code: int = 502):
        super().__init__(message)
        self.status_code = status_code


class EmnexAnimeClient:
    def __init__(self) -> None:
        self.base_url = api_config.EMNEX_ANIME_BASE_URL.rstrip('/')

    def get(self, path: str, params: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        if not api_config.EMNEX_ANIME_API_KEY:
            raise EmnexAnimeError('EMNEX_ANIME_API_KEY is not configured', 503)

        clean_path = '/' + path.lstrip('/')
        query = urlencode(sorted((params or {}).items()))
        cache_key = f"{clean_path}?{query}"
        source_request = clean_path.startswith('/api/sources/')
        duration = 600 if source_request else 3600
        cached = cache_manager.get('emnex', cache_key, duration)
        if cached is not None:
            return cached

        # Paused after a quota error or repeated outages (source_health.py): calling now
        # would only spend quota on an answer that fails
        if emnex_breaker.is_paused():
            raise EmnexAnimeError(f'EmnexAnime is paused: {emnex_breaker.reason}', 503)

        try:
            response = requests.get(
                f"{self.base_url}{clean_path}",
                headers={'x-api-key': api_config.EMNEX_ANIME_API_KEY},
                params=params,
                timeout=api_config.REQUEST_TIMEOUT,
            )
        except requests.RequestException as exc:
            emnex_breaker.record_failure(None, exc.__class__.__name__)
            raise EmnexAnimeError(f'EmnexAnime request failed: {exc.__class__.__name__}') from exc

        try:
            payload = response.json()
        except requests.exceptions.JSONDecodeError:
            # e.g. a Cloudflare "502 Bad gateway" HTML page: keep only the status, not the page
            payload = {'error': f'EmnexAnime returned HTTP {response.status_code} without JSON'}

        if not response.ok:
            message = payload.get('error') if isinstance(payload, dict) else 'EmnexAnime request failed'
            emnex_breaker.record_failure(response.status_code, f'HTTP {response.status_code}')
            raise EmnexAnimeError(str(message or 'EmnexAnime request failed'), response.status_code)

        emnex_breaker.record_success()
        cache_manager.set('emnex', cache_key, payload)
        return payload
