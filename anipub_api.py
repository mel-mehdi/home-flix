"""Small client for AniPub's public anime and episode player API."""
import re
import unicodedata
from datetime import date
from typing import Any, Dict, List, Optional
from urllib.parse import parse_qs, quote, urlsplit

import requests

from utils import cache_manager

PLAYER_ORIGIN = 'https://megaplay.buzz'


class AnipubApiError(Exception):
    pass


def synced_player_url(link: str) -> Optional[str]:
    """The MegaPlay player inside an AniPub episode link, or None for any other kind of link.

    AniPub's links are pages holding nothing but this player. Shown directly, it reports its
    playback time to our page (megaplay.buzz/api, "Player Events"), which subtitles need:
      https://www.anipub.org/video/<id>/<sub|dub>
      https://anipub.org/play/<MyAnimeList id>/<episode>/<sub|dub>
      https://gogoanime.com.by/streaming.php?...&ep=<id>&type=<sub|dub>
    """
    parts = urlsplit(link or '')
    host = (parts.hostname or '').removeprefix('www.')
    episode_id = language = ''
    if host == 'anipub.org':
        match = re.fullmatch(r'/video/([0-9]+)/(sub|dub)/?', parts.path.lower())  # also written /Video/
        if match:
            episode_id, language = match.groups()
        match = re.fullmatch(r'/play/([0-9]+)/([0-9]+)/(sub|dub)/?', parts.path.lower())
        if match:
            return f'{PLAYER_ORIGIN}/stream/mal/' + '/'.join(match.groups())
    elif host == 'gogoanime.com.by' and parts.path == '/streaming.php':
        query = parse_qs(parts.query)
        episode_id = query.get('ep', [''])[0]
        language = query.get('type', [''])[0]
    if not re.fullmatch(r'[0-9]+', episode_id) or language not in ('sub', 'dub'):
        return None
    return f'{PLAYER_ORIGIN}/stream/s-2/{episode_id}/{language}'


# ---- Which entry is which season ------------------------------------------------------
# AniPub lists each season as its own anime, named in many ways ("Attack on Titan Season 2",
# "Jujutsu Kaisen 2nd Season", "Demon Slayer: Entertainment District Arc"), among films and
# specials with nearly the same name. The name says which to look at first; the date it
# started airing says whether it is the one.

_MONTHS = ('jan', 'feb', 'mar', 'apr', 'may', 'jun', 'jul', 'aug', 'sep', 'oct', 'nov', 'dec')


def first_aired(aired: Any) -> Optional[date]:
    """The start of AniPub's 'Aired' text: "Apr 1, 2017 to Jun 17, 2017" """
    match = re.match(r'\s*([A-Za-z]{3})[a-z]*\.? (\d{1,2}), (\d{4})', str(aired or ''))
    if not match or match.group(1).lower() not in _MONTHS:
        return None
    try:
        return date(int(match.group(3)), _MONTHS.index(match.group(1).lower()) + 1, int(match.group(2)))
    except ValueError:
        return None


def _title_words(title: str) -> frozenset:
    text = unicodedata.normalize('NFKD', title or '').encode('ascii', 'ignore').decode().lower().replace("'", '')
    text = re.sub(r'\b(\d+)(?:st|nd|rd|th) season\b', r'season \1', text)
    return frozenset(re.findall(r'[a-z0-9]+', text)) - {'the', 'tv'}


def title_likeness(name: str, titles: List[str]) -> float:
    """How much of the words a name shares with the closest of `titles`: 0 to 1 (same words)"""
    words = _title_words(name)
    scores = [len(words & other) / len(words | other) for other in map(_title_words, titles) if words | other]
    return max(scores, default=0.0)


class AnipubClient:
    def __init__(self, base_url: str = 'https://anipub.org', timeout: int = 10):
        self.base_url = base_url.rstrip('/')
        self.timeout = timeout

    def _get(self, path: str, keep: int = 0) -> Any:
        """keep: seconds to remember the answer. AniPub refuses (429) after a few quick requests."""
        key = f'{self.base_url}{path}'
        cached = cache_manager.get('anipub', key, keep) if keep else None
        if cached is not None:
            return cached
        payload = self._fetch(path)
        if keep:
            cache_manager.set('anipub', key, payload)
        return payload

    def _fetch(self, path: str) -> Any:
        try:
            response = requests.get(f'{self.base_url}{path}', timeout=self.timeout)
            response.raise_for_status()
            return response.json()
        except (requests.RequestException, ValueError) as exc:
            raise AnipubApiError(str(exc)) from exc

    def search(self, name: str) -> List[Dict[str, Any]]:
        payload = self._get(f"/api/search/{quote(name, safe='')}", keep=6 * 3600)
        return payload if isinstance(payload, list) else []

    def details(self, anime_id: int) -> Dict[str, Any]:
        """The episodes: {'local': {'link': episode 1, 'ep': [the others]}}"""
        payload = self._get(f'/v1/api/details/{anime_id}', keep=1800)
        if not isinstance(payload, dict):
            raise AnipubApiError('AniPub returned invalid details')
        return payload

    def aired(self, anime_id: int) -> Optional[date]:
        """The day this entry started airing, None when AniPub doesn't say"""
        payload = self._get(f'/anime/api/details/{anime_id}', keep=24 * 3600)
        local = payload.get('local') if isinstance(payload, dict) else None
        return first_aired(local.get('Aired')) if isinstance(local, dict) else None
