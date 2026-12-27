"""
Configuration module for centralized settings management
Environment variables and constants in one place
"""
import os
from dataclasses import dataclass
from typing import Optional

from dotenv import load_dotenv

# Read settings such as TMDB_ACCESS_TOKEN from a .env file next to this one
load_dotenv(os.path.join(os.path.dirname(os.path.abspath(__file__)), '.env'))


def env_secret(name: str) -> str:
    """An API key or token from the environment, without the spaces, line breaks or wrapping
    quotes a copy-paste into a hosting dashboard (Vercel) can add: a provider refuses the key
    whole ("Your API token is invalid") when one of them is sent along with it."""
    value = os.getenv(name, '').strip()
    if len(value) >= 2 and value[0] == value[-1] and value[0] in '"\'':
        value = value[1:-1].strip()
    return value


@dataclass
class CacheConfig:
    """Cache duration settings in seconds"""
    TMDB_DATA: int = 3600  # 1 hour
    VIDSRC_DATA: int = 600  # 10 minutes
    POSTER: int = 7200  # 2 hours
    BACKDROP: int = 7200  # 2 hours
    SEARCH_RESULTS: int = 300  # 5 minutes


@dataclass
class APIConfig:
    """API configuration"""
    TMDB_ACCESS_TOKEN: str = os.getenv('TMDB_ACCESS_TOKEN', '')
    TMDB_BASE_URL: str = 'https://api.themoviedb.org/3'
    TMDB_IMAGE_BASE_URL: str = 'https://image.tmdb.org/t/p/w500'
    TMDB_BACKDROP_BASE_URL: str = 'https://image.tmdb.org/t/p/w1280'
    ANILIST_GRAPHQL_URL: str = os.getenv(
        'ANILIST_GRAPHQL_URL', 'https://graphql.anilist.co'
    )
    KITSU_API_BASE_URL: str = os.getenv(
        'KITSU_API_BASE_URL', 'https://kitsu.io/api/edge'
    )
    JIKAN_API_BASE_URL: str = os.getenv(
        'JIKAN_API_BASE_URL', 'https://api.jikan.moe/v4'
    )
    # Free and keyless: next-episode dates (tvmaze_api.py) and the API list page (free_apis.py)
    TVMAZE_API_BASE_URL: str = 'https://api.tvmaze.com'
    FREE_PUBLIC_APIS_URL: str = 'https://www.freepublicapis.com/api/apis'
    EMNEX_ANIME_API_KEY: str = os.getenv('EMNEX_ANIME_API_KEY', '')
    EMNEX_ANIME_BASE_URL: str = os.getenv(
        'EMNEX_ANIME_BASE_URL', 'https://api.emnexanime.site'
    )
    # Arabic subtitles for anime whose stream has none (arabic_subtitles.py); each is optional
    SUBDL_API_KEY: str = os.getenv('SUBDL_API_KEY', '')
    OPENSUBTITLES_API_KEY: str = os.getenv('OPENSUBTITLES_API_KEY', '')
    OPENSUBTITLES_USERNAME: str = os.getenv('OPENSUBTITLES_USERNAME', '')
    OPENSUBTITLES_PASSWORD: str = os.getenv('OPENSUBTITLES_PASSWORD', '')
    DEEPL_API_KEY: str = os.getenv('DEEPL_API_KEY', '')
    FOOTBALL_DATA_API_KEY: str = env_secret('FOOTBALL_DATA_API_KEY')
    # Sportmonks (my.sportmonks.com): when set it is the main source for the Football pages,
    # with football-data.org as the fallback. Token from the Sportmonks dashboard; server-side only
    SPORTMONKS_API_TOKEN: str = env_secret('SPORTMONKS_API_TOKEN')
    API_FOOTBALL_KEY: str = env_secret('API_FOOTBALL_KEY')
    API_FOOTBALL_ENABLED: bool = os.getenv('API_FOOTBALL_ENABLED', 'false').lower() == 'true'
    # ScoreBat's free feed now refuses requests without a developer-plan token (HTTP 403),
    # so the highlights section stays off unless this is set to true
    SCOREBAT_ENABLED: bool = os.getenv('SCOREBAT_ENABLED', 'false').lower() == 'true'
    # ScoreBat developer-plan token; when set, the token feed is used instead of the free feed
    SCOREBAT_TOKEN: str = env_secret('SCOREBAT_TOKEN')

    # Request timeout in seconds
    REQUEST_TIMEOUT: int = 10

    # Optional: checks that an official YouTube video is embeddable and from an approved channel
    YOUTUBE_API_KEY: str = os.getenv('YOUTUBE_API_KEY', '')
    # Approved official channel ids (comma-separated, e.g. a league's or federation's own channel)
    FOOTBALL_YOUTUBE_CHANNEL_IDS: str = os.getenv('FOOTBALL_YOUTUBE_CHANNEL_IDS', '')
    
    # Max retries for failed requests
    MAX_RETRIES: int = 3


def _database_url() -> str:
    url = os.getenv('DATABASE_URL') or 'sqlite:///homeflix.db'
    # Neon and most hosts give postgres:// or postgresql:// links; SQLAlchemy needs the driver named
    for prefix in ('postgres://', 'postgresql://'):
        if url.startswith(prefix):
            return 'postgresql+psycopg://' + url[len(prefix):]
    return url


@dataclass
class DatabaseConfig:
    """Database configuration"""
    URL: str = _database_url()
    ECHO: bool = os.getenv('DB_ECHO', 'false').lower() == 'true'
    POOL_SIZE: int = int(os.getenv('DB_POOL_SIZE', '10'))
    MAX_OVERFLOW: int = int(os.getenv('DB_MAX_OVERFLOW', '20'))
    POOL_RECYCLE: int = 3600  # Recycle connections after 1 hour
    POOL_PRE_PING: bool = True  # Check connection health before using


@dataclass
class ServerConfig:
    """Flask server configuration"""
    HOST: str = os.getenv('FLASK_HOST', '0.0.0.0')
    # Fall back to PORT, which gunicorn_config.py and most hosts use
    PORT: int = int(os.getenv('FLASK_PORT', os.getenv('PORT', '5000')))
    DEBUG: bool = os.getenv('FLASK_ENV', 'production') == 'development'
    THREADED: bool = True

    # Invite code for creating accounts; empty = accounts can only be created from this PC
    PASSWORD: str = os.getenv('HOMEFLIX_PASSWORD', '')
    # Signs the login cookie; empty = a new random key each start (everyone signs in again)
    SECRET_KEY: str = os.getenv('FLASK_SECRET_KEY', '')
    # Usernames (comma-separated) that may manage football stream providers and streams
    ADMIN_USERNAMES: str = os.getenv('ADMIN_USERNAMES', '')
    
    # Static folder paths
    CSS_FOLDER: str = 'public/css'
    STATIC_FOLDER: str = 'public/static'
    TEMPLATE_FOLDER: str = 'templates'


@dataclass
class PaginationConfig:
    """Pagination settings"""
    # Titles per row page and per Load More (20 per row on the home page).
    # The filter API and navigation.js use this too.
    DEFAULT_PER_PAGE: int = 20
    SEARCH_PER_PAGE: int = 15
    MAX_PER_PAGE: int = 50
    TRENDING_LIMIT: int = 20
    TOP_LIST_SIZE: int = 500  # Titles on the /top page, per tab


@dataclass
class SearchConfig:
    """Typo-tolerant (fuzzy) search fallback settings used when Elasticsearch is off"""
    FUZZY_ENABLED: bool = os.getenv('SEARCH_FUZZY_ENABLED', 'true').lower() != 'false'
    FUZZY_MIN_QUERY_LEN: int = int(os.getenv('SEARCH_FUZZY_MIN_QUERY_LEN', '3'))
    FUZZY_MIN_SCORE: float = float(os.getenv('SEARCH_FUZZY_MIN_SCORE', '0.62'))
    FUZZY_MAX_EDIT_DISTANCE: int = int(os.getenv('SEARCH_FUZZY_MAX_EDIT_DISTANCE', '2'))
    FUZZY_MAX_CANDIDATES: int = int(os.getenv('SEARCH_FUZZY_MAX_CANDIDATES', '5000'))
    FUZZY_INDEX_TTL: int = int(os.getenv('SEARCH_FUZZY_INDEX_TTL', '300'))  # cached title list, seconds


# Global config instances
search_config = SearchConfig()
cache_config = CacheConfig()
api_config = APIConfig()
db_config = DatabaseConfig()
server_config = ServerConfig()
pagination_config = PaginationConfig()

# Vercel (it sets VERCEL=1) has no writable disk and runs several copies of the app at once:
# fail with a clear message instead of a database or sign-in error on every page
if os.getenv('VERCEL'):
    missing = [name for name, ok in (
        ('DATABASE_URL (a Postgres address, e.g. Neon)', not db_config.URL.startswith('sqlite')),
        ('FLASK_SECRET_KEY', bool(server_config.SECRET_KEY)),
    ) if not ok]
    if missing:
        raise RuntimeError('Set these in the Vercel project settings: ' + ', '.join(missing))


def get_embed_sources(media_type: str, identifier: str, season: Optional[int] = None, episode: Optional[int] = None) -> list[str]:
    """
    Generate embed source URLs for video players
    
    Args:
        media_type: 'movie', 'tv', or 'episode'
        identifier: TMDB ID or IMDB ID
        season: Season number (for episodes)
        episode: Episode number (for episodes)
    
    Returns:
        List of embed source URLs in priority order

    Checked 2026-11-10 with Fight Club (550) and Breaking Bad S1E1 (1396).
    Removed: xprime.tv and vidsrc.pro (connection reset), fmovies.gd, rivestream.org
    and vidsrc.xyz (domains gone), vidsrc.me (same player as vidsrc.to).
    vidsrc.su played the movie but had no servers for the episode, so it sits lower.
    """
    if media_type == 'movie':
        return [
            f"https://bingeapi.st/embed/movie/{identifier}",
            f"https://embedmaster.link/movie/{identifier}",
            f"https://peachify.net/movie/{identifier}",
            f"https://streamimdb.ru/embed/movie/{identifier}",
            f"https://vidfast.pro/movie/{identifier}?autoPlay=true&nextButton=true&autoNext=true",
            f"https://vidlink.pro/movie/{identifier}",
            f"https://vidrock.net/movie/{identifier}",
            f"https://vixsrc.to/movie/{identifier}",
            f"https://vidsrc.su/embed/movie/{identifier}",
            f"https://vidsrc.to/embed/movie/{identifier}",
            f"https://www.2embed.cc/embed/{identifier}",
            f"https://multiembed.mov/?video_id={identifier}&tmdb=1",
            f"https://autoembed.co/movie/tmdb/{identifier}",
        ]
    elif media_type == 'tv':
        # Sources that need an episode start at S1E1
        return [
            f"https://bingeapi.st/embed/tv/{identifier}/1/1",
            f"https://embedmaster.link/tv/{identifier}/1/1",
            f"https://peachify.net/tv/{identifier}/1/1",
            f"https://streamimdb.ru/embed/tv/{identifier}",
            f"https://vidfast.pro/tv/{identifier}?autoPlay=true&nextButton=true&autoNext=true",
            f"https://vidlink.pro/tv/{identifier}/1/1",
            f"https://vidrock.net/tv/{identifier}/1/1",
            f"https://vixsrc.to/tv/{identifier}/1/1",
            f"https://vidsrc.to/embed/tv/{identifier}",
            f"https://www.2embed.cc/embedtv/{identifier}",
            f"https://multiembed.mov/?video_id={identifier}&tmdb=1&s=1&e=1",
            f"https://autoembed.co/tv/tmdb/{identifier}-1-1",
        ]
    elif media_type == 'episode' and season is not None and episode is not None:
        return [
            f"https://bingeapi.st/embed/tv/{identifier}/{season}/{episode}",
            f"https://embedmaster.link/tv/{identifier}/{season}/{episode}",
            f"https://peachify.net/tv/{identifier}/{season}/{episode}",
            f"https://streamimdb.ru/embed/tv/{identifier}/{season}/{episode}",
            f"https://vidfast.pro/tv/{identifier}/{season}/{episode}?autoPlay=true&nextButton=true&autoNext=true",
            f"https://vidlink.pro/tv/{identifier}/{season}/{episode}",
            f"https://vidrock.net/tv/{identifier}/{season}/{episode}",
            f"https://vixsrc.to/tv/{identifier}/{season}/{episode}",
            f"https://vidsrc.to/embed/tv/{identifier}/{season}/{episode}",
            f"https://www.2embed.cc/embedtv/{identifier}&s={season}&e={episode}",
            f"https://multiembed.mov/?video_id={identifier}&tmdb=1&s={season}&e={episode}",
            f"https://autoembed.co/tv/tmdb/{identifier}-{season}-{episode}",
            f"https://vidsrc.su/embed/tv/{identifier}/{season}/{episode}",
        ]
    return []
