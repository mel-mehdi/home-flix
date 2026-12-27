from flask import Flask, render_template, request, Response, send_file, send_from_directory, abort, redirect, jsonify, session, g, has_request_context
import requests
import hmac
import io
import logging
import os
import re
import sys
import threading
import time
from datetime import date, datetime, timedelta, timezone

# Windows consoles default to cp1252, which can't print the emoji in our status messages
if hasattr(sys.stdout, 'reconfigure'):
    sys.stdout.reconfigure(encoding='utf-8', errors='replace')

from database import init_db, tmdb_poster_url, tmdb_backdrop_url
from db_service import DatabaseService
from config import api_config, cache_config, server_config, pagination_config, get_embed_sources
from utils import cache_manager, make_api_request, measure_time, normalize_title, title_similarity
from anime_catalog import AnimeCatalog
import anime_browse
from emnex_api import EmnexAnimeClient, EmnexAnimeError
from anipub_api import PLAYER_ORIGIN, AnipubClient, AnipubApiError, synced_player_url, title_likeness
from anime_metadata import AnimeMetadataClient, AnimeMetadataError
import source_health
import arabic_subtitles
import free_apis
import tvmaze_api
from football_providers import FootballProviderError, collect_sources
from football_streaming import StreamValidationError, stream_admin, streaming_registry, viewer_country
from football_service import (
    football_fixtures_service,
    match_availability_service,
    live_score_service,
    sports_provider_registry,
    video_provider_service,
)
from functools import lru_cache, wraps
from typing import List, Dict, Any, Optional
from urllib.parse import urlparse, quote, unquote, urlencode

# Configure logging
logging.basicConfig(
    level=logging.WARNING,
    format='%(levelname)s: %(message)s'
)
logger = logging.getLogger(__name__)

# Stylesheets and scripts live in public/: on Vercel its CDN serves that folder directly,
# so they never start the Python function. Locally Flask serves the same files.
app = Flask(__name__, static_folder=server_config.STATIC_FOLDER, static_url_path='/static')
# Disable Flask's default request logging
log = logging.getLogger('werkzeug')
log.setLevel(logging.ERROR)

# Login cookie: lasts 30 days, unreadable by scripts, not sent by other sites' forms
app.secret_key = server_config.SECRET_KEY or os.urandom(32)
app.config.update(
    SESSION_COOKIE_HTTPONLY=True,
    SESSION_COOKIE_SAMESITE='Lax',
    PERMANENT_SESSION_LIFETIME=timedelta(days=30),
    # Scripts carry ?v= (inject_asset_version), so browsers may keep them for a day
    SEND_FILE_MAX_AGE_DEFAULT=86400,
)

# The sign-in and sign-up pages need their stylesheets before anyone is signed in
_PUBLIC_PATHS = ('/login', '/signup', '/css/', '/static/', '/favicon.ico')
_USERNAME_PATTERN = re.compile(r'^[A-Za-z0-9_.-]{3,30}$')
_MIN_PASSWORD_LENGTH = 8
_LOGIN_MAX_FAILURES = 10
_LOGIN_WINDOW_SECONDS = 15 * 60
_login_failures: Dict[str, List[float]] = {}
_login_lock = threading.Lock()


def _client_ip() -> str:
    # Vercel sets X-Real-IP itself; there a visitor could send a fake Cf-Connecting-IP
    if os.getenv('VERCEL'):
        return request.headers.get('X-Real-IP') or request.remote_addr or 'unknown'
    # Behind a tunnel every request comes from the tunnel program; its header holds the visitor.
    # ngrok appends the visitor to X-Forwarded-For, so the last entry is the one a visitor can't fake.
    forwarded = request.headers.get('X-Forwarded-For', '').split(',')[-1].strip()
    return request.headers.get('Cf-Connecting-IP') or forwarded or request.remote_addr or 'unknown'


def _via_tunnel() -> bool:
    """True for visits through a tunnel or proxy; visits from this PC or the home network have neither header"""
    return bool(request.headers.get('Cf-Connecting-IP') or request.headers.get('X-Forwarded-For'))


def _safe_next(target: Optional[str]) -> str:
    """Only send people back to a page on this site after signing in"""
    if target and target.startswith('/') and not target.startswith('//') and '\\' not in target:
        return target
    return '/'


def _user_db() -> DatabaseService:
    """Database access for the signed-in user's My List, history and watched marks"""
    return DatabaseService(user_id=g.get('user_id') if has_request_context() else None)


def _admin_usernames():
    return {name.strip().lower() for name in server_config.ADMIN_USERNAMES.split(',') if name.strip()}


def admin_required(view):
    """Only usernames listed in ADMIN_USERNAMES; JSON writes only (a cross-site form can't send JSON)."""
    @wraps(view)
    def wrapper(*args, **kwargs):
        if not g.get('is_admin'):
            return jsonify({'error': 'admin only'}), 403
        if request.method in ('POST', 'PATCH', 'PUT') and not request.is_json:
            return jsonify({'error': 'send JSON'}), 415
        return view(*args, **kwargs)
    return wrapper


@app.before_request
def require_login():
    if request.path.startswith(_PUBLIC_PATHS) or request.path == _CRON_SYNC_PATH:
        return None
    user_id = session.get('user_id')
    if user_id:
        with DatabaseService() as db_service:
            user = db_service.get_user(user_id)
        if user:
            g.user_id, g.username = user.id, user.username
            g.is_admin = user.username.lower() in _admin_usernames()
            return None
        session.clear()  # the account was deleted
    if request.method == 'GET' and not request.path.startswith('/api/'):
        return redirect(f"/login?next={quote(request.full_path.rstrip('?'), safe='/')}")
    return jsonify({'error': 'sign in required'}), 401


@app.context_processor
def inject_current_user():
    return {'current_username': g.get('username')}


def _too_many_failures(ip: str, now: float) -> bool:
    with _login_lock:
        # Forget old failures so the table can't grow without end
        for key in [k for k, times in _login_failures.items() if now - times[-1] > _LOGIN_WINDOW_SECONDS]:
            del _login_failures[key]
        recent = [t for t in _login_failures.get(ip, []) if now - t < _LOGIN_WINDOW_SECONDS]
        return len(recent) >= _LOGIN_MAX_FAILURES


def _record_failure(ip: str, now: float) -> None:
    with _login_lock:
        _login_failures.setdefault(ip, []).append(now)


def _sign_in(user) -> None:
    session.clear()
    session.permanent = True
    session['user_id'] = user.id


@app.route('/login', methods=['GET', 'POST'])
def login():
    next_url = _safe_next(request.values.get('next'))
    if session.get('user_id'):
        return redirect(next_url)

    username = request.form.get('username', '').strip()
    error, status = None, 200
    if request.method == 'POST':
        ip, now = _client_ip(), time.time()
        if _too_many_failures(ip, now):
            error, status = 'Too many wrong tries. Try again in 15 minutes.', 429
        else:
            with DatabaseService() as db_service:
                user = db_service.check_password(username, request.form.get('password', ''))
            if user:
                _login_failures.pop(ip, None)
                _sign_in(user)
                return redirect(next_url)
            _record_failure(ip, now)
            error, status = 'Wrong username or password.', 401
    return render_template('login.html', mode='login', error=error, next_url=next_url,
                           username=username, needs_invite=False), status


@app.route('/signup', methods=['GET', 'POST'])
def signup():
    """Create an account. Through a tunnel this needs the invite code (HOMEFLIX_PASSWORD in .env);
    without one set, accounts can only be made from this PC or the home network."""
    next_url = _safe_next(request.values.get('next'))
    if session.get('user_id'):
        return redirect(next_url)
    if not server_config.PASSWORD and _via_tunnel():
        return Response('New accounts can only be made from the PC running HOME FLIX until '
                        'HOMEFLIX_PASSWORD is set in .env.', status=403, mimetype='text/plain')

    username = request.form.get('username', '').strip()
    error, status = None, 200
    if request.method == 'POST':
        ip, now = _client_ip(), time.time()
        password = request.form.get('password', '')
        if _too_many_failures(ip, now):
            error, status = 'Too many wrong tries. Try again in 15 minutes.', 429
        elif server_config.PASSWORD and not hmac.compare_digest(
                request.form.get('invite', '').encode(), server_config.PASSWORD.encode()):
            _record_failure(ip, now)
            error, status = 'Wrong invite code.', 401
        elif not _USERNAME_PATTERN.match(username):
            error, status = 'Username: 3 to 30 letters, numbers, dots, dashes or underscores.', 400
        elif len(password) < _MIN_PASSWORD_LENGTH:
            error, status = f'Password: at least {_MIN_PASSWORD_LENGTH} characters.', 400
        elif password != request.form.get('confirm', ''):
            error, status = "The two passwords don't match.", 400
        else:
            with DatabaseService() as db_service:
                user = db_service.create_user(username, password)
            if user:
                _sign_in(user)
                return redirect(next_url)
            error, status = 'That username is taken.', 409
    return render_template('login.html', mode='signup', error=error, next_url=next_url,
                           username=username, needs_invite=bool(server_config.PASSWORD)), status


@app.route('/logout', methods=['POST'])
def logout():
    session.clear()
    return redirect('/login')

@app.context_processor
def inject_asset_version():
    """Cache-busting value for stylesheet and script links (?v={{ asset_version }}).

    Browsers keep /css/ and /static/ files for a day (vercel.json, serve_css), so the
    value must change whenever a file does: on Vercel each deployment has its own id;
    locally the newest file's modification time changes on every edit.
    """
    deployment = os.getenv('VERCEL_DEPLOYMENT_ID') or os.getenv('VERCEL_GIT_COMMIT_SHA')
    if deployment:
        return {'asset_version': deployment[-12:]}
    version = 0
    for folder in (server_config.CSS_FOLDER, os.path.join(server_config.STATIC_FOLDER, 'js')):
        path = os.path.join(app.root_path, folder)
        try:
            version = max([version] + [int(os.path.getmtime(os.path.join(path, name))) for name in os.listdir(path)])
        except OSError:
            pass
    return {'asset_version': version}

def _check_tmdb_token():
    """Warn at startup when TMDB rejects the token: seasons, episodes, cast and trailers all depend on it"""
    try:
        response = requests.get(
            f"{api_config.TMDB_BASE_URL}/authentication",
            headers={'Authorization': f'Bearer {api_config.TMDB_ACCESS_TOKEN}'},
            timeout=api_config.REQUEST_TIMEOUT
        )
        if response.status_code == 401:
            logger.warning(
                "TMDB rejected TMDB_ACCESS_TOKEN (401 Invalid API key): seasons, episodes, cast and trailers "
                "won't load. Put your TMDB 'API Read Access Token' in .env and restart."
            )
    except requests.RequestException as e:
        logger.warning(f"Couldn't reach TMDB to check TMDB_ACCESS_TOKEN: {e}")


if not api_config.TMDB_ACCESS_TOKEN:
    logger.warning(
        "TMDB_ACCESS_TOKEN is not set: posters, details and trailers won't load. "
        "Copy .env.example to .env and put your TMDB read access token in it."
    )
else:
    # In the background so a slow or offline TMDB doesn't delay startup
    threading.Thread(target=_check_tmdb_token, daemon=True).start()

if not api_config.EMNEX_ANIME_API_KEY:
    logger.warning(
        "EMNEX_ANIME_API_KEY is not set: EmnexAnime metadata and streaming routes "
        "will return 503 until it is configured."
    )

# Initialize database on startup
init_db()


def _sync_loop():
    """Catalogue sync for one-container hosts (Back4app), instead of the homeflix-sync container.

    Only the newest pages: the full 500-page sync is too heavy for a 256 MB container and
    would keep a free Neon database awake. New titles always appear on the first pages.
    """
    import sync_data
    pages = int(os.getenv('SYNC_PAGES', '10'))
    interval = float(os.getenv('SYNC_INTERVAL_HOURS', '6')) * 3600
    while True:
        try:
            sync_data.sync_all_data(movie_pages=pages, tv_pages=pages, trending_pages=1)
        except Exception as e:
            logger.error(f"Catalogue sync failed: {e}")
        time.sleep(interval)


if os.getenv('SYNC_IN_APP', '').lower() in ('1', 'true', 'yes'):
    threading.Thread(target=_sync_loop, daemon=True, name='catalogue-sync').start()


# Vercel can't keep a background thread: its cron job (vercel.json) calls this once a day
_CRON_SYNC_PATH = '/api/cron/sync'


@app.route(_CRON_SYNC_PATH)
def cron_sync():
    """Run one small catalogue sync. Vercel sends CRON_SECRET; anyone else is refused."""
    secret = os.getenv('CRON_SECRET', '')
    sent = request.headers.get('Authorization', '')
    if not secret or not hmac.compare_digest(sent.encode(), f'Bearer {secret}'.encode()):
        return jsonify({'error': 'not allowed'}), 401
    import sync_data
    pages = int(os.getenv('SYNC_PAGES', '3'))
    sync_data.sync_all_data(movie_pages=pages, tv_pages=pages, trending_pages=1)
    return jsonify({'synced_pages': pages})

# Register monitoring routes
try:
    from monitoring import register_monitoring_routes
    register_monitoring_routes(app)
    logger.info("Monitoring endpoints registered: /health, /metrics, /cache/clear")
except ImportError:
    logger.warning("Monitoring module not available - health check endpoints disabled")

@lru_cache(maxsize=1000)
def get_cached_tmdb_data(url: str, params_str: str = "") -> Dict[str, Any]:
    """
    Get data from cache or fetch from TMDB with LRU cache decorator
    
    Args:
        url: TMDB API endpoint URL
        params_str: Stringified params for cache key
        
    Returns:
        JSON response as dictionary
    """
    cache_key = f"{url}_{params_str}"
    
    # Try to get from timed cache first
    cached_data = cache_manager.get('tmdb', cache_key, cache_config.TMDB_DATA)
    if cached_data is not None:
        return cached_data
    
    # Fetch from API
    headers = {'Authorization': f'Bearer {api_config.TMDB_ACCESS_TOKEN}'}
    # Parse params_str safely (it's always from str(dict) in this codebase)
    import json
    try:
        params = json.loads(params_str.replace("'", '"')) if params_str else None
    except (json.JSONDecodeError, ValueError):
        params = None
    
    try:
        data = make_api_request(url, headers=headers, params=params)
        cache_manager.set('tmdb', cache_key, data)
        return data
    except Exception as e:
        logger.error(f"Error fetching TMDB data from {url}: {e}")
        return {}

def _populate_image_cache(items: List[Dict[str, Any]], media_type: str):
    """
    Populate poster and backdrop cache from database results
    Optimized to reduce database queries
    
    Args:
        items: List of movie/TV show dictionaries
        media_type: 'movie', 'tv', or 'mixed'
    """
    if not items:
        return

    # The paths come from the image URLs the items already carry. Looking each title up
    # again cost one database round trip per card (about 80 on the home page), which on
    # Vercel with a remote Postgres made every page take seconds.
    images = (('posters', 'poster_url', api_config.TMDB_IMAGE_BASE_URL),
              ('backdrops', 'backdrop_url', api_config.TMDB_BACKDROP_BASE_URL))
    for item in items:
        tmdb_id = item.get('tmdb_id')
        if not tmdb_id:
            continue

        # For mixed types (My List), determine type from item
        current_type = media_type
        if media_type == 'mixed':
            current_type = 'movie' if item.get('type') == 'movie' else 'tv'

        for cache_name, field, base_url in images:
            url = item.get(field) or ''
            if url.startswith(base_url):
                cache_manager.set(cache_name, f"{current_type}_{tmdb_id}", url[len(base_url):])


@lru_cache(maxsize=1)
def _embed_hosts() -> frozenset:
    """Hosts of our own embed sources: the only ones the health checks may contact"""
    urls = (get_embed_sources('movie', '0') + get_embed_sources('tv', '0')
            + get_embed_sources('episode', '0', 1, 1))
    return frozenset(urlparse(u).hostname for u in urls)


def _is_embed_url(url: str) -> bool:
    parsed = urlparse(url)
    return parsed.scheme == 'https' and parsed.hostname in _embed_hosts()


def _is_own_anime_player(url: str) -> bool:
    """Source 1 for anime: /watch/emnex/... on this site (absolute or relative)"""
    parsed = urlparse(url)
    same_site = not parsed.netloc or parsed.netloc == request.host
    return same_site and parsed.path.startswith(('/watch/emnex/', '/watch/anipub/'))


@app.route('/api/sources/health', methods=['GET', 'POST'])
def api_sources_health():
    """Health of the player's sources (see source_health.py for the states).

    POST {"urls": [...]}: checks the player's sources for one title, in parallel and cached;
    returns {"results": {url: {state, status, ms, note, checked_at}}}. Only our own embed
    sites and HomeFlix's anime player are accepted, so this can't fetch arbitrary URLs.
    GET: what is known right now about every site, without checking anything.
    """
    if request.method == 'GET':
        return jsonify({'sites': source_health.known_sites(),
                        'emnexanime': source_health.emnex_breaker.status()})

    urls = (request.get_json(silent=True) or {}).get('urls')
    if not isinstance(urls, list) or not urls or len(urls) > 20 or not all(isinstance(u, str) for u in urls):
        return jsonify({'error': 'send {"urls": [...]} with 1 to 20 source URLs'}), 400
    embed_urls = [u for u in urls if _is_embed_url(u)]
    own = {}
    for u in urls:
        if not _is_own_anime_player(u):
            continue
        if urlparse(u).path.startswith('/watch/anipub/'):
            own[u] = lambda: {'state': 'up', 'note': 'AniPub own route'}
        else:
            own[u] = source_health.emnex_breaker.status
    results = source_health.check_many(embed_urls, own)
    for url in urls:
        results.setdefault(url, {'state': 'unknown', 'note': 'not a known source'})
    return jsonify({'results': results})


@app.route('/embed_check', methods=['POST'])
def embed_check():
    """Older single-source check: { "url": "https://..." } -> { url, allows, status_code, state }.

    The player now uses /api/sources/health; this stays for anything still calling it.
    """
    url = (request.get_json(silent=True) or {}).get('url')
    if not url:
        return jsonify({'error': 'missing url'}), 400
    if not _is_embed_url(url):
        return jsonify({'error': 'url is not a known embed source'}), 400
    result = source_health.check_url(url)
    return jsonify({'url': url, 'allows': result['state'] != 'refused',
                    'status_code': result.get('status'), 'state': result['state']})

@app.route('/favicon.ico')
def favicon():
    """Handle favicon requests"""
    return '', 204

@app.route('/')
@measure_time
def index():
    """Display all movies and series - optimized with caching"""
    movie_page = request.args.get('movie_page', 1, type=int)
    series_page = request.args.get('series_page', 1, type=int)
    try:
        # Use database instead of API calls
        with _user_db() as db_service:
            movies = db_service.get_latest_movies(movie_page, pagination_config.DEFAULT_PER_PAGE)
            series = db_service.get_latest_tvshows(series_page, pagination_config.DEFAULT_PER_PAGE)
            trending_movies = db_service.get_trending_movies(pagination_config.TRENDING_LIMIT)
            trending_series = db_service.get_trending_tvshows(pagination_config.TRENDING_LIMIT)
            my_list = db_service.get_my_list()
            continue_watching = db_service.get_continue_watching(limit=10)  # Get continue watching
        
        # Populate image caches from database results
        _populate_image_cache(movies, 'movie')
        _populate_image_cache(series, 'tv')
        _populate_image_cache(trending_movies, 'movie')
        _populate_image_cache(trending_series, 'tv')
        if my_list:
            _populate_image_cache(my_list, 'mixed')
        if continue_watching:
            _populate_image_cache(continue_watching, 'mixed')
        
        # Get backdrop URLs for hero section from trending movies
        backdrop_urls = []
        for movie in trending_movies:
            backdrop_url = movie.get('backdrop_url')
            if backdrop_url:
                backdrop_urls.append(backdrop_url)
        
        # If not enough backdrops, add from movies
        if len(backdrop_urls) < 5:
            for movie in movies:
                if len(backdrop_urls) >= 10:
                    break
                backdrop_url = movie.get('backdrop_url')
                if backdrop_url:
                    backdrop_urls.append(backdrop_url)
        
        return render_template('index.html', movies=movies, series=series, 
                             trending_movies=trending_movies, trending_series=trending_series, 
                             movie_page=movie_page, series_page=series_page, 
                             backdrop_urls=backdrop_urls, my_list=my_list,
                             continue_watching=continue_watching,
                             trending_limit=pagination_config.TRENDING_LIMIT)
    except Exception as e:
        logger.error(f"Error in index: {e}")
        return f"Error accessing data: {e}", 500

def _search_result_title(result):
    return result.get('title') or result.get('name') or result.get('original_name') or ''


def _merge_search_results(preferred, additional):
    merged = []
    seen = set()
    for result in [*preferred, *additional]:
        imdb_id = result.get('imdb_id')
        title = ' '.join(str(_search_result_title(result)).casefold().split())
        date = result.get('release_date') or result.get('first_air_date') or ''
        key = ('id', imdb_id) if imdb_id else ('title', title, date)
        if key not in seen:
            seen.add(key)
            merged.append(result)
    return merged


def _typo_corrected_query(query: str, local_results: List[Dict[str, Any]]) -> str:
    """Return the closest local title when the query is a misspelling, else the query."""
    normalized = normalize_title(query)
    for item in local_results:
        title = normalize_title(item.get('title') or '')
        if title and (title == normalized or title.startswith(normalized) or normalized in title):
            return query  # valid prefix/substring, not a typo
    if local_results:
        corrected = local_results[0].get('title')
        if corrected:
            return corrected
    return query


@app.route('/search')
@measure_time
def search():
    """Display search results for movies and series"""
    query = request.args.get('q', '').strip()
    page = max(1, request.args.get('page', 1, type=int) or 1)
    
    if not query or len(query) < 2:
        return redirect('/')
    
    try:
        local_page_size = 50
        external_page_size = 20
        # Search database for movies and series
        with _user_db() as db_service:
            local_movies = db_service.search_movies(query, page=page, per_page=local_page_size)
            local_series = db_service.search_tvshows(query, page=page, per_page=local_page_size)

        # Include external results even when a local exact match exists; sequels and
        # other related titles may not be present in the local catalog.
        # If the query looks like a typo (local fuzzy hit that is not a prefix/substring
        # of what was typed), ask TMDB once with the corrected title instead of the typo.
        movie_query = _typo_corrected_query(query, local_movies)
        series_query = _typo_corrected_query(query, local_series)
        external_movies = search_tmdb_movies(movie_query, page=page, limit=external_page_size)
        external_series = search_tmdb_series(series_query, page=page, limit=external_page_size)
        movies = _merge_search_results(external_movies, local_movies)
        series = _merge_search_results(external_series, local_series)
        has_next = any((
            len(local_movies) == local_page_size,
            len(local_series) == local_page_size,
            len(external_movies) == external_page_size,
            len(external_series) == external_page_size,
        ))
        
        # Populate image caches
        _populate_image_cache(movies, 'movie')
        _populate_image_cache(series, 'tv')
        
        return render_template('search_results.html', 
                             query=query,
                             page=page,
                             has_next=has_next,
                             movies=movies, 
                             series=series)
    except Exception as e:
        logger.error(f"Error in search: {e}")
        return f"Error performing search: {e}", 500

@app.route('/top')
@measure_time
def top_rated():
    """Top movies or TV shows ranked with IMDb's weighted-rating formula"""
    kind = 'series' if request.args.get('type') == 'tv' else 'movie'
    try:
        # Ratings only change when sync_data.py runs, so an hour-old ranking is fine
        cache_key = f"{kind}-{pagination_config.TOP_LIST_SIZE}"
        titles = cache_manager.get('top', cache_key, cache_config.TMDB_DATA)
        if titles is None:
            with _user_db() as db_service:
                titles = db_service.get_top_rated(kind, limit=pagination_config.TOP_LIST_SIZE)
            cache_manager.set('top', cache_key, titles)
        return render_template('top.html', titles=titles, kind=kind,
                               list_size=pagination_config.TOP_LIST_SIZE)
    except Exception as e:
        logger.error(f"Error in top_rated: {e}")
        return f"Error loading the top list: {e}", 500


_FREE_APIS_PER_PAGE = 48


@app.route('/apis')
@measure_time
def free_api_list():
    """Searchable list of free public APIs (freepublicapis.com)"""
    query = request.args.get('q', '').strip()[:100]
    try:
        apis = free_apis.search(query)
    except free_apis.FreeApisError as exc:
        logger.warning("%s", exc)
        return render_template('free_apis.html', apis=None, query=query), 502
    pages = max(1, -(-len(apis) // _FREE_APIS_PER_PAGE))
    page = min(max(1, request.args.get('page', 1, type=int)), pages)
    start = (page - 1) * _FREE_APIS_PER_PAGE
    return render_template('free_apis.html', apis=apis[start:start + _FREE_APIS_PER_PAGE],
                           total=len(apis), query=query, page=page, pages=pages)


def _long_date(day: date) -> str:
    return f"{day.day} {day:%B %Y}"


def _tmdb_next_episode(details: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """The next episode TMDB announces, for the details page; None when it has no upcoming one"""
    episode = details.get('next_episode_to_air') or {}
    try:
        day = date.fromisoformat(episode.get('air_date') or '')
    except ValueError:
        return None
    # A cached answer can be days old. Yesterday is still today in some time zones
    if day < datetime.now(timezone.utc).date() - timedelta(days=1):
        return None
    return {'date': day.isoformat(), 'date_text': _long_date(day), 'airs_at': None,
            'label': f"S{episode.get('season_number')} E{episode.get('episode_number')}"}


def _anilist_next_episode(item: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """Same, for an anime only AniList knows; AniList gives the exact time"""
    airing = item.get('next_airing') or {}
    if not airing.get('airingAt') or airing['airingAt'] < time.time():
        return None
    moment = datetime.fromtimestamp(airing['airingAt'], timezone.utc)
    return {'date': moment.date().isoformat(), 'date_text': _long_date(moment.date()),
            'airs_at': moment.isoformat(), 'label': f"Episode {airing.get('episode')}"}


@app.route('/api/next-episode/<int:tmdb_id>')
def api_next_episode(tmdb_id):
    """Date and time of a show's next episode on TVmaze; the details page asks once it is on screen"""
    key = str(tmdb_id)
    answer = cache_manager.get('next_episode', key, cache_config.TMDB_DATA)
    if answer is None:
        ids = get_cached_tmdb_data(f"{api_config.TMDB_BASE_URL}/tv/{tmdb_id}/external_ids", "")
        try:
            answer = {'episode': tvmaze_api.next_episode(ids.get('imdb_id'), ids.get('tvdb_id'))}
        except tvmaze_api.TvMazeError as exc:
            logger.warning("%s", exc)
            return jsonify({'error': 'TVmaze is unavailable'}), 502
        cache_manager.set('next_episode', key, answer)
    return jsonify(answer)


anime_catalog = AnimeCatalog(
    fetch=lambda url, params: get_cached_tmdb_data(url, str(params) if params else ""),
    base_url=api_config.TMDB_BASE_URL,
    poster_base=api_config.TMDB_IMAGE_BASE_URL,
    backdrop_base=api_config.TMDB_BACKDROP_BASE_URL,
)

emnex_client = EmnexAnimeClient()
anipub_client = AnipubClient()


def source_name(source: str) -> str:
    """Display name for a URL shown in the shared source player."""
    if not source:
        return 'Source'
    if source.startswith('/watch/emnex/'):
        return 'EmnexAnime'
    if source.startswith('/watch/anipub/'):
        return 'AniPub'
    try:
        host = (urlparse(source).hostname or '').lower()
    except ValueError:
        host = ''
    for domain, name in (
        ('bingeapi.st', 'BingeAPI'),
        ('embedmaster.link', 'EmbedMaster'),
        ('peachify.net', 'Peachify'),
        ('streamimdb.ru', 'StreamIMDb'),
        ('vidfast.pro', 'VidFast'),
        ('vidlink.pro', 'VidLink'),
        ('vidrock.net', 'VidRock'),
        ('vixsrc.to', 'VixSrc'),
        ('vidsrc.su', 'VidSrc SU'),
        ('vidsrc.to', 'VidSrc'),
        ('2embed.cc', '2Embed'),
        ('multiembed.mov', 'MultiEmbed'),
        ('autoembed.co', 'AutoEmbed'),
    ):
        if domain in host:
            return name
    return host or 'Source'


def source_names(sources: list[str]) -> list[str]:
    return [source_name(source) for source in sources]
anime_metadata_client = AnimeMetadataClient()


def _emnex_error_response(exc: EmnexAnimeError):
    logger.warning("EmnexAnime API error: %s", exc)
    return jsonify({'error': str(exc)}), exc.status_code


def _emnex_unavailable(exc: EmnexAnimeError):
    """Source 1 has no stream (episode missing, or EmnexAnime down): a page asking the
    viewer to pick another source, instead of a raw error"""
    logger.warning("EmnexAnime stream unavailable: %s", exc)
    return _emnex_missing_page(502)


def _emnex_missing_page(status: int):
    """Says why Source 1 can't play: its request limit is reached, it is down, or it
    really doesn't have the episode"""
    breaker = source_health.emnex_breaker
    if breaker.is_paused() and 'quota' in breaker.reason:
        return render_template('emnex_missing.html', reason='limit'), 503
    if breaker.failures:  # its last answer was an outage, not "not found"
        return render_template('emnex_missing.html', reason='down'), 503
    return render_template('emnex_missing.html', reason='missing'), status


@app.route('/api/emnex/<path:endpoint>')
def api_emnex_proxy(endpoint):
    """Proxy allowlisted EmnexAnime metadata and streaming endpoints."""
    endpoint = endpoint.strip('/')
    allowed = (
        'home', 'trending', 'popular', 'recent', 'seasonal', 'genres', 'schedule',
        'genre/', 'anime/', 'search/', 'servers/', 'sources/',
    )
    if not endpoint or not endpoint.startswith(allowed):
        return jsonify({'error': 'Unsupported EmnexAnime endpoint'}), 404

    try:
        payload = emnex_client.get(f"/api/{endpoint}", request.args.to_dict())
        return jsonify(payload)
    except EmnexAnimeError as exc:
        return _emnex_error_response(exc)


@app.route('/watch/emnex/<int:anilist_id>/<int:episode_number>')
def watch_emnex_episode(anilist_id, episode_number):
    """Resolve an EmnexAnime HLS source and render it with hls.js."""
    track_type = request.args.get('type', 'sub')
    if track_type not in ('sub', 'dub'):
        track_type = 'sub'
    provider = request.args.get('provider')

    params = {'type': track_type}
    if provider:
        params['provider'] = provider

    path = f"/api/sources/{anilist_id}/{episode_number}"
    try:
        source = emnex_client.get(path, params)
        if not source.get('hls'):
            raise EmnexAnimeError('EmnexAnime did not return a playable HLS source')
    except EmnexAnimeError as exc:
        if params == {'type': 'sub'}:
            return _emnex_unavailable(exc)
        # A server or dub this episode doesn't have (often a choice saved on another
        # episode): fall back to the default subbed stream
        logger.info("EmnexAnime %s %s failed (%s); using the default stream", path, params, exc)
        try:
            source = emnex_client.get(path, {'type': 'sub'})
        except EmnexAnimeError as exc2:
            return _emnex_unavailable(exc2)
        track_type = 'sub'

    hls_url = source.get('hls')
    if not hls_url:
        return _emnex_unavailable(EmnexAnimeError('EmnexAnime did not return a playable HLS source'))

    next_episode_url = None
    tmdb_id = request.args.get('tmdb', type=int)
    if request.args.get('kind') == 'tv' and tmdb_id:
        season = request.args.get('s', type=int)
        episode = request.args.get('e', type=int)
        if season and episode:
            next_episode = _next_tmdb_episode_coordinates(tmdb_id, season, episode)
            if next_episode:
                next_season, next_number = next_episode
                next_params = request.args.to_dict()
                next_params.pop('startAt', None)
                next_params.update(kind='tv', tmdb=tmdb_id, s=next_season, e=next_number)
                next_episode_url = (
                    f"/watch/emnex/tmdb/tv/{tmdb_id}/{next_season}/{next_number}"
                    f"?{urlencode(next_params)}"
                )
    elif request.args.get('kind') != 'movie':
        next_params = request.args.to_dict()
        next_params.pop('startAt', None)
        query = urlencode(next_params)
        next_episode_url = f"/watch/emnex/{anilist_id}/{episode_number + 1}"
        if query:
            next_episode_url += f"?{query}"

    return render_template(
        'emnex_player.html',
        hls_url=hls_url,
        subtitles=source.get('subtitles') or [],
        intro=source.get('intro') or {},
        outro=source.get('outro') or {},
        provider=source.get('provider') or 'EmnexAnime',
        track_type=source.get('type') or track_type,
        poster=source.get('image') or '',
        # Shown in the middle of the control bar; HomeFlix's player passes the show's name
        title=request.args.get('title') or f'Episode {episode_number}',
        episode_label=_emnex_episode_label(episode_number),
        # The settings menu lists this episode's servers (/api/emnex/servers/...)
        anilist_id=anilist_id,
        episode_number=episode_number,
        next_episode_url=next_episode_url,
        # For the Arabic versions besides the stream's own (/api/subtitles/arabic)
        arabic_lookup=_arabic_lookup_params(source.get('subtitles') or []),
    )


def _emnex_episode_label(episode_number: int) -> str:
    """"S1:E3" next to the title (TMDB numbering when HomeFlix's player gave it), "" for a movie"""
    if request.args.get('kind') == 'movie':
        return ''
    season = request.args.get('s', type=int)
    episode = request.args.get('e', type=int) or episode_number
    return f'S{season}:E{episode}' if season else f'E{episode}'


def _arabic_lookup_params(subtitles: List[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
    """What the player sends to /api/subtitles/arabic, or None when the TMDB title is
    unknown (Source 1 opened directly). A stream with its own Arabic gets them too: the other
    versions are then offered next to it."""
    kind = request.args.get('kind')
    tmdb_id = request.args.get('tmdb', type=int)
    if kind not in ('tv', 'movie') or not tmdb_id:
        return None
    params = {'tmdb': tmdb_id, 'kind': kind}
    if kind == 'tv':
        params.update(s=request.args.get('s', type=int), e=request.args.get('e', type=int))
    english = _english_subtitle(subtitles)
    if english:
        params['en'] = english
    return params


def _english_subtitle(subtitles: List[Dict[str, Any]]) -> Optional[str]:
    """The full English track to translate (not "Signs & Songs", "Forced" or "SDH" tracks)"""
    english = [s for s in subtitles if (s.get('lang') or '').lower().startswith('english') and s.get('url')]
    full = [s for s in english if not re.search(r'sign|song|forced|sdh', s.get('lang') or '', re.I)]
    best = (full or english or [None])[0]
    return best['url'] if best else None


@app.route('/api/subtitles/arabic')
def api_arabic_subtitles():
    """Finds an Arabic subtitle track for an anime episode (arabic_subtitles.py).

    Query: tmdb, kind (tv/movie), s and e for episodes (TMDB numbering), and en, the stream's
    English subtitle file to translate when no Arabic file exists (EmnexAnime addresses only).
    Optional: source=subdl|opensubtitles|deepl for that version only (picked in the player),
    prefer=<source> to try that one first (the viewer's usual choice), list=1 to only list the
    versions without fetching any (the stream already has Arabic).
    Returns {"track": {id, label, source, url} or null, "versions": [{source, label, state}]},
    state being loaded / available / none. Can take several seconds the first time for an
    episode; after that it is stored.
    """
    kind = request.args.get('kind')
    tmdb_id = request.args.get('tmdb', type=int)
    season, episode = request.args.get('s', type=int), request.args.get('e', type=int)
    if kind not in ('tv', 'movie') or not tmdb_id or (kind == 'tv' and not (season and episode)):
        return jsonify({'error': 'needs tmdb, kind, and s and e for an episode'}), 400
    english = request.args.get('en')
    emnex_host = urlparse(api_config.EMNEX_ANIME_BASE_URL).hostname
    if english and not (urlparse(english).scheme == 'https' and urlparse(english).hostname == emnex_host):
        english = None  # only EmnexAnime's own subtitle files are fetched, never any other address
    ep = arabic_subtitles.Episode(kind=kind, tmdb_id=tmdb_id, season=season, episode=episode)
    try:
        track = None
        if request.args.get('list') != '1':
            track = arabic_subtitles.find_arabic_track(ep, english, source=request.args.get('source'),
                                                       prefer=request.args.get('prefer'))
        versions = arabic_subtitles.versions(ep, english)
    except Exception as exc:  # a failed lookup must not break the player
        logger.warning("Arabic subtitle lookup failed for %s: %s", ep.key, exc)
        track, versions = None, []
    return jsonify({'track': track, 'versions': versions})


@app.route('/subtitles/<int:track_id>.vtt')
def subtitle_file(track_id):
    """A stored subtitle track (arabic_subtitles.py) as WebVTT, for signed-in viewers"""
    vtt = arabic_subtitles.track_vtt(track_id)
    if vtt is None:
        abort(404)
    response = Response(vtt, mimetype='text/vtt')
    response.headers['Cache-Control'] = 'private, max-age=86400'
    return response


def _emnex_anime_match(tmdb_id, kind: str, season: int = 1, episode: int = 1):
    """Finds the EmnexAnime (AniList) entry and episode for a TMDB anime title.

    TMDB and AniList cut shows differently: TMDB may keep one long season (One Piece,
    Frieren) or put several AniList entries in one season (JoJo's Stone Ocean). So the
    TMDB episode is counted from the start of the show, then walked along AniList's
    sequel links from the first season, entry by entry. Sequels can be TV or web (ONA)
    releases; side stories are not sequels, so they are never counted.
    The first season must come out the same year as the show on TMDB (one year apart
    at most), which keeps a different show with a similar name from being played.
    Returns (anilist_id, episode_number) or None when the title is not anime or not found.
    """
    if not api_config.EMNEX_ANIME_API_KEY or not tmdb_id:
        return None
    details = _tmdb_details(tmdb_id, kind)
    if not _is_anime(details):
        return None

    if kind == 'movie':
        names = [details.get('title'), details.get('original_title')]
        year = (details.get('release_date') or '')[:4]
        wanted_formats = ('MOVIE',)
    else:
        names = [details.get('name'), details.get('original_name')]
        year = (details.get('first_air_date') or '')[:4]
        wanted_formats = _EMNEX_SERIES_FORMATS
    if not year.isdigit():
        return None

    def year_gap(item):
        return abs((item.get('year') or 0) - int(year))

    first = None
    for name in filter(None, dict.fromkeys(names)):
        # AniList is the primary, free metadata identity source. Emnex remains
        # the playback resolver and can still use an AniList ID directly.
        try:
            anilist_matches = anime_metadata_client.anilist.search(name, 15)
            candidates = [
                i for i in anilist_matches
                if i.get('id') and i.get('format') in wanted_formats
                and i.get('status') in ('FINISHED', 'RELEASING')
                and year_gap(i) <= 1
            ]
            if candidates:
                first = min(candidates, key=lambda i: (
                    year_gap(i),
                    i.get('format') != 'TV',
                    -(i.get('popularity') or 0),
                ))
                break
        except AnimeMetadataError as exc:
            logger.info("AniList metadata fallback unavailable for %r: %s", name, exc)

        try:
            found = emnex_client.get(f"/api/search/{quote(name, safe='')}").get('items') or []
        except EmnexAnimeError as exc:
            logger.warning("EmnexAnime search failed for %r: %s", name, exc)
            return None
        candidates = [i for i in found if i.get('id') and i.get('format') in wanted_formats
                      and i.get('status') in ('FINISHED', 'RELEASING') and year_gap(i) <= 1]
        if candidates:
            # Same year first, then TV over web releases, then the best known
            first = min(candidates, key=lambda i: (year_gap(i), i.get('format') != 'TV',
                                                   -(i.get('popularity') or 0)))
            break
    if not first:
        return None
    if kind == 'movie':
        return first['id'], 1

    seasons = [s for s in details.get('seasons') or [] if s.get('season_number', 0) > 0]
    remaining = sum(s.get('episode_count') or 0 for s in seasons if s['season_number'] < season) + episode
    entry_id = first['id']
    # AniList's search answer already has the first season's episode count
    entry = first if first.get('provider') == 'anilist' else _anime_entry(entry_id)
    for _ in range(40):  # a long chain (One Piece is one entry; JoJo is nine)
        if entry.get('status') == 'NOT_YET_RELEASED':
            return None
        count = entry.get('episodes')
        if not count or remaining <= count:  # no count = still airing, so it is the last entry
            return entry_id, remaining
        remaining -= count
        if 'relations' not in entry:
            entry = _anime_entry(entry_id)
        entry_id = _emnex_next_season(entry)
        if not entry_id:
            return None
        entry = _anime_entry(entry_id)
    return None


_EMNEX_SERIES_FORMATS = ('TV', 'TV_SHORT', 'ONA')


def _tmdb_details(tmdb_id, kind: str) -> Dict[str, Any]:
    return get_cached_tmdb_data(f"{api_config.TMDB_BASE_URL}/{'movie' if kind == 'movie' else 'tv'}/{tmdb_id}", "")


def _is_anime(details: Dict[str, Any]) -> bool:
    """Japanese animation on TMDB (genre 16 = Animation)"""
    genre_ids = {g.get('id') for g in details.get('genres') or []}
    return 16 in genre_ids and details.get('original_language') == 'ja'


def _nav_section(details: Dict[str, Any], default: str) -> str:
    """The top-nav link to underline on a title page: Anime for anime, else `default`."""
    return 'anime' if details and _is_anime(details) else default


def _anime_entry(anilist_id: int) -> Dict[str, Any]:
    """Episode count, status and sequels of an AniList entry. AniList is free; EmnexAnime counts
    every call against its monthly quota, so it is only asked when AniList can't answer."""
    try:
        entry = anime_metadata_client.anilist.season_entry(anilist_id)
        if entry:
            return entry
    except AnimeMetadataError as exc:
        logger.info("AniList season lookup failed for %s: %s", anilist_id, exc)
    return emnex_client.get(f"/api/anime/{anilist_id}")


def _emnex_next_season(entry: Dict[str, Any], hops: int = 3) -> Optional[int]:
    """The next season after an AniList entry: its sequel, skipping films and specials
    in between (Demon Slayer: season 1 → Mugen Train film → Mugen Train TV arc)."""
    sequels = sorted((r for r in entry.get('relations') or []
                      if r.get('relation') == 'SEQUEL' and r.get('id')),
                     key=lambda r: (r.get('format') not in _EMNEX_SERIES_FORMATS, r.get('year') or 9999))
    for sequel in sequels:
        if sequel.get('format') in _EMNEX_SERIES_FORMATS:
            return sequel['id']
        if hops > 0:
            nxt = _emnex_next_season(_anime_entry(sequel['id']), hops - 1)
            if nxt:
                return nxt
    return None


def add_emnex_source(embed_sources: List[str], tmdb_id, kind: str, season: int = 1, episode: int = 1) -> List[str]:
    """Puts the EmnexAnime HLS player first in an anime's source list; other titles are unchanged.

    Finding the AniList entry can take several AniList calls (one per season for a long
    show), so it happens when Source 1 loads (/watch/emnex/tmdb/...), not here: the player
    page opens at once. The address is relative, so it keeps the page's own https.
    """
    if not api_config.EMNEX_ANIME_API_KEY or not tmdb_id:
        return embed_sources
    if source_health.emnex_breaker.is_paused():  # out of quota or down: don't offer it
        return embed_sources
    try:
        if not _is_anime(_tmdb_details(tmdb_id, kind)):
            return embed_sources
    except Exception as exc:  # the regular sources must still load
        logger.warning("TMDB lookup failed for %s %s: %s", kind, tmdb_id, exc)
        return embed_sources
    kind = 'movie' if kind == 'movie' else 'tv'
    return [f"/watch/emnex/tmdb/{kind}/{tmdb_id}/{season}/{episode}", *embed_sources]


@app.route('/watch/emnex/tmdb/<kind>/<int:tmdb_id>/<int:season>/<int:episode>')
def watch_emnex_tmdb(kind, tmdb_id, season, episode):
    """Source 1 for an anime: finds its AniList entry and episode, then opens that stream.

    When EmnexAnime doesn't have it, a page asks the viewer to pick another source.
    """
    if kind not in ('tv', 'movie'):
        abort(404)
    try:
        match = _emnex_anime_match(tmdb_id, kind, season, episode)
    except Exception as exc:
        logger.warning("EmnexAnime lookup failed for TMDB %s %s S%sE%s: %s", kind, tmdb_id, season, episode, exc)
        match = None
    if not match:
        return _emnex_missing_page(404)
    anilist_id, episode_number = match
    # The TMDB title and episode go along: subtitle sites search by them (Arabic subtitles)
    query = request.args.to_dict()
    query.update(tmdb=tmdb_id, kind=kind)
    if kind == 'tv':
        query.update(s=season, e=episode)
    return redirect(f"/watch/emnex/{anilist_id}/{episode_number}?{urlencode(query)}")


def _anipub_title_key(value: str) -> str:
    return re.sub(r'[^a-z0-9]+', ' ', (value or '').lower()).strip()


def add_anipub_source(embed_sources: List[str], tmdb_id, kind: str, season: int = 1, episode: int = 1) -> List[str]:
    """Offer AniPub as an anime source, immediately after EmnexAnime when it is available."""
    if not tmdb_id:
        return embed_sources
    try:
        if not _is_anime(_tmdb_details(tmdb_id, kind)):
            return embed_sources
    except Exception as exc:
        logger.warning("TMDB lookup failed for AniPub source %s %s: %s", kind, tmdb_id, exc)
        return embed_sources
    route = f"/watch/anipub/tmdb/{kind}/{tmdb_id}/{season}/{episode}"
    if route in embed_sources:
        return embed_sources
    for index, source in enumerate(embed_sources):
        if source.startswith('/watch/emnex/'):
            return embed_sources[:index + 1] + [route] + embed_sources[index + 1:]
    return [route, *embed_sources]


def _anipub_links(details: Dict[str, Any]) -> List[Any]:
    """An entry's episode links in order, from episode 1.

    AniPub keeps episode 1 (or the movie) in 'link', and 'ep' goes on from episode 2: Death Note
    has 37 episodes, 36 of them in 'ep'. Without a 'link', 'ep' is taken to start at episode 1.
    """
    local = details.get('local') if isinstance(details.get('local'), dict) else details
    if not isinstance(local, dict):
        return []
    episodes = local.get('ep') if isinstance(local.get('ep'), list) else []
    links = [episode.get('link') if isinstance(episode, dict) else None for episode in episodes]
    return [local['link'], *links] if local.get('link') else links


def _anipub_player_url(details: Dict[str, Any], episode_number: int) -> Optional[str]:
    """The page AniPub plays an episode on, or None when it doesn't have that episode"""
    links = _anipub_links(details)
    if not 1 <= episode_number <= len(links):
        return None
    candidate = links[episode_number - 1]
    match = re.search(r'(https?:)/+([^\s/][^\s]*)', str(candidate or '').replace('&amp;', '&'))
    return f'{match.group(1)}//{match.group(2)}'.rstrip('"\'') if match else None  # some have https:///


def _anipub_season_url(anilist_id: int, episode_number: int, show_results: List[Dict[str, Any]]) -> Optional[str]:
    """An episode of one season (an AniList entry) on AniPub, or None when it isn't there.

    show_results: AniPub's search results for the show, which usually include every season.
    """
    entry = anime_metadata_client.anilist.season_entry(anilist_id) or {}
    titles, started = entry.get('titles') or [], entry.get('started')
    if not titles or not started:
        return None
    names = titles + (entry.get('synonyms') or [])  # "Season 2" may be "Christmas Showdown" there
    checked = set()
    # AniPub finds only names holding the exact text searched for, so the start of a title
    # ("Demon Slayer") can find seasons the show's full name doesn't
    queries = dict.fromkeys([title.split(':')[0].strip() for title in titles] + titles)
    for query in (None, *queries):
        found = show_results if query is None else anipub_client.search(query)
        found = [item for item in found if isinstance(item, dict) and item.get('Id') and item['Id'] not in checked]
        found.sort(key=lambda item: -title_likeness(item.get('Name') or '', names))
        for item in found[:4]:  # each one is a request
            checked.add(item['Id'])
            likeness = title_likeness(item.get('Name') or '', names)
            if likeness < 0.3:
                break
            aired = anipub_client.aired(int(item['Id']))
            # Films made from a season start weeks before or after it
            same = abs((aired - date(*started)).days) <= 7 if aired else likeness == 1
            url = _anipub_player_url(anipub_client.details(int(item['Id'])), episode_number) if same else None
            if url:
                return url
    return None


def _anipub_episode_url(tmdb: Dict[str, Any], tmdb_id: int, kind: str, season: int, episode: int) -> str:
    """The page AniPub plays a TMDB movie or episode on. Raises AnipubApiError when it has none.

    TMDB may split a show into the same seasons as AniPub (Attack on Titan) or count it as one
    long season (Tokyo Revengers: 63 episodes), and AniPub may do either as well (Black Clover:
    170 in one entry). AniList's seasons, found as for Source 1, connect the two.
    """
    title = tmdb.get('name') or tmdb.get('title') or tmdb.get('original_name') or tmdb.get('original_title') or ''
    results = [item for item in anipub_client.search(title) if isinstance(item, dict)]
    if not results:
        raise AnipubApiError(f'AniPub has no match for {title}')
    wanted = _anipub_title_key(title)
    show = min(results, key=lambda item: (
        _anipub_title_key(item.get('Name') or '') != wanted,
        abs(len(item.get('Name') or '') - len(title)),
    ))
    seasons = _tmdb_seasons(tmdb_id) if kind == 'tv' else []
    first_url = None
    if kind == 'movie' or season <= 1:
        details = anipub_client.details(int(show['Id']))
        first_url = _anipub_player_url(details, episode)
        # When TMDB's season 1 is longer than this entry, it goes on in others, and the end of
        # this one may be a film (Spy x Family): then AniList decides, below
        goes_on = any(item['season_number'] == 1 and item['episode_count'] > len(_anipub_links(details))
                      for item in seasons)
        if first_url and not goes_on:
            return first_url
        if kind == 'movie':
            raise AnipubApiError('AniPub has no player link for this movie')

    before = sum(item['episode_count'] for item in seasons if item['season_number'] < season)
    number = before + episode  # counted from the start of the show
    try:
        match = _emnex_anime_match(tmdb_id, kind, season, episode)
        if match:
            anilist_id, entry_episode = match
            before = number - entry_episode
            if first_url and not before:
                return first_url
            url = _anipub_season_url(anilist_id, entry_episode, results)
            if url:
                return url
    except (AnimeMetadataError, EmnexAnimeError) as exc:
        logger.warning("Season lookup for AniPub failed for TMDB %s S%sE%s: %s", tmdb_id, season, episode, exc)
        match = None
    if first_url and not match:
        return first_url  # nothing says it belongs to another season

    # All seasons in one entry? One episode more than the seasons before is only an extra
    details = anipub_client.details(int(show['Id']))
    url = _anipub_player_url(details, number) if before and len(_anipub_links(details)) > before + 1 else None
    if not url:
        raise AnipubApiError(f'AniPub has no player link for S{season}E{episode} of {title}')
    return url


@app.route('/watch/anipub/tmdb/<kind>/<int:tmdb_id>/<int:season>/<int:episode>')
def watch_anipub_tmdb(kind, tmdb_id, season, episode):
    if kind not in ('tv', 'movie'):
        abort(404)
    try:
        tmdb = _tmdb_details(tmdb_id, kind)
        title = tmdb.get('name') or tmdb.get('title') or tmdb.get('original_name') or tmdb.get('original_title') or ''
        player_url = _anipub_episode_url(tmdb, tmdb_id, kind, season, episode)
    except (AnipubApiError, KeyError, TypeError, ValueError) as exc:
        logger.warning("AniPub lookup failed for TMDB %s %s S%sE%s: %s", kind, tmdb_id, season, episode, exc)
        return render_template('emnex_missing.html', reason='missing'), 404
    # Arabic subtitles are drawn over the video, so they need a player that reports its time
    synced_url = synced_player_url(player_url)
    arabic_lookup = None
    if synced_url:
        arabic_lookup = {'tmdb': tmdb_id, 'kind': kind}
        if kind == 'tv':
            arabic_lookup.update(s=season, e=episode)
    return render_template('anipub_player.html',
                           player_url=synced_url or player_url,
                           player_origin=PLAYER_ORIGIN if synced_url else None,
                           arabic_lookup=arabic_lookup,
                           title=request.args.get('title') or title,
                           episode_label=f'Episode {episode}')

@app.route('/anime')
@measure_time
def anime():
    """Anime page: latest episodes, this season, top rated and movies (Japanese animation on TMDB)"""
    try:
        sections = anime_catalog.home()
        return render_template('anime.html', browse_formats=anime_browse.formats(),
                               browse_filters=anime_browse.filter_groups(g.get('username')), **sections)
    except Exception as e:
        logger.error(f"Error in anime: {e}")
        return f"Error loading the anime page: {e}", 500


@app.route('/sports')
@app.route('/sports/live')
@app.route('/sports/competitions')
def sports():
    """Football and official football video destinations; no stream is implied by a fixture."""
    return render_template('sports.html', sports_section=request.path.rsplit('/', 1)[-1],
                           scorebat_enabled=api_config.SCOREBAT_ENABLED)


@app.route('/sports/match/<path:match_id>')
def sports_match(match_id):
    """Match detail view; provider data is fetched asynchronously by the sports page."""
    match_id = _football_id(match_id)
    return render_template('sports.html', sports_section='match', initial_match_id=match_id,
                           scorebat_enabled=api_config.SCOREBAT_ENABLED)


def _football_id(raw: str) -> str:
    """A match or competition id as the app knows it ('sportmonks:8:28083').

    Behind Vercel the path reaches the app still URL-encoded ('sportmonks%3A8%3A28083'), unlike a local
    run. Ids never contain '%', so decoding them is always safe.
    """
    return unquote(raw) if '%' in raw else raw


def _football_api(build):
    """Runs one football API answer: adds the source and fetch time of every dataset it read,
    and turns a provider failure into its HTTP status."""
    with collect_sources() as sources:
        try:
            payload = build()
        except FootballProviderError as exc:
            return {'error': str(exc), 'sources': sources}, exc.status_code
    payload['sources'] = sources
    return payload


@app.route('/api/sports/provider-registry')
def api_sports_provider_registry():
    return {
        'providers': sports_provider_registry(),
        'streamingProviders': [provider.get_provider_information() for provider in streaming_registry.providers()],
    }


@app.route('/api/sports/playback/<match_id>')
def api_sports_playback(match_id):
    match_id = _football_id(match_id)
    """Verified ways to watch one match for this viewer's country, or the no-stream message."""
    return match_availability_service.availability({'id': match_id}, viewer_country(request.headers))


@app.route('/api/sports/competitions')
def api_sports_competitions():
    return _football_api(lambda: {'competitions': football_fixtures_service.competitions()})


@app.route('/api/sports/competitions/<path:competition_id>/teams')
def api_sports_competition_teams(competition_id):
    competition_id = _football_id(competition_id)
    return _football_api(lambda: {'competitionId': competition_id,
                                  'teams': football_fixtures_service.teams(competition_id)})


@app.route('/api/sports/competitions/<competition_id>/matches')
def api_sports_competition_matches(competition_id):
    competition_id = _football_id(competition_id)
    kind = request.args.get('kind', 'upcoming')
    return _football_api(lambda: {'competitionId': competition_id, 'kind': kind,
                                  'matches': football_fixtures_service.competition_matches(competition_id, kind)})


@app.route('/api/sports/competitions/<competition_id>/scorers')
def api_sports_competition_scorers(competition_id):
    competition_id = _football_id(competition_id)
    return _football_api(lambda: {'competitionId': competition_id,
                                  'scorers': football_fixtures_service.scorers(competition_id)})


@app.route('/api/sports/matches')
def api_sports_matches():
    window = request.args.get('window', 'upcoming')
    return _football_api(lambda: {'window': window, 'matches': football_fixtures_service.matches(window)})


@app.route('/api/sports/live')
def api_sports_live():
    return _football_api(lambda: {'matches': live_score_service.live_matches()})


@app.route('/api/sports/videos')
def api_sports_videos():
    if not api_config.SCOREBAT_ENABLED:
        return {'error': 'ScoreBat highlights are turned off (SCOREBAT_ENABLED=false).'}, 404
    return _football_api(lambda: {
        'videos': video_provider_service.videos(),
        'provider': 'scorebat',
        'contentType': 'historical_highlights',
        'isLive': False,
    })


@app.route('/api/sports/matches/<path:match_id>')
def api_sports_match(match_id):
    match_id = _football_id(match_id)
    def build():
        match = football_fixtures_service.match(match_id)
        match['playback'] = match_availability_service.availability(match, viewer_country(request.headers))
        return match
    return _football_api(build)


@app.route('/api/sports/standings/<path:competition_id>')
def api_sports_standings(competition_id):
    competition_id = _football_id(competition_id)
    return _football_api(lambda: football_fixtures_service.standings(competition_id))


def _admin_call(action):
    try:
        return action()
    except StreamValidationError as exc:
        return {'error': str(exc)}, 400
    except LookupError:
        return {'error': 'not found'}, 404


def _json_body():
    body = request.get_json(silent=True)
    return body if isinstance(body, dict) else {}


@app.route('/api/admin/football/providers', methods=['GET', 'POST'])
@admin_required
def api_admin_football_providers():
    if request.method == 'POST':
        return _admin_call(lambda: (stream_admin.create_provider(_json_body()), 201))
    return {'providers': stream_admin.list_providers()}


@app.route('/api/admin/football/providers/<provider_id>', methods=['PATCH'])
@admin_required
def api_admin_football_provider(provider_id):
    return _admin_call(lambda: stream_admin.update_provider(provider_id, _json_body()))


@app.route('/api/admin/football/streams', methods=['GET', 'POST'])
@admin_required
def api_admin_football_streams():
    if request.method == 'POST':
        return _admin_call(lambda: (stream_admin.create_stream(_json_body(), g.get('user_id')), 201))
    return {'streams': stream_admin.list_streams(request.args.get('matchId'), viewer_country(request.headers))}


@app.route('/api/admin/football/streams/<int:stream_id>', methods=['PATCH', 'DELETE'])
@admin_required
def api_admin_football_stream(stream_id):
    if request.method == 'DELETE':
        return _admin_call(lambda: (stream_admin.delete_stream(stream_id), ('', 204))[1])
    return _admin_call(lambda: stream_admin.update_stream(stream_id, _json_body()))


@app.route('/api/admin/football/sync-log')
@admin_required
def api_admin_football_sync_log():
    store = football_fixtures_service.store
    return {'entries': store.recent_syncs(100) if store else []}


@app.route('/api/anime/browse')
def api_anime_browse():
    """One page of the Anime page's Browse grid, from AniList:
    ?format=tv|movie|ova|ona|special&sort=popular|top|new&demographic=&genre=&theme=&page=N (keys in anime_browse.py)"""
    fmt = request.args.get('format', '')
    sort = request.args.get('sort', 'popular')
    filters = {group: request.args.get(group, '') for group, _, _ in anime_browse.FILTER_GROUPS}
    page = request.args.get('page', 1, type=int)
    problem = anime_browse.check(fmt, sort, filters, g.get('username')) or (None if page >= 1 else 'page must be at least 1')
    if problem:
        return {'error': problem}, 400
    try:
        return anime_browse.browse(fmt, sort, filters, page)
    except anime_browse.BrowseError as exc:
        logger.warning("Anime browse failed: %s", exc)
        return {'error': 'AniList is unavailable right now'}, 502


@app.route('/api/anime/catalog/search')
def api_anime_catalog_search():
    """Aggregate free AniList and Kitsu metadata without resolving media.

    This route returns catalog metadata only. Audio/subtitle language fields are
    marked unknown: metadata and SUB/DUB labels do not prove Arabic.
    """
    query = request.args.get('q', '').strip()
    limit = request.args.get('limit', 15, type=int)
    if len(query) < 2:
        return {'error': 'q must contain at least 2 characters'}, 400
    try:
        return anime_metadata_client.search(query, limit)
    except Exception as exc:
        logger.warning("Anime metadata lookup failed for %r: %s", query, exc)
        return {'source': 'none', 'results': [], 'fallback': True,
                'errors': ['Anime metadata providers are unavailable']}, 502


@app.route('/api/search/anime')
def api_search_anime():
    """AniList anime for the search page's Anime row (adult titles left out).

    The row loads after the page, so AniList being slow or down never holds up movie and TV results.
    """
    query = request.args.get('q', '').strip()
    page = max(1, request.args.get('page', 1, type=int) or 1)
    if len(query) < 2:
        return {'results': [], 'has_next': False}
    try:
        found, has_next = anime_metadata_client.anilist.search_page(query, 50, page)
    except AnimeMetadataError as exc:
        logger.warning("AniList search failed for %r: %s", query, exc)
        return {'results': [], 'has_next': False, 'error': 'AniList is unavailable'}
    results = []
    for item in found:
        if item.get('is_adult') or not item.get('id'):
            continue
        results.append({
            'anilist_id': item['id'],
            'title': item.get('canonical_title') or '',
            'poster': item.get('poster'),
            'year': item.get('year'),
            'format': item.get('format'),
            'episodes': item.get('episodes'),
            'score': item.get('average_score'),
            'genres': (item.get('genres') or [])[:3],
            'watch_url': f"/watch/emnex/{item['id']}/1",
            'details_url': f"/anime/details/{item['id']}",
        })
    return {'results': results, 'has_next': has_next}


def _tmdb_match_for_anilist(item: Dict[str, Any]) -> Optional[str]:
    """The HomeFlix details page (/movie/<imdb> or /series/<imdb>) of an AniList anime, found on TMDB by name.

    Only Japanese animation counts, so a live-action title with the same name is never picked.
    A later season on AniList ("Season 2") opens the whole show, whose page lists every season.
    """
    if not api_config.TMDB_ACCESS_TOKEN:
        return None
    kind = 'movie' if item.get('format') == 'MOVIE' else 'tv'
    titles = item.get('title') or {}
    year = item.get('year')
    headers = {'Authorization': f'Bearer {api_config.TMDB_ACCESS_TOKEN}'}
    for name in filter(None, dict.fromkeys((titles.get('english'), titles.get('romaji')))):
        try:
            # Called directly rather than via get_cached_tmdb_data: its params can't hold an apostrophe
            found = make_api_request(f"{api_config.TMDB_BASE_URL}/search/{kind}", headers=headers,
                                     params={'query': name}).get('results') or []
        except Exception as exc:
            logger.info("TMDB search for AniList %s (%r) failed: %s", item.get('id'), name, exc)
            continue
        anime_results = [r for r in found if r.get('original_language') == 'ja' and 16 in (r.get('genre_ids') or [])]
        if not anime_results:
            continue

        def year_gap(result):
            date = result.get('release_date' if kind == 'movie' else 'first_air_date') or ''
            return abs(int(date[:4]) - year) if year and date[:4].isdigit() else 99

        # Same year first (a movie must be), otherwise TMDB's own best match
        if kind == 'movie':
            anime_results = [r for r in anime_results if year_gap(r) <= 1]
        for result in sorted(anime_results, key=lambda r: year_gap(r) > 1):
            imdb_id = get_imdb_id(result['id'], kind)
            if imdb_id:
                return f"/movie/{imdb_id}" if kind == 'movie' else f"/series/{imdb_id}"
    return None


@app.route('/anime/details/<int:anilist_id>')
def anime_details(anilist_id):
    """More info on an AniList anime (search page's Anime row), inside HomeFlix.

    Opens the matching TMDB title's details page; when TMDB has no match, a short page made from AniList.
    """
    try:
        item = anime_metadata_client.anilist.get(anilist_id)
    except AnimeMetadataError as exc:
        logger.warning("AniList lookup failed for %s: %s", anilist_id, exc)
        return "AniList is unavailable right now, try again in a moment.", 502
    if not item or item.get('is_adult'):
        abort(404)

    cache_key = str(anilist_id)
    target = cache_manager.get('anilist_details', cache_key, cache_config.TMDB_DATA)
    if target is None:
        target = _tmdb_match_for_anilist(item) or ''
        cache_manager.set('anilist_details', cache_key, target)
    if target:
        return redirect(target)

    episodes = item.get('episodes') or (1 if item.get('format') == 'MOVIE' else 0)
    extras = {}
    episode_list: list = []
    if item.get('mal_id'):
        try:
            extras = anime_metadata_client.jikan.get_full(item['mal_id']) or {}
        except Exception as exc:  # the enrichment is optional, never block the page
            logger.info("Jikan enrichment failed for MAL %s: %s", item['mal_id'], exc)
        if episodes > 1:
            try:
                episode_list = anime_metadata_client.jikan.get_episodes(item['mal_id']) or []
            except Exception as exc:
                logger.info("Jikan episode list failed for MAL %s: %s", item['mal_id'], exc)
    return render_template('anime_details.html', anime=item, episodes=episodes,
                           next_episode=_anilist_next_episode(item),
                           extras=extras, episode_list=episode_list)


@app.route('/api/anime/catalog/anilist/<int:anilist_id>')
def api_anime_catalog_anilist(anilist_id):
    """Fetch one anime from AniList for metadata and cross-ID enrichment."""
    try:
        item = anime_metadata_client.anilist.get(anilist_id)
        if not item:
            return {'error': 'AniList anime not found'}, 404
        return item
    except AnimeMetadataError as exc:
        logger.warning("AniList lookup failed for %s: %s", anilist_id, exc)
        return {'error': str(exc)}, 502


@app.route('/api/anime/catalog/anilist/<int:anilist_id>/episodes')
def api_anime_catalog_anilist_episodes(anilist_id):
    """Return Kitsu's mapped episode roster; it does not contain playable streams."""
    try:
        episodes = anime_metadata_client.episodes(anilist_id)
        if not episodes:
            return {'error': 'AniList anime not found'}, 404
        return episodes
    except AnimeMetadataError as exc:
        logger.warning("Episode metadata lookup failed for AniList ID %s: %s", anilist_id, exc)
        return {'error': str(exc), 'episode_roster_status': 'unverified',
                'playback_coverage_status': 'unknown'}, 502


@app.route('/anime/open/<kind>/<int:tmdb_id>')
def anime_open(kind, tmdb_id):
    """Opens an anime card. HomeFlix pages use IMDb IDs, so the TMDB ID is looked up only on click.

    ?play=1 goes straight to the player; with ?s=&e= it opens that episode.
    """
    if kind not in ('tv', 'movie'):
        abort(404)
    imdb_id = get_imdb_id(tmdb_id, kind)
    if not imdb_id:
        details = _tmdb_details(tmdb_id, kind)
        if not details or not _is_anime(details):
            abort(404)

        title = details.get('name' if kind == 'tv' else 'title') or 'Unknown Anime'
        play = request.args.get('play') == '1'
        if play:
            if kind == 'movie':
                embed_sources = get_embed_sources('movie', tmdb_id)
                embed_sources = add_emnex_source(embed_sources, tmdb_id, 'movie')
                embed_sources = add_anipub_source(embed_sources, tmdb_id, 'movie')
                return render_template(
                    'player.html', embed_url=embed_sources[0] if embed_sources else '',
                    embed_sources=embed_sources, source_names=source_names(embed_sources),
                    title=title, type='movie',
                    imdb_id=None, tmdb_id=tmdb_id,
                )

            season = max(1, request.args.get('s', 1, type=int) or 1)
            episode = max(1, request.args.get('e', 1, type=int) or 1)
            embed_sources = get_embed_sources('episode', tmdb_id, season, episode)
            embed_sources = add_emnex_source(embed_sources, tmdb_id, 'tv', season, episode)
            embed_sources = add_anipub_source(embed_sources, tmdb_id, 'tv', season, episode)
            return render_template(
                'player.html', embed_url=embed_sources[0] if embed_sources else '',
                embed_sources=embed_sources, source_names=source_names(embed_sources),
                title=title, series_title=title,
                type='episode', imdb_id=None, tmdb_id=tmdb_id,
                season=season, episode=episode,
            )

        release_date = details.get('first_air_date' if kind == 'tv' else 'release_date') or ''
        seasons = [
            season for season in details.get('seasons') or []
            if (season.get('season_number') or 0) > 0
        ] if kind == 'tv' else []
        return render_template(
            'anime_tmdb_details.html',
            anime={
                'title': title,
                'overview': details.get('overview') or '',
                'poster': (f"{api_config.TMDB_IMAGE_BASE_URL}{details['poster_path']}"
                           if details.get('poster_path') else None),
                'year': release_date[:4],
                'score': details.get('vote_average'),
                'genres': [genre.get('name') for genre in details.get('genres') or []],
            },
            kind=kind, tmdb_id=tmdb_id, seasons=seasons,
            next_episode=_tmdb_next_episode(details) if kind == 'tv' else None,
            runtime=details.get('runtime') if kind == 'movie' else None,
        )
    play = request.args.get('play') == '1'
    if kind == 'movie':
        return redirect(f'/watch/movie/{imdb_id}' if play else f'/movie/{imdb_id}')
    if play:
        season = request.args.get('s', 1, type=int)
        episode = request.args.get('e', 1, type=int)
        return redirect(f'/watch/series/{imdb_id}/{season}/{episode}')
    return redirect(f'/series/{imdb_id}')


@app.route('/api/anime/title/<kind>/<int:tmdb_id>')
def api_anime_title(kind, tmdb_id):
    """IMDb ID of an anime card, for its My List button (My List stores IMDb IDs)"""
    if kind not in ('tv', 'movie'):
        return jsonify({'success': False, 'error': "kind must be 'tv' or 'movie'"}), 400
    imdb_id = get_imdb_id(tmdb_id, kind)
    if not imdb_id:
        return jsonify({'success': False, 'error': 'No IMDb ID on TMDB yet'}), 404
    return jsonify({'success': True, 'imdb_id': imdb_id})


def _tmdb_seasons(tmdb_id: int) -> List[Dict[str, int]]:
    """Seasons of a TMDB show as mark_series_as_watched wants them (specials left out)"""
    details = get_cached_tmdb_data(f"{api_config.TMDB_BASE_URL}/tv/{tmdb_id}", "")
    return [{'season_number': season['season_number'], 'episode_count': season.get('episode_count') or 0}
            for season in details.get('seasons') or [] if (season.get('season_number') or 0) > 0]


def _next_tmdb_episode_coordinates(tmdb_id: int, season: int, episode: int):
    """The next regular episode, moving to the next season when needed."""
    seasons = _tmdb_seasons(tmdb_id)
    current_index = next((i for i, item in enumerate(seasons)
                          if item['season_number'] == season), None)
    if current_index is None:
        return season, episode + 1

    current = seasons[current_index]
    if not current['episode_count'] or episode < current['episode_count']:
        return season, episode + 1

    next_season = next((item['season_number'] for item in seasons[current_index + 1:]
                        if item['episode_count'] > 0), None)
    return (next_season, 1) if next_season else None


@app.route('/api/tmdb_watched')
def api_tmdb_watched_list():
    """Titles marked as watched, as "movie:<tmdb id>" / "series:<tmdb id>": a movie with its
    mark, a series once every episode is marked (as the series page counts it).
    For pages whose cards know TMDB IDs (anime page, home page buttons)."""
    try:
        with _user_db() as db_service:
            counts = db_service.watched_counts_by_tmdb()
        watched = []
        for (media_type, tmdb_id), count in counts.items():
            if media_type == 'movie':
                watched.append(f'movie:{tmdb_id}')
                continue
            try:
                total = sum(season['episode_count'] for season in _tmdb_seasons(tmdb_id))
            except Exception:
                continue
            if total and count >= total:
                watched.append(f'series:{tmdb_id}')
        return jsonify({'success': True, 'watched': watched})
    except Exception as e:
        logger.error(f"Error listing watched titles: {e}")
        return jsonify({'success': False, 'watched': []}), 500


@app.route('/api/tmdb_watched/<kind>/<int:tmdb_id>', methods=['POST'])
def api_tmdb_mark_watched(kind, tmdb_id):
    """Mark a title watched or not by its TMDB ID: {"watched": true|false, "title": "..."}.
    A series is marked episode by episode, like "Mark Series Watched" on its page."""
    if kind not in ('tv', 'movie'):
        return jsonify({'success': False, 'error': "kind must be 'tv' or 'movie'"}), 400
    data = request.get_json(silent=True) or {}
    watched = bool(data.get('watched'))
    title = data.get('title') or 'Unknown'
    imdb_id = get_imdb_id(tmdb_id, kind)
    if not imdb_id:
        return jsonify({'success': False, 'error': 'No IMDb ID on TMDB yet'}), 404
    try:
        with _user_db() as db_service:
            if kind == 'movie':
                if watched:
                    success = db_service.mark_as_watched(media_type='movie', media_id=imdb_id,
                                                         tmdb_id=tmdb_id, title=title)
                else:
                    success = db_service.unmark_as_watched(media_type='movie', media_id=imdb_id)
            elif watched:
                seasons = _tmdb_seasons(tmdb_id)
                if not seasons:
                    return jsonify({'success': False, 'error': 'TMDB lists no episodes for this show'}), 404
                success = db_service.mark_series_as_watched(media_id=imdb_id, tmdb_id=tmdb_id,
                                                            series_title=title, seasons_data=seasons)
            else:
                success = db_service.unmark_series_as_watched(media_id=imdb_id)
        return jsonify({'success': bool(success), 'watched': watched})
    except Exception as e:
        logger.error(f"Error marking {kind}/{tmdb_id} watched: {e}")
        return jsonify({'success': False, 'error': 'Could not update'}), 500


@app.route('/load_more_movies/<int:page>')
def load_more_movies(page):
    """Load more movies for AJAX"""
    try:
        with _user_db() as db_service:
            movies = db_service.get_latest_movies(page, pagination_config.DEFAULT_PER_PAGE)
        _populate_image_cache(movies, 'movie')
        return {'movies': movies}
    except Exception as e:
        return {'error': str(e)}, 500

@app.route('/load_more_series/<int:page>')
def load_more_series(page):
    """Load more series for AJAX"""
    try:
        with _user_db() as db_service:
            series = db_service.get_latest_tvshows(page, pagination_config.DEFAULT_PER_PAGE)
        _populate_image_cache(series, 'tv')
        return {'series': series}
    except Exception as e:
        return {'error': str(e)}, 500

@app.route('/load_more_trending/<kind>/<int:page>')
def load_more_trending(kind, page):
    """Next page of a Trending row (kind: 'movie' or 'series') for its Show More button"""
    if kind not in ('movie', 'series') or page < 1:
        return {'error': "kind must be 'movie' or 'series' and page at least 1"}, 400
    per_page = pagination_config.TRENDING_LIMIT
    try:
        with _user_db() as db_service:
            get_trending = db_service.get_trending_movies if kind == 'movie' else db_service.get_trending_tvshows
            # Ask for one extra item: if it comes back, there is another page
            items = get_trending(per_page + 1, offset=(page - 1) * per_page)
        has_more = len(items) > per_page
        items = items[:per_page]
        _populate_image_cache(items, 'movie' if kind == 'movie' else 'tv')
        return {'items': items, 'has_more': has_more}
    except Exception as e:
        return {'error': str(e)}, 500

@app.route('/watch/movie/<imdb_id>')
@measure_time
def watch_movie(imdb_id):
    """Watch movie using embed URL with multiple fallback sources"""
    try:
        # Fetch movie details from TMDB for accurate info
        details = get_movie_details(imdb_id)
        tmdb_id = None
        title = 'Unknown Movie'
        
        if details:
            title = details['title']
            tmdb_id = details.get('tmdb_id')
        
        # Generate multiple embed sources using config
        embed_sources = get_embed_sources('movie', tmdb_id or imdb_id)
        embed_sources = add_emnex_source(embed_sources, tmdb_id, 'movie')
        embed_sources = add_anipub_source(embed_sources, tmdb_id, 'movie')
        embed_url = embed_sources[0] if embed_sources else ""
        
        return render_template('player.html', 
                             embed_url=embed_url, 
                             embed_sources=embed_sources,
                             source_names=source_names(embed_sources),
                             title=title, 
                             type='movie',
                             imdb_id=imdb_id,
                             tmdb_id=tmdb_id)
    except Exception as e:
        logger.error(f"Error in watch_movie: {e}")
        return f"Error: {e}", 500

@app.route('/watch/series/<imdb_id>')
def watch_series(imdb_id):
    """Watch series using embed URL with multiple fallback sources"""
    try:
        # Fetch series details from TMDB for accurate info
        details = get_series_details(imdb_id)
        tmdb_id = None
        title = 'Unknown Series'
        
        if details:
            # TMDB returns a series' title as 'name'
            title = details.get('name') or details.get('title') or title
            tmdb_id = details.get('tmdb_id')

        # Generate multiple embed sources using config
        embed_sources = get_embed_sources('tv', tmdb_id or imdb_id)
        embed_url = embed_sources[0] if embed_sources else ""

        return render_template('player.html',
                             embed_url=embed_url,
                             embed_sources=embed_sources,
                             source_names=source_names(embed_sources),
                             title=title,
                             type='series',
                             imdb_id=imdb_id,
                             tmdb_id=tmdb_id)
    except Exception as e:
        logger.error(f"Error in watch_series: {e}")
        return f"Error: {e}", 500

@app.route('/series/<imdb_id>')
@measure_time
def series_details(imdb_id):
    """Display series details with seasons and episodes"""
    try:
        # Fetch series details from database first
        with _user_db() as db_service:
            series = db_service.get_tvshow_by_imdb_id(imdb_id)
            my_list = db_service.get_my_list()
        
        if not series:
            # If not in database, try to fetch from TMDB using IMDB ID
            find_url = f"{api_config.TMDB_BASE_URL}/find/{imdb_id}"
            params = {'external_source': 'imdb_id'}
            params_str = str(params)
            find_data = get_cached_tmdb_data(find_url, params_str)
            
            tv_results = find_data.get('tv_results', [])
            if not tv_results:
                return "Series not found", 404
            
            # Get the TMDB ID from the results
            tmdb_id = tv_results[0].get('id')
            
            # Fetch full TV show details
            tv_url = f"{api_config.TMDB_BASE_URL}/tv/{tmdb_id}"
            tv_data = get_cached_tmdb_data(tv_url, "")
            
            # Create series_dict from TMDB data
            series_dict = {
                'title': tv_data.get('name'),
                'overview': tv_data.get('overview'),
                'poster_url': tmdb_poster_url(tv_data.get('poster_path')),
                'backdrop_url': tmdb_backdrop_url(tv_data.get('backdrop_path')),
                'first_air_date': tv_data.get('first_air_date'),
                'year': (tv_data.get('first_air_date') or '')[:4],
                'number_of_seasons': tv_data.get('number_of_seasons'),
                'vote_average': tv_data.get('vote_average'),
                'vote_count': tv_data.get('vote_count'),
                'popularity': tv_data.get('popularity'),
                'tmdb_id': tmdb_id,
                'imdb_id': imdb_id
            }
        else:
            series_dict = series.to_dict()
        
        tmdb_id = series_dict.get('tmdb_id')
        
        # Fetch detailed information from TMDB
        if tmdb_id:
            # Get full series details, plus cast, ratings, videos and recommendations in the same call
            url = f"{api_config.TMDB_BASE_URL}/tv/{tmdb_id}"
            series_data = get_cached_tmdb_data(url, str(TV_DETAILS_APPEND))
            # Empty when TMDB failed (e.g. a rejected token): the page explains instead of looking blank
            series_dict['details_unavailable'] = not series_data

            # Get seasons information
            seasons = []
            for season_data in series_data.get('seasons', []):
                if season_data.get('season_number', 0) > 0:  # Skip specials (season 0)
                    seasons.append({
                        'season_number': season_data.get('season_number'),
                        'name': season_data.get('name'),
                        'episode_count': season_data.get('episode_count'),
                        'overview': season_data.get('overview'),
                        'air_date': season_data.get('air_date'),
                        'poster_path': season_data.get('poster_path')
                    })
            
            # Get cast information
            credits_data = series_data.get('credits', {})
            cast = credits_data.get('cast', [])[:10]  # Top 10 cast members

            # Get content rating
            ratings_data = series_data.get('content_ratings', {})
            rating = 'TV-MA'  # default
            for item in ratings_data.get('results', []):
                if item.get('iso_3166_1') == 'US':
                    rating = item.get('rating', 'TV-MA')
                    break
            
            # Update series dict with additional info
            series_dict['rating'] = rating
            series_dict['cast'] = cast
            series_dict['seasons'] = seasons
            series_dict['genres'] = series_data.get('genres', [])
            series_dict['created_by'] = series_data.get('created_by', [])
            series_dict['networks'] = series_data.get('networks', [])
            series_dict['status'] = series_data.get('status', '')
            series_dict['tagline'] = series_data.get('tagline', '')
            series_dict['next_episode'] = _tmdb_next_episode(series_data)
            series_dict['trailer_key'] = _pick_trailer_key(series_data)
            series_dict['more_like_this'] = _more_like_this(series_data, 'tv')

        nav_active = _nav_section(series_data, 'tv') if tmdb_id else 'tv'
        return render_template('series_details.html', series=series_dict, imdb_id=imdb_id, my_list=my_list,
                               nav_active=nav_active)
    except Exception as e:
        logger.error(f"Error in series_details: {e}")
        return f"Error: {e}", 500

@app.route('/movie/<imdb_id>')
def movie_details(imdb_id):
    """Display movie details page"""
    try:
        # Fetch movie details from database first
        with _user_db() as db_service:
            movie = db_service.get_movie_by_imdb_id(imdb_id)
            my_list = db_service.get_my_list()  # Get My List items
        
        if movie:
            movie_dict = movie.to_dict()
        else:
            # Not in the catalogue (e.g. an anime movie opened from the Anime page): build it from TMDB
            find_data = get_cached_tmdb_data(f"{api_config.TMDB_BASE_URL}/find/{imdb_id}",
                                             str({'external_source': 'imdb_id'}))
            movie_results = find_data.get('movie_results', [])
            if not movie_results:
                return "Movie not found", 404
            found = movie_results[0]
            release_date = found.get('release_date') or ''
            movie_dict = {
                'type': 'movie', 'imdb_id': imdb_id, 'id': imdb_id, 'tmdb_id': found.get('id'),
                'title': found.get('title'), 'overview': found.get('overview'),
                'release_date': release_date, 'year': release_date[:4], 'rating': None, 'duration': None,
                'genres': [], 'poster_url': tmdb_poster_url(found.get('poster_path')),
                'backdrop_url': tmdb_backdrop_url(found.get('backdrop_path')),
                'vote_average': found.get('vote_average'), 'popularity': found.get('popularity'),
                'quality': 'HD', 'is_trending': False,
            }
        tmdb_id = movie_dict.get('tmdb_id')
        
        # Fetch detailed information from TMDB
        if tmdb_id:
            # Get full movie details, plus cast, ratings, videos and recommendations in the same call
            url = f"{api_config.TMDB_BASE_URL}/movie/{tmdb_id}"
            movie_data = get_cached_tmdb_data(url, str(MOVIE_DETAILS_APPEND))
            # Empty when TMDB failed (e.g. a rejected token): the page explains instead of looking blank
            movie_dict['details_unavailable'] = not movie_data

            # Get cast information
            credits_data = movie_data.get('credits', {})
            cast = credits_data.get('cast', [])[:10]  # Top 10 cast members
            crew = credits_data.get('crew', [])
            
            # Get director
            director = next((person for person in crew if person.get('job') == 'Director'), None)
            
            # Get content rating
            releases_data = movie_data.get('release_dates', {})
            rating = 'NR'  # default
            for country in releases_data.get('results', []):
                if country.get('iso_3166_1') == 'US':
                    release_dates = country.get('release_dates', [])
                    if release_dates:
                        rating = release_dates[0].get('certification', 'NR')
                    break
            
            # Update movie dict with additional info
            movie_dict['rating'] = rating
            movie_dict['cast'] = cast
            movie_dict['director'] = director
            movie_dict['genres'] = movie_data.get('genres', [])
            movie_dict['runtime'] = movie_data.get('runtime', 0)
            movie_dict['tagline'] = movie_data.get('tagline', '')
            movie_dict['budget'] = movie_data.get('budget', 0)
            movie_dict['revenue'] = movie_data.get('revenue', 0)
            movie_dict['trailer_key'] = _pick_trailer_key(movie_data)
            movie_dict['more_like_this'] = _more_like_this(movie_data, 'movie')

        nav_active = _nav_section(movie_data, 'movie') if tmdb_id else 'movie'
        return render_template('movie_details.html', movie=movie_dict, imdb_id=imdb_id, my_list=my_list,
                               nav_active=nav_active)
    except Exception as e:
        logger.error(f"Error in movie_details: {e}")
        return f"Error: {e}", 500

@app.route('/series/<imdb_id>/season/<int:season_number>')
def season_episodes(imdb_id, season_number):
    """Display episodes for a specific season"""
    try:
        # Fetch series details from database
        with _user_db() as db_service:
            series = db_service.get_tvshow_by_imdb_id(imdb_id)
        
        if not series:
            # If not in database, try to fetch from TMDB using IMDB ID
            find_url = f"{api_config.TMDB_BASE_URL}/find/{imdb_id}"
            params = {'external_source': 'imdb_id'}
            params_str = str(params)
            find_data = get_cached_tmdb_data(find_url, params_str)
            
            tv_results = find_data.get('tv_results', [])
            if not tv_results:
                return "Series not found", 404
            
            tmdb_id = tv_results[0].get('id')
            series_title = tv_results[0].get('name')
        else:
            tmdb_id = series.tmdb_id
            series_title = series.title
        
        # Fetch season details from TMDB
        if tmdb_id:
            url = f"{api_config.TMDB_BASE_URL}/tv/{tmdb_id}/season/{season_number}"
            season_data = get_cached_tmdb_data(url, "")
            
            episodes = []
            today_iso = datetime.now().date().isoformat()
            for ep_data in season_data.get('episodes', []):
                air_date = ep_data.get('air_date')
                episodes.append({
                    'episode_number': ep_data.get('episode_number'),
                    'name': ep_data.get('name'),
                    'overview': ep_data.get('overview'),
                    'air_date': air_date,
                    # Not aired yet: the page shows it as "Coming" and it cannot be clicked
                    'upcoming': bool(air_date) and air_date > today_iso,
                    'runtime': ep_data.get('runtime'),
                    'still_path': ep_data.get('still_path'),
                    'vote_average': ep_data.get('vote_average')
                })
            
            season_info = {
                'season_number': season_number,
                'name': season_data.get('name') or f"Season {season_number}",
                'overview': season_data.get('overview'),
                'air_date': season_data.get('air_date'),
                'episodes': episodes
            }
            
            # Create series dict for template
            if series:
                series_dict = series.to_dict()
            else:
                series_dict = {
                    'title': series_title,
                    'tmdb_id': tmdb_id,
                    'imdb_id': imdb_id
                }
            
            try:  # the season answer has no genres: the show's details say if it is anime
                show = _tmdb_details(tmdb_id, 'tv')
            except Exception as exc:
                logger.warning("TMDB lookup failed for tv %s: %s", tmdb_id, exc)
                show = {}
            nav_active = _nav_section(show, 'tv')

            return render_template('season_details.html',
                                 series=series_dict,
                                 season=season_info,
                                 imdb_id=imdb_id,
                                 tmdb_id=tmdb_id,
                                 details_unavailable=not season_data,
                                 next_episode=_tmdb_next_episode(show),
                                 nav_active=nav_active)

        return "Season details are unavailable for this series", 404
    except Exception as e:
        logger.error(f" in season_episodes: {e}")
        return f"Error: {e}", 500

@app.route('/watch/series/<imdb_id>/<int:season_number>/<int:episode_number>')
def watch_episode(imdb_id, season_number, episode_number):
    """Watch a specific episode"""
    try:
        # Fetch series details from database
        with _user_db() as db_service:
            series = db_service.get_tvshow_by_imdb_id(imdb_id)
        
        if not series:
            # If not in database, try to fetch from TMDB using IMDB ID
            find_url = f"{api_config.TMDB_BASE_URL}/find/{imdb_id}"
            params = {'external_source': 'imdb_id'}
            params_str = str(params)
            find_data = get_cached_tmdb_data(find_url, params_str)
            
            tv_results = find_data.get('tv_results', [])
            if not tv_results:
                return "Series not found", 404
            
            tmdb_id = tv_results[0].get('id')
            title = tv_results[0].get('name')
        else:
            tmdb_id = series.tmdb_id
            title = series.title
        
        # Generate multiple embed sources using config
        embed_sources = get_embed_sources('episode', tmdb_id or imdb_id, season_number, episode_number)
        embed_sources = add_emnex_source(embed_sources, tmdb_id, 'tv', season_number, episode_number)
        embed_sources = add_anipub_source(embed_sources, tmdb_id, 'tv', season_number, episode_number)
        embed_url = embed_sources[0] if embed_sources else ""

        next_episode = _next_tmdb_episode_coordinates(tmdb_id, season_number, episode_number) if tmdb_id else (
            season_number, episode_number + 1)
        next_episode_url = (
            f'/watch/series/{imdb_id}/{next_episode[0]}/{next_episode[1]}' if next_episode else None
        )

        return render_template('player.html',
                             embed_url=embed_url,
                             embed_sources=embed_sources,
                             source_names=source_names(embed_sources),
                             title=f"{title} - S{season_number}E{episode_number}",
                             series_title=title,
                             type='episode',
                             imdb_id=imdb_id,
                             tmdb_id=tmdb_id,
                             next_episode_url=next_episode_url,
                             season=season_number,
                             episode=episode_number)
    except Exception as e:
        logger.error(f"Error in watch_episode: {e}")
        return f"Error: {e}", 500

@app.route('/css/<filename>')
def serve_css(filename):
    """Serve CSS files with caching headers"""
    try:
        response = send_from_directory(server_config.CSS_FOLDER, filename)
        # Add caching headers for better performance
        response.headers['Cache-Control'] = 'public, max-age=86400'
        return response
    except Exception as e:
        logger.error(f"Error serving CSS {filename}: {e}")
        abort(404)

@app.route('/poster/<media_type>/<int:tmdb_id>')
def get_poster(media_type, tmdb_id):
    """Serve poster image with caching"""
    if not api_config.TMDB_ACCESS_TOKEN:
        svg = '''<svg width="300" height="450" xmlns="http://www.w3.org/2000/svg">
        <rect width="300" height="450" fill="#333"/>
        <text x="150" y="225" text-anchor="middle" fill="white" font-size="20">No Poster</text>
        </svg>'''
        return Response(svg, mimetype='image/svg+xml')
    
    key = f"{media_type}_{tmdb_id}"
    poster_path = cache_manager.get('posters', key, cache_config.POSTER)
    
    # If not in cache, try to get from database
    if not poster_path:
        try:
            with _user_db() as db_service:
                if media_type == 'movie':
                    db_item = db_service.get_movie_by_tmdb_id(tmdb_id)
                else:
                    db_item = db_service.get_tvshow_by_tmdb_id(tmdb_id)
                
                if db_item and hasattr(db_item, 'poster_path') and db_item.poster_path:
                    poster_path = db_item.poster_path
                    cache_manager.set('posters', key, poster_path)
        except Exception as e:
            logger.error(f"Error fetching poster from database: {e}")

    # Titles watched but not in the local catalog (e.g. anime opened from TMDB): ask TMDB
    if not poster_path:
        try:
            poster_path = (_tmdb_details(tmdb_id, media_type) or {}).get('poster_path')
            if poster_path:
                cache_manager.set('posters', key, poster_path)
        except Exception as e:
            logger.error(f"Error fetching poster from TMDB for {media_type}/{tmdb_id}: {e}")

    if not poster_path:
        abort(404)

    return _redirect_to_image(tmdb_poster_url(poster_path))

@app.route('/backdrop/<media_type>/<int:tmdb_id>')
def get_backdrop(media_type, tmdb_id):
    """Serve backdrop image with caching"""
    if not api_config.TMDB_ACCESS_TOKEN:
        svg = '''<svg width="500" height="281" xmlns="http://www.w3.org/2000/svg">
        <rect width="500" height="281" fill="#333"/>
        <text x="250" y="140" text-anchor="middle" fill="white" font-size="20">No Backdrop</text>
        </svg>'''
        return Response(svg, mimetype='image/svg+xml')
    
    key = f"{media_type}_{tmdb_id}"
    backdrop_path = cache_manager.get('backdrops', key, cache_config.BACKDROP)
    
    # If not in cache, try to get from database first
    if not backdrop_path:
        try:
            with _user_db() as db_service:
                if media_type == 'movie':
                    db_item = db_service.get_movie_by_tmdb_id(tmdb_id)
                else:
                    db_item = db_service.get_tvshow_by_tmdb_id(tmdb_id)
                
                if db_item and hasattr(db_item, 'backdrop_path') and db_item.backdrop_path:
                    backdrop_path = db_item.backdrop_path
                    cache_manager.set('backdrops', key, backdrop_path)
        except Exception as e:
            logger.error(f"Error fetching backdrop from database: {e}")
    
    # If still not found, try to fetch from TMDB API
    if not backdrop_path:
        try:
            headers = {
                "Authorization": f"Bearer {api_config.TMDB_ACCESS_TOKEN}",
                "accept": "application/json"
            }
            tmdb_url = f"https://api.themoviedb.org/3/{media_type}/{tmdb_id}"
            response = requests.get(tmdb_url, headers=headers, timeout=api_config.REQUEST_TIMEOUT)
            
            if response.ok:
                data = response.json()
                backdrop_path = data.get('backdrop_path')
                
                if backdrop_path:
                    # Cache the backdrop path
                    cache_manager.set('backdrops', key, backdrop_path)
                else:
                    # No backdrop available, return placeholder
                    logger.warning(f"No backdrop available for {media_type}/{tmdb_id}")
                    svg = '''<svg width="500" height="281" xmlns="http://www.w3.org/2000/svg">
                    <rect width="500" height="281" fill="#333"/>
                    <text x="250" y="140" text-anchor="middle" fill="white" font-size="16">No Backdrop Available</text>
                    </svg>'''
                    return Response(svg, mimetype='image/svg+xml')
            else:
                # TMDB API error, return placeholder
                logger.warning(f"TMDB API error for {media_type}/{tmdb_id}: {response.status_code}")
                svg = '''<svg width="500" height="281" xmlns="http://www.w3.org/2000/svg">
                <rect width="500" height="281" fill="#333"/>
                <text x="250" y="140" text-anchor="middle" fill="white" font-size="16">Backdrop Unavailable</text>
                </svg>'''
                return Response(svg, mimetype='image/svg+xml')
        except Exception as e:
            logger.error(f"Error fetching backdrop metadata from TMDB: {e}")
            # Return placeholder instead of aborting
            svg = '''<svg width="500" height="281" xmlns="http://www.w3.org/2000/svg">
            <rect width="500" height="281" fill="#333"/>
            <text x="250" y="140" text-anchor="middle" fill="white" font-size="16">Backdrop Error</text>
            </svg>'''
            return Response(svg, mimetype='image/svg+xml')
    
    return _redirect_to_image(tmdb_backdrop_url(backdrop_path))


def _redirect_to_image(image_url: str) -> Response:
    """Send the browser to TMDB's image servers.

    Copying the image through HomeFlix meant downloading it from TMDB and then
    uploading it through the home connection and the tunnel for every visitor.
    Browsers keep the redirect for a day, so a repeat visit skips HomeFlix entirely.
    """
    response = redirect(image_url, code=302)
    response.headers['Cache-Control'] = 'private, max-age=86400'
    return response

def search_tmdb_movies(query, page=1, limit=15):
    """Search movies using TMDB API"""
    try:
        url = f"{api_config.TMDB_BASE_URL}/search/movie"
        params = {'query': query, 'page': page}
        data = get_cached_tmdb_data(url, str(params))
        movies = data.get('results', [])[:limit]
        filtered_movies = []
        for movie in movies:
            movie['tmdb_id'] = movie['id']
            # Get IMDB ID
            imdb_id = get_imdb_id(movie['tmdb_id'], 'movie')
            if imdb_id:  # Only include movies with IMDB IDs
                movie['imdb_id'] = imdb_id
                # Build poster URL directly
                movie['poster_url'] = tmdb_poster_url(movie.get('poster_path'))
                movie['backdrop_url'] = tmdb_backdrop_url(movie.get('backdrop_path'))
                movie['quality'] = 'HD'  # Default
                # Cache the poster path if available
                if movie.get('poster_path'):
                    cache_manager.set('posters', f"movie_{movie['tmdb_id']}", movie['poster_path'])
                if movie.get('backdrop_path'):
                    cache_manager.set('backdrops', f"movie_{movie['tmdb_id']}", movie['backdrop_path'])
                filtered_movies.append(movie)
        return filtered_movies
    except Exception as e:
        logger.error(f" searching TMDB movies: {e}")
        return []

def search_tmdb_series(query, page=1, limit=15):
    """Search TV series using TMDB API"""
    try:
        url = f"{api_config.TMDB_BASE_URL}/search/tv"
        params = {'query': query, 'page': page}
        data = get_cached_tmdb_data(url, str(params))
        series = data.get('results', [])[:limit]
        filtered_series = []
        for show in series:
            title = show.get('title') or show.get('name') or show.get('original_name')
            if not title:
                continue
            show['title'] = title
            show['tmdb_id'] = show['id']
            # Get IMDB ID
            imdb_id = get_imdb_id(show['tmdb_id'], 'tv')
            if imdb_id:  # Only include series with IMDB IDs
                show['imdb_id'] = imdb_id
                # Build poster URL directly
                show['poster_url'] = tmdb_poster_url(show.get('poster_path'))
                show['backdrop_url'] = tmdb_backdrop_url(show.get('backdrop_path'))
                # Cache the poster path if available
                if show.get('poster_path'):
                    cache_manager.set('posters', f"tv_{show['tmdb_id']}", show['poster_path'])
                if show.get('backdrop_path'):
                    cache_manager.set('backdrops', f"tv_{show['tmdb_id']}", show['backdrop_path'])
                filtered_series.append(show)
        return filtered_series
    except Exception as e:
        logger.error(f" searching TMDB series: {e}")
        return []

@lru_cache(maxsize=500)
def get_imdb_id(tmdb_id: int, media_type: str) -> Optional[str]:
    """
    Get IMDB ID from TMDB ID with caching
    
    Args:
        tmdb_id: TMDB ID
        media_type: 'movie' or 'tv'
        
    Returns:
        IMDB ID or None if not found
    """
    try:
        url = f"{api_config.TMDB_BASE_URL}/{media_type}/{tmdb_id}/external_ids"
        data = get_cached_tmdb_data(url, "")
        return data.get('imdb_id')
    except Exception as e:
        logger.error(f"Error getting IMDB ID for {tmdb_id}: {e}")
        return None

@lru_cache(maxsize=200)
def get_movie_details(imdb_id: str) -> Optional[Dict[str, Any]]:
    """
    Get movie details from TMDB by IMDB ID with caching
    
    Args:
        imdb_id: IMDB ID
        
    Returns:
        Movie details dictionary or None
    """
    try:
        url = f"{api_config.TMDB_BASE_URL}/find/{imdb_id}"
        params_str = str({'external_source': 'imdb_id'})
        data = get_cached_tmdb_data(url, params_str)
        
        if data.get('movie_results'):
            movie = data['movie_results'][0]
            movie['tmdb_id'] = movie['id']
            return movie
        return None
    except Exception as e:
        logger.error(f"Error getting movie details for {imdb_id}: {e}")
        return None


@lru_cache(maxsize=200)
def get_series_details(imdb_id: str) -> Optional[Dict[str, Any]]:
    """
    Get series details from TMDB by IMDB ID with caching
    
    Args:
        imdb_id: IMDB ID
        
    Returns:
        Series details dictionary or None
    """
    try:
        url = f"{api_config.TMDB_BASE_URL}/find/{imdb_id}"
        params_str = str({'external_source': 'imdb_id'})
        data = get_cached_tmdb_data(url, params_str)
        
        if data.get('tv_results'):
            series = data['tv_results'][0]
            series['tmdb_id'] = series['id']
            return series
        return None
    except Exception as e:
        logger.error(f"Error getting series details for {imdb_id}: {e}")
        return None


# TMDB extras fetched with a title's details in one call. The details pages and
# /api/title_info pass the same params, so they share one cache entry per title.
MOVIE_DETAILS_APPEND = {'append_to_response': 'credits,release_dates,videos,recommendations,similar'}
TV_DETAILS_APPEND = {'append_to_response': 'credits,content_ratings,videos,recommendations,similar'}


def _pick_trailer_key(details: Dict[str, Any]) -> Optional[str]:
    """
    Pick the best YouTube trailer from TMDB details fetched with append_to_response=videos

    Returns:
        YouTube video key, or None if TMDB has no trailer or teaser
    """
    videos = [
        video for video in details.get('videos', {}).get('results', [])
        if video.get('site') == 'YouTube' and video.get('key') and video.get('type') in ('Trailer', 'Teaser')
    ]
    if not videos:
        return None
    # Trailers before teasers, official before fan uploads
    videos.sort(key=lambda video: (video.get('type') != 'Trailer', not video.get('official')))
    return videos[0]['key']


def _more_like_this(details: Dict[str, Any], media_type: str, limit: int = 12) -> List[Dict[str, Any]]:
    """
    Get recommended titles from TMDB details fetched with append_to_response=recommendations,similar

    Only titles in our database are kept, so every card links to a page that works.

    Args:
        details: TMDB details response
        media_type: 'movie' or 'tv'
        limit: Maximum number of titles
    """
    own_id = details.get('id')
    tmdb_ids = []
    for section in ('recommendations', 'similar'):
        for result in details.get(section, {}).get('results', []):
            if result.get('id') and result['id'] != own_id and result['id'] not in tmdb_ids:
                tmdb_ids.append(result['id'])
    if not tmdb_ids:
        return []

    try:
        with _user_db() as db_service:
            if media_type == 'movie':
                items = db_service.get_movies_by_tmdb_ids(tmdb_ids)
            else:
                items = db_service.get_tvshows_by_tmdb_ids(tmdb_ids)
    except Exception as e:
        logger.error(f"Error loading More Like This for {media_type} {own_id}: {e}")
        return []
    # Cards need a poster to look right
    return [item for item in items if item.get('poster_url')][:limit]

@app.route('/api/next_episode/<imdb_id>/<int:season>/<int:episode>')
def get_next_episode(imdb_id, season, episode):
    """Get next episode information for series"""
    try:
        # Get series details to check total episodes
        series_details = get_series_details(imdb_id)
        if not series_details:
            return jsonify({'has_next': False})
        
        tmdb_id = series_details.get('tmdb_id')
        if not tmdb_id:
            return jsonify({'has_next': False})
        
        # Get season details to check episode count
        url = f"{api_config.TMDB_BASE_URL}/tv/{tmdb_id}/season/{season}"
        season_data = get_cached_tmdb_data(url, "")
        
        total_episodes = len(season_data.get('episodes', []))
        next_episode = episode + 1
        next_season = season
        
        # Check if there's a next episode in current season
        if next_episode <= total_episodes:
            # Next episode exists in current season
            episode_data = season_data['episodes'][next_episode - 1]  # 0-indexed
            
            return jsonify({
                'has_next': True,
                'next_season': next_season,
                'next_episode': next_episode,
                'next_title': episode_data.get('name', f'Episode {next_episode}'),
                'next_overview': episode_data.get('overview', ''),
                'next_still_path': f"{api_config.TMDB_IMAGE_BASE_URL}{episode_data['still_path']}" if episode_data.get('still_path') else None
            })
        else:
            # Check if there's a next season
            next_season = season + 1
            try:
                url = f"{api_config.TMDB_BASE_URL}/tv/{tmdb_id}/season/{next_season}"
                next_season_data = get_cached_tmdb_data(url, "")
                
                if next_season_data.get('episodes'):
                    first_episode = next_season_data['episodes'][0]
                    return jsonify({
                        'has_next': True,
                        'next_season': next_season,
                        'next_episode': 1,
                        'next_title': first_episode.get('name', 'Episode 1'),
                        'next_overview': first_episode.get('overview', ''),
                        'next_still_path': f"{api_config.TMDB_IMAGE_BASE_URL}{first_episode['still_path']}" if first_episode.get('still_path') else None
                    })
            except:
                pass
        
        return jsonify({'has_next': False})
        
    except Exception as e:
        logger.error(f"Error getting next episode for {imdb_id} S{season}E{episode}: {e}")
        return jsonify({'has_next': False})

@app.route('/api/title_info/<kind>/<imdb_id>')
def api_title_info(kind, imdb_id):
    """Compact details for the More Info popup on title cards and the hero banner"""
    if kind not in ('movie', 'series'):
        return jsonify({'success': False, 'error': "kind must be 'movie' or 'series'"}), 400
    
    try:
        with _user_db() as db_service:
            if kind == 'movie':
                title = db_service.get_movie_by_imdb_id(imdb_id)
            else:
                title = db_service.get_tvshow_by_imdb_id(imdb_id)
            in_my_list = any(item.get('id') == imdb_id for item in db_service.get_my_list())
        
        if not title:
            return jsonify({'success': False, 'error': 'Title not found'}), 404
        
        info = title.to_dict()
        info['type'] = kind
        info['in_my_list'] = in_my_list
        info['genres'] = info.get('genres') or []
        info['cast'] = []
        info['trailer_key'] = None
        
        if title.tmdb_id:
            if kind == 'movie':
                url = f"{api_config.TMDB_BASE_URL}/movie/{title.tmdb_id}"
                details = get_cached_tmdb_data(url, str(MOVIE_DETAILS_APPEND))
                info['runtime'] = details.get('runtime')
            else:
                url = f"{api_config.TMDB_BASE_URL}/tv/{title.tmdb_id}"
                details = get_cached_tmdb_data(url, str(TV_DETAILS_APPEND))
                info['number_of_seasons'] = details.get('number_of_seasons') or info.get('number_of_seasons')
                info['next_episode'] = _tmdb_next_episode(details)
            
            info['overview'] = details.get('overview') or info.get('overview')
            info['tagline'] = details.get('tagline', '')
            info['genres'] = [genre['name'] for genre in details.get('genres', []) if genre.get('name')] or info['genres']
            info['cast'] = [person['name'] for person in details.get('credits', {}).get('cast', [])[:5] if person.get('name')]
            info['trailer_key'] = _pick_trailer_key(details)
        
        return jsonify({'success': True, 'item': info})
    except Exception as e:
        logger.error(f"Error loading title info for {kind} {imdb_id}: {e}")
        return jsonify({'success': False, 'error': str(e)}), 500

@app.route('/api/search_suggestions')
def search_suggestions():
    """Get search suggestions as user types - ULTRA FAST FTS search"""
    query = request.args.get('q', '').strip()
    if not query or len(query) < 2:
        return jsonify({'results': []})
    
    # For very short queries (2 chars), require exact start match for speed
    if len(query) == 2:
        per_page = 2  # Reduce results for very short queries
    else:
        per_page = 3
    
    try:
        suggestions = []
        
        # Search local database using FTS for instant results
        with _user_db() as db_service:
            movies = db_service.search_movies(query, page=1, per_page=per_page)
            series = db_service.search_tvshows(query, page=1, per_page=per_page)

        movies = _merge_search_results(search_tmdb_movies(query, limit=per_page), movies)
        series = _merge_search_results(search_tmdb_series(query, limit=per_page), series)
        
        # Add movies to suggestions
        for movie in movies:
            suggestions.append({
                'id': movie.get('imdb_id'),
                'title': movie.get('title'),
                'type': 'movie',
                'year': movie.get('release_date', '')[:4] if movie.get('release_date') else '',
                'poster_url': movie.get('poster_url'),
                'url': f"/movie/{movie.get('imdb_id')}"
            })
        
        # Add series to suggestions
        for show in series:
            suggestions.append({
                'id': show.get('imdb_id'),
                'title': show.get('title') or show.get('name') or show.get('original_name'),
                'type': 'series',
                'year': show.get('first_air_date', '')[:4] if show.get('first_air_date') else '',
                'poster_url': show.get('poster_url'),
                'url': f"/series/{show.get('imdb_id')}"
            })
        
        # Sort by relevance: starts-with first, then fuzzy similarity, then alphabetically
        suggestions.sort(key=lambda x: (
            not (x['title'] or '').lower().startswith(query.lower()),
            -title_similarity(query, x['title'] or ''),
            (x['title'] or '').lower()
        ))
        
        return jsonify({'results': suggestions[:6]})
        
    except Exception as e:
        logger.error(f"Error in search_suggestions: {e}")
        return jsonify({'results': []})

def _add_my_list_posters(items: List[Dict[str, Any]]) -> None:
    """Fill the poster of My List items that aren't in the library (anime) from TMDB (cached)"""
    for item in items:
        if item.get('poster_url') or not item.get('tmdb_id'):
            continue
        kind = 'movie' if item.get('type') == 'movie' else 'tv'
        try:
            details = get_cached_tmdb_data(f"{api_config.TMDB_BASE_URL}/{kind}/{item['tmdb_id']}", "")
            item['poster_url'] = tmdb_poster_url(details.get('poster_path'))
        except Exception as e:
            logger.warning(f"No poster for My List item {kind}/{item.get('tmdb_id')}: {e}")


@app.route('/api/my-list', methods=['GET', 'POST'])
def api_my_list():
    """Get My List items or add/remove items via AJAX"""
    if request.method == 'GET':
        # Get My List items
        try:
            with _user_db() as db_service:
                my_list = db_service.get_my_list()
            _add_my_list_posters(my_list)
            
            return jsonify({
                'success': True,
                'items': my_list
            })
        except Exception as e:
            logger.error(f"Error fetching My List: {e}")
            return jsonify({
                'success': False,
                'error': str(e),
                'items': []
            }), 500
    
    elif request.method == 'POST':
        # Add or remove item from My List
        try:
            data = request.get_json(silent=True) or {}
            action = data.get('action')
            media_type = data.get('type')
            media_id = data.get('id')
            tmdb_id = data.get('tmdb_id')
            title = data.get('title')
            
            if not all([action, media_type, media_id]):
                return jsonify({
                    'success': False,
                    'error': 'Missing required fields'
                }), 400
            
            with _user_db() as db_service:
                if action == 'add':
                    item, added = db_service.add_to_my_list(media_type, media_id, tmdb_id, title)
                    return jsonify({
                        'success': True,
                        'action': 'added',
                        'message': f'Added to My List'
                    })
                elif action == 'remove':
                    removed = db_service.remove_from_my_list(media_type, media_id)
                    return jsonify({
                        'success': True,
                        'action': 'removed',
                        'message': f'Removed from My List'
                    })
                else:
                    return jsonify({
                        'success': False,
                        'error': 'Invalid action'
                    }), 400
        
        except Exception as e:
            logger.error(f"Error updating My List: {e}")
            return jsonify({
                'success': False,
                'error': str(e)
            }), 500

@app.route('/api/series_watch_status/<imdb_id>')
def api_series_watch_status(imdb_id):
    """Get watch status for all episodes in a series"""
    try:
        with _user_db() as db_service:
            watch_status = db_service.get_series_watch_status(imdb_id)
        
        return jsonify({
            'success': True,
            'watched_by_season': watch_status.get('watched_by_season', {}),
            'total_watched': watch_status.get('total_watched', 0)
        })
    except Exception as e:
        logger.error(f"Error fetching series watch status for {imdb_id}: {e}")
        return jsonify({
            'success': False,
            'error': str(e),
            'watched_by_season': {},
            'total_watched': 0
        }), 500

@app.route('/api/season_watch_status/<imdb_id>/<int:season_number>')
def api_season_watch_status(imdb_id, season_number):
    """Get watch status for all episodes in a season"""
    try:
        with _user_db() as db_service:
            watch_status = db_service.get_season_watch_status(imdb_id, season_number)
        
        return jsonify({
            'success': True,
            'watched_episodes': watch_status.get('watched_episodes', []),
            'watched_count': watch_status.get('watched_count', 0)
        })
    except Exception as e:
        logger.error(f"Error fetching season watch status for {imdb_id} S{season_number}: {e}")
        return jsonify({
            'success': False,
            'error': str(e),
            'watched_episodes': [],
            'watched_count': 0
        }), 500

@app.route('/api/watch_progress', methods=['POST'])
def api_watch_progress():
    """Save watch progress for continue watching feature"""
    try:
        data = request.get_json(silent=True) or {}
        media_type = data.get('type')
        media_id = data.get('id')
        progress_seconds = data.get('progress', 0)
        duration_seconds = data.get('duration', 0)
        title = data.get('title', 'Unknown')
        tmdb_id = data.get('tmdb_id')
        season = data.get('season')
        episode = data.get('episode')
        poster_path = data.get('poster_path')
        
        if not all([media_type, media_id]):
            return jsonify({
                'success': False,
                'error': 'Missing required fields'
            }), 400
        
        with _user_db() as db_service:
            watch_history = db_service.save_watch_progress(
                media_type=media_type,
                media_id=media_id,
                progress_seconds=progress_seconds,
                duration_seconds=duration_seconds,
                title=title,
                tmdb_id=tmdb_id,
                season_number=season,
                episode_number=episode,
                poster_path=poster_path
            )
            
            # Calculate progress percentage
            progress_percent = (progress_seconds / duration_seconds * 100) if duration_seconds > 0 else 0
            is_completed = progress_percent >= 95
        
        return jsonify({
            'success': True,
            'message': 'Progress saved',
            'progress_percent': round(progress_percent, 2),
            'is_completed': is_completed
        })
    except Exception as e:
        logger.error(f"Error saving watch progress: {e}")
        return jsonify({
            'success': False,
            'error': str(e)
        }), 500

@app.route('/api/watch_progress/<media_type>/<media_id>', methods=['GET'])
def get_watch_progress_api(media_type, media_id):
    """Get watch progress for specific content"""
    try:
        season = request.args.get('season', type=int)
        episode = request.args.get('episode', type=int)
        
        with _user_db() as db_service:
            watch_record = db_service.get_watch_progress(
                media_type=media_type,
                media_id=media_id,
                season=season,
                episode=episode
            )
            
            if watch_record:
                return jsonify({
                    'success': True,
                    'progress': watch_record
                })
            else:
                return jsonify({
                    'success': True,
                    'progress': None
                })
        
    except Exception as e:
        logger.error(f"Error getting watch progress: {e}")
        return jsonify({'error': str(e)}), 500

@app.route('/api/mark_watched', methods=['POST'])
def api_mark_watched():
    """Mark an item as watched or unmark it"""
    try:
        data = request.get_json(silent=True) or {}
        action = data.get('action', 'mark')  # 'mark' or 'unmark'
        media_type = data.get('type')
        media_id = data.get('id')
        tmdb_id = data.get('tmdb_id')
        title = data.get('title', 'Unknown')
        season = data.get('season')
        episode = data.get('episode')
        
        if not all([media_type, media_id]):
            return jsonify({
                'success': False,
                'error': 'Missing required fields'
            }), 400
        
        with _user_db() as db_service:
            if action == 'mark':
                success = db_service.mark_as_watched(
                    media_type=media_type,
                    media_id=media_id,
                    tmdb_id=tmdb_id,
                    title=title,
                    season=season,
                    episode=episode
                )
                message = 'Marked as watched'
            else:  # unmark
                success = db_service.unmark_as_watched(
                    media_type=media_type,
                    media_id=media_id,
                    season=season,
                    episode=episode
                )
                message = 'Unmarked as watched'
        
        return jsonify({
            'success': success,
            'message': message,
            'is_watched': action == 'mark'
        })
    except Exception as e:
        logger.error(f"Error marking watched status: {e}")
        return jsonify({
            'success': False,
            'error': str(e)
        }), 500

@app.route('/api/unmark_watched', methods=['POST'])
def api_unmark_watched():
    """Unmark an item as watched (dedicated endpoint)"""
    try:
        data = request.get_json(silent=True) or {}
        media_type = data.get('type')
        media_id = data.get('id') or data.get('imdb_id')
        season = data.get('season')
        episode = data.get('episode')
        
        if not all([media_type, media_id]):
            return jsonify({
                'success': False,
                'error': 'Missing required fields'
            }), 400
        
        with _user_db() as db_service:
            success = db_service.unmark_as_watched(
                media_type=media_type,
                media_id=media_id,
                season=season,
                episode=episode
            )
        
        return jsonify({
            'success': success,
            'message': 'Unmarked as watched',
            'is_watched': False
        })
    except Exception as e:
        logger.error(f"Error unmarking watched status: {e}")
        return jsonify({
            'success': False,
            'error': str(e)
        }), 500

@app.route('/api/mark_season_watched', methods=['POST'])
def mark_season_as_watched_api():
    """Mark entire season as watched"""
    try:
        data = request.get_json(silent=True) or {}
        media_id = data.get('id') or data.get('imdb_id')
        tmdb_id = data.get('tmdb_id')
        series_title = data.get('title', 'Unknown')
        season_number = data.get('season_number')
        episode_count = data.get('episode_count')
        
        if not media_id or not season_number or not episode_count:
            return jsonify({'error': 'Missing required fields'}), 400
        
        with _user_db() as db_service:
            success = db_service.mark_season_as_watched(
                media_id=media_id,
                tmdb_id=tmdb_id,
                series_title=series_title,
                season_number=season_number,
                episode_count=episode_count
            )
            
            if success:
                logger.info(f"Marked season {season_number} as watched: {series_title}")
            
            return jsonify({'success': success})
        
    except Exception as e:
        logger.error(f"Error marking season as watched: {e}")
        return jsonify({'error': str(e)}), 500


@app.route('/api/unmark_season_watched', methods=['POST'])
def unmark_season_as_watched_api():
    """Remove watched marks from entire season"""
    try:
        data = request.get_json(silent=True) or {}
        media_id = data.get('id') or data.get('imdb_id')
        season_number = data.get('season_number')
        
        if not media_id or not season_number:
            return jsonify({'error': 'Missing required fields'}), 400
        
        with _user_db() as db_service:
            success = db_service.unmark_season_as_watched(
                media_id=media_id,
                season_number=season_number
            )
            
            return jsonify({'success': success})
        
    except Exception as e:
        logger.error(f"Error unmarking season as watched: {e}")
        return jsonify({'error': str(e)}), 500


@app.route('/api/mark_series_watched', methods=['POST'])
def mark_series_as_watched_api():
    """Mark entire series as watched"""
    try:
        data = request.get_json(silent=True) or {}
        media_id = data.get('id') or data.get('imdb_id')
        tmdb_id = data.get('tmdb_id')
        series_title = data.get('title', 'Unknown')
        seasons_data = data.get('seasons', [])
        
        if not media_id or not seasons_data:
            return jsonify({'error': 'Missing required fields'}), 400
        
        with _user_db() as db_service:
            success = db_service.mark_series_as_watched(
                media_id=media_id,
                tmdb_id=tmdb_id,
                series_title=series_title,
                seasons_data=seasons_data
            )
            
            if success:
                logger.info(f"Marked entire series as watched: {series_title}")
            
            return jsonify({'success': success})
        
    except Exception as e:
        logger.error(f"Error marking series as watched: {e}")
        return jsonify({'error': str(e)}), 500


@app.route('/api/unmark_series_watched', methods=['POST'])
def unmark_series_as_watched_api():
    """Remove watched marks from entire series"""
    try:
        data = request.get_json(silent=True) or {}
        media_id = data.get('id') or data.get('imdb_id')
        
        if not media_id:
            return jsonify({'error': 'Missing required fields'}), 400
        
        with _user_db() as db_service:
            success = db_service.unmark_series_as_watched(media_id=media_id)
            
            return jsonify({'success': success})
        
    except Exception as e:
        logger.error(f"Error unmarking series as watched: {e}")
        return jsonify({'error': str(e)}), 500

@app.route('/api/watched_status/<media_type>/<media_id>')
def api_watched_status(media_type, media_id):
    """Check if an item is marked as watched"""
    try:
        season = request.args.get('season', type=int)
        episode = request.args.get('episode', type=int)
        
        with _user_db() as db_service:
            is_watched = db_service.is_marked_watched(
                media_type=media_type,
                media_id=media_id,
                season=season,
                episode=episode
            )
        
        return jsonify({
            'success': True,
            'is_watched': is_watched
        })
    except Exception as e:
        logger.error(f"Error checking watched status for {media_type}/{media_id}: {e}")
        return jsonify({
            'success': False,
            'error': str(e),
            'is_watched': False
        }), 500

@app.route('/api/clear_watch_progress', methods=['POST'])
def api_clear_watch_progress():
    """Clear watch progress for an item (remove from Continue Watching)"""
    try:
        data = request.get_json(silent=True) or {}
        media_type = data.get('type')
        media_id = data.get('id')
        
        if not all([media_type, media_id]):
            return jsonify({
                'success': False,
                'error': 'Missing required fields'
            }), 400
        
        with _user_db() as db_service:
            success = db_service.clear_watch_progress(media_type, media_id)
        
        return jsonify({
            'success': success,
            'message': 'Watch progress cleared'
        })
    except Exception as e:
        logger.error(f"Error clearing watch progress: {e}")
        return jsonify({
            'success': False,
            'error': str(e)
        }), 500

@app.route('/api/filter')
def api_filter_content():
    """
    API endpoint to filter content by type and/or genre
    Query params:
        - type: 'movie' or 'series' (required)
        - genre: genre name (optional, e.g., 'Action', 'Comedy')
        - page: page number for pagination (default: 1)
        - limit: number of items to return (default: pagination_config.DEFAULT_PER_PAGE)
    """
    try:
        content_type = request.args.get('type', 'movie')
        genre = request.args.get('genre', None)
        page = request.args.get('page', 1, type=int)
        limit = request.args.get('limit', pagination_config.DEFAULT_PER_PAGE, type=int)
        
        with _user_db() as db_service:
            if content_type == 'movie':
                if genre:
                    # Get movies filtered by genre
                    items = db_service.get_movies_by_genre(genre, page=page, per_page=limit)
                    total_count = db_service.get_total_movies_by_genre(genre)
                else:
                    # Get all movies
                    items = db_service.get_latest_movies(page=page, per_page=limit)
                    total_count = db_service.get_total_movies()
                
                # Format movie data
                results = []
                for movie in items:
                    genres = movie.get('genres', [])
                    if isinstance(genres, str):
                        genres = genres.split(',') if genres else []
                    
                    results.append({
                        'title': movie.get('title', ''),
                        'type': 'movie',
                        'imdb_id': movie.get('imdb_id', ''),
                        'tmdb_id': movie.get('tmdb_id', 0),
                        'poster_url': movie.get('poster_url'),
                        'quality': movie.get('quality', 'HD'),
                        'genres': genres
                    })
                
            else:  # series
                if genre:
                    # Get TV shows filtered by genre
                    items = db_service.get_tvshows_by_genre(genre, page=page, per_page=limit)
                    total_count = db_service.get_total_tvshows_by_genre(genre)
                else:
                    # Get all TV shows
                    items = db_service.get_latest_tvshows(page=page, per_page=limit)
                    total_count = db_service.get_total_tvshows()
                
                # Format series data
                results = []
                for show in items:
                    genres = show.get('genres', [])
                    if isinstance(genres, str):
                        genres = genres.split(',') if genres else []
                    
                    results.append({
                        'title': show.get('title', ''),
                        'type': 'series',
                        'imdb_id': show.get('imdb_id', ''),
                        'tmdb_id': show.get('tmdb_id', 0),
                        'poster_url': show.get('poster_url'),
                        'quality': 'Series',
                        'genres': genres
                    })
            
            return jsonify({
                'success': True,
                'items': results,
                'total': total_count,
                'type': content_type,
                'genre': genre,
                'page': page,
                'limit': limit,
                'has_more': (page * limit) < total_count
            })
            
    except Exception as e:
        logger.error(f"Error filtering content: {e}")
        return jsonify({
            'success': False,
            'error': str(e),
            'items': [],
            'total': 0
        }), 500

if __name__ == '__main__':
    app.run(
        host=server_config.HOST,
        port=server_config.PORT,
        debug=server_config.DEBUG,
        threaded=True
    )
