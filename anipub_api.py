"""Small client for AniPub's public anime and episode player API."""
from typing import Any, Dict, List
from urllib.parse import quote

import requests


class AnipubApiError(Exception):
    pass


class AnipubClient:
    def __init__(self, base_url: str = 'https://anipub.org', timeout: int = 10):
        self.base_url = base_url.rstrip('/')
        self.timeout = timeout

    def _get(self, path: str) -> Any:
        try:
            response = requests.get(f'{self.base_url}{path}', timeout=self.timeout)
            response.raise_for_status()
            return response.json()
        except (requests.RequestException, ValueError) as exc:
            raise AnipubApiError(str(exc)) from exc

    def search(self, name: str) -> List[Dict[str, Any]]:
        payload = self._get(f"/api/search/{quote(name, safe='')}")
        return payload if isinstance(payload, list) else []

    def details(self, anime_id: int) -> Dict[str, Any]:
        payload = self._get(f'/v1/api/details/{anime_id}')
        if not isinstance(payload, dict):
            raise AnipubApiError('AniPub returned invalid details')
        return payload
