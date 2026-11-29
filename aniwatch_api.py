from typing import Any, Dict, Optional
from urllib.parse import urlencode

import requests

from config import api_config
from utils import cache_manager


class AniwatchError(Exception):
    def __init__(self, message: str, status_code: int = 502):
        super().__init__(message)
        self.status_code = status_code


class AniwatchClient:
    def __init__(self) -> None:
        self.base_url = api_config.ANIWATCH_API_BASE_URL.rstrip('/')

    def get(self, path: str, params: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        clean_path = '/' + path.lstrip('/')
        query = urlencode(sorted((params or {}).items()))
        cache_key = f"{clean_path}?{query}"
        cached = cache_manager.get('aniwatch', cache_key, 600)
        if cached is not None:
            return cached

        try:
            response = requests.get(
                f"{self.base_url}{clean_path}",
                params=params,
                timeout=api_config.REQUEST_TIMEOUT,
            )
        except requests.RequestException as exc:
            raise AniwatchError(f'Aniwatch request failed: {exc}') from exc

        try:
            payload = response.json()
        except requests.exceptions.JSONDecodeError:
            payload = {'error': response.text or 'Invalid JSON response'}

        if not response.ok:
            message = payload.get('error') if isinstance(payload, dict) else 'Aniwatch request failed'
            raise AniwatchError(str(message or 'Aniwatch request failed'), response.status_code)

        cache_manager.set('aniwatch', cache_key, payload)
        return payload
