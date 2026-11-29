"""Health of the player's video sources (the embed sites and EmnexAnime).

Each check asks a source for the page the player would load and sorts the answer into:
  up       - answered and can be shown in a frame
  missing  - answered 404/410: the site doesn't have this title
  refused  - answered, but refuses to be shown in a frame (X-Frame-Options / CSP)
  down     - no answer in time, connection error, or a 5xx error

What a check cannot tell: many sites answer 200 even for a title they don't have, so "up"
means the site works, not that this video plays. The player still learns that from real
playback and from the viewer's "not working?" button.

Results are kept in memory (per server process): a site that is down or refuses frames
for SITE_TTL, any other answer for URL_TTL. A down site is checked again sooner, so it
comes back quickly once it recovers.
"""
import time
from concurrent.futures import ThreadPoolExecutor
from typing import Callable, Dict, Iterable, Optional
from urllib.parse import urlparse

import requests

from utils import cache_manager

URL_TTL = 600       # seconds an "up" or "missing" answer is reused
SITE_TTL = 180      # seconds a "down" or "refused" site is skipped before being checked again
CHECK_TIMEOUT = 5   # seconds per check
MAX_WORKERS = 8

# Some sites send bots a 403 page; a browser-like agent gets the page the player gets
_HEADERS = {
    'User-Agent': ('Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 '
                   '(KHTML, like Gecko) Chrome/131.0 Safari/537.36'),
    'Accept': 'text/html,application/xhtml+xml',
}
_URL_CACHE = 'source_health_url'
_SITE_CACHE = 'source_health_site'


def allows_framing(headers: Dict[str, str]) -> bool:
    """True when response headers let the page be shown in a frame on another site.

    Checks X-Frame-Options and Content-Security-Policy frame-ancestors.
    """
    headers = {k.lower(): v for k, v in headers.items()}
    xfo = (headers.get('x-frame-options') or '').lower()
    if 'deny' in xfo or 'sameorigin' in xfo:
        return False
    csp = headers.get('content-security-policy') or ''
    for directive in (d.strip() for d in csp.split(';')):
        if directive.startswith('frame-ancestors'):
            values = directive.split()[1:]
            return any(v == '*' or 'self' in v for v in values)
    return True


def _result(state: str, status: Optional[int] = None, ms: Optional[int] = None, note: str = '') -> dict:
    return {'state': state, 'status': status, 'ms': ms, 'note': note, 'checked_at': int(time.time())}


def check_url(url: str) -> dict:
    """Check one embed URL (cached). See the module docstring for the states."""
    host = urlparse(url).hostname or url
    site = cache_manager.get(_SITE_CACHE, host, SITE_TTL)
    if site is not None:
        return site
    cached = cache_manager.get(_URL_CACHE, url, URL_TTL)
    if cached is not None:
        return cached

    started = time.monotonic()
    try:
        resp = requests.get(url, headers=_HEADERS, allow_redirects=True, timeout=CHECK_TIMEOUT, stream=True)
        resp.close()  # headers are enough; don't download the page
    except requests.Timeout:
        result = _result('down', note=f'no answer within {CHECK_TIMEOUT}s')
    except requests.RequestException as exc:
        result = _result('down', note=exc.__class__.__name__)
    else:
        ms = int((time.monotonic() - started) * 1000)
        if resp.status_code >= 500:
            result = _result('down', resp.status_code, ms, f'HTTP {resp.status_code}')
        elif not allows_framing(dict(resp.headers)):
            result = _result('refused', resp.status_code, ms, 'refuses to be shown in a frame')
        elif resp.status_code in (404, 410):
            result = _result('missing', resp.status_code, ms, 'title not on this site')
        else:
            # 403/429 are often bot protection that a real browser passes, so not "down"
            note = 'blocks automated checks' if resp.status_code in (403, 429) else ''
            result = _result('up', resp.status_code, ms, note)

    if result['state'] in ('down', 'refused'):
        cache_manager.set(_SITE_CACHE, host, result)
    else:
        cache_manager.set(_URL_CACHE, url, result)
    return result


def check_many(urls: Iterable[str], extra: Optional[Dict[str, Callable[[], dict]]] = None) -> Dict[str, dict]:
    """Check several URLs at once. `extra` maps a URL to its own check (e.g. EmnexAnime)."""
    checks = {url: (lambda u=url: check_url(u)) for url in dict.fromkeys(urls)}
    checks.update(extra or {})
    if not checks:
        return {}
    with ThreadPoolExecutor(max_workers=min(MAX_WORKERS, len(checks))) as pool:
        futures = {url: pool.submit(fn) for url, fn in checks.items()}
        return {url: future.result() for url, future in futures.items()}


def known_sites() -> Dict[str, dict]:
    """Every site result still remembered (for the /api/sources/health overview)"""
    now = time.time()
    sites = {}
    for name, ttl in ((_URL_CACHE, URL_TTL), (_SITE_CACHE, SITE_TTL)):
        for key, (value, stored_at) in list(cache_manager.get_cache(name).items()):
            if now - stored_at < ttl:
                host = urlparse(key).hostname or key
                sites[host] = value
    return sites


# ---- EmnexAnime ---------------------------------------------------------------------
# EmnexAnime counts every API call against a monthly quota (1,000 on the free plan), so it
# is never probed. Its own answers are used instead: a 429 (quota or rate limit) pauses it
# for QUOTA_PAUSE; FAILURE_LIMIT failures in a row (5xx, timeouts) pause it for FAILURE_PAUSE.
QUOTA_PAUSE = 3600
FAILURE_PAUSE = 300
FAILURE_LIMIT = 3


class ProviderBreaker:
    """Circuit breaker for one provider, fed by the provider client's own calls"""

    def __init__(self, name: str):
        self.name = name
        self.failures = 0
        self.paused_until = 0.0
        self.reason = ''

    def record_success(self) -> None:
        self.failures = 0
        if self.paused_until and time.time() >= self.paused_until:
            self.paused_until, self.reason = 0.0, ''

    def record_failure(self, status_code: Optional[int], message: str) -> None:
        if status_code == 429:
            self._pause(QUOTA_PAUSE, f'quota or rate limit reached ({message})')
            return
        if status_code is not None and status_code < 500:
            return  # 401/403/404: a request problem, not an outage
        self.failures += 1
        if self.failures >= FAILURE_LIMIT:
            self._pause(FAILURE_PAUSE, f'{self.failures} failures in a row ({message})')

    def _pause(self, seconds: int, reason: str) -> None:
        self.paused_until = time.time() + seconds
        self.reason = reason

    def is_paused(self) -> bool:
        return time.time() < self.paused_until

    def status(self) -> dict:
        if self.is_paused():
            return _result('down', note=f'paused for {int(self.paused_until - time.time())}s: {self.reason}')
        return _result('up', note=f'{self.failures} recent failure(s)' if self.failures else '')


emnex_breaker = ProviderBreaker('EmnexAnime')
