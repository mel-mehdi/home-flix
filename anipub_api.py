"""Small client for AniPub's public anime and episode player API."""
import re
from typing import Any, Dict, List, Optional
from urllib.parse import parse_qs, quote, urlsplit

import requests


PLAYER_ORIGIN = 'https://megaplay.buzz'


class AnipubApiError(Exception):
    pass


def synced_player_url(link: str) -> Optional[str]:
    """The MegaPlay player inside an AniPub episode link, or None for any other kind of link.

    AniPub's links are pages holding nothing but this player. Shown directly, it reports its
    playback time to our page (megaplay.buzz/api, "Player Events"), which subtitles need:
      https://www.anipub.org/video/<id>/<sub|dub>
      https://gogoanime.com.by/streaming.php?...&ep=<id>&type=<sub|dub>
    """
    parts = urlsplit(link or '')
    host = (parts.hostname or '').removeprefix('www.')
    episode_id = language = ''
    if host == 'anipub.org':
        match = re.fullmatch(r'/video/(\d+)/(sub|dub)/?', parts.path)
        if match:
            episode_id, language = match.groups()
    elif host == 'gogoanime.com.by' and parts.path == '/streaming.php':
        query = parse_qs(parts.query)
        episode_id = query.get('ep', [''])[0]
        language = query.get('type', [''])[0]
    if not re.fullmatch(r'[0-9]+', episode_id) or language not in ('sub', 'dub'):
        return None
    return f'{PLAYER_ORIGIN}/stream/s-2/{episode_id}/{language}'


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
