"""Data for the Anime page (templates/anime.html): Japanese animation from TMDB's discover endpoint.

Every TMDB call goes through the `fetch(url, params)` function given to AnimeCatalog, which
media_server.py backs with its hour-long TMDB cache, so the page costs TMDB nothing on repeat visits.
"""
from concurrent.futures import ThreadPoolExecutor
from datetime import date, timedelta
from typing import Any, Callable, Dict, List, Optional

# TMDB genre 16 = Animation; original language Japanese keeps western cartoons out
_ANIME_FILTER = {'with_genres': '16', 'with_original_language': 'ja', 'include_adult': 'false'}

# Genre chips for the Browse section: every TMDB genre but Animation (16), which every anime has.
# TMDB uses different genre IDs for TV and movies. The most watched come first.
TV_GENRES = [
    ('10759', 'Action & Adventure'), ('35', 'Comedy'), ('18', 'Drama'),
    ('10765', 'Fantasy & Sci-Fi'), ('9648', 'Mystery'), ('10751', 'Family'), ('80', 'Crime'),
    ('10762', 'Kids'), ('10768', 'War & Politics'), ('99', 'Documentary'), ('37', 'Western'),
    ('10766', 'Soap'), ('10764', 'Reality'), ('10767', 'Talk'), ('10763', 'News'),
]
MOVIE_GENRES = [
    ('28', 'Action'), ('12', 'Adventure'), ('35', 'Comedy'), ('18', 'Drama'),
    ('14', 'Fantasy'), ('10749', 'Romance'), ('878', 'Science Fiction'), ('9648', 'Mystery'),
    ('10751', 'Family'), ('27', 'Horror'), ('53', 'Thriller'), ('80', 'Crime'),
    ('10402', 'Music'), ('36', 'History'), ('10752', 'War'), ('99', 'Documentary'),
    ('37', 'Western'), ('10770', 'TV Movie'),
]
SORTS = ('popular', 'top', 'new')

_SEASONS = ((1, 'Winter'), (4, 'Spring'), (7, 'Summer'), (10, 'Fall'))


def current_season(today: date) -> Dict[str, str]:
    """The anime broadcast season (Winter Jan-Mar, Spring Apr-Jun, Summer Jul-Sep, Fall Oct-Dec)"""
    start_month, name = [s for s in _SEASONS if s[0] <= today.month][-1]
    start = date(today.year, start_month, 1)
    end = date(today.year + 1, 1, 1) if start_month == 10 else date(today.year, start_month + 3, 1)
    return {'label': f'{name} {today.year}', 'start': start.isoformat(),
            'end': (end - timedelta(days=1)).isoformat()}


class AnimeCatalog:
    def __init__(self, fetch: Callable[[str, Dict[str, Any]], Dict[str, Any]], base_url: str,
                 poster_base: str, backdrop_base: str):
        self._fetch = fetch
        self._base = base_url
        self._poster_base = poster_base
        self._backdrop_base = backdrop_base

    # ---------- TMDB ----------

    def _discover(self, kind: str, page: int = 1, **params) -> Dict[str, Any]:
        return self._fetch(f'{self._base}/discover/{kind}',
                           {**_ANIME_FILTER, **params, 'page': str(page)}) or {}

    def _card(self, raw: Dict[str, Any], kind: str) -> Dict[str, Any]:
        released = raw.get('first_air_date' if kind == 'tv' else 'release_date') or ''
        poster, backdrop = raw.get('poster_path'), raw.get('backdrop_path')
        return {
            'kind': kind,
            'tmdb_id': raw.get('id'),
            'title': raw.get('name' if kind == 'tv' else 'title') or raw.get('original_name') or raw.get('original_title') or '',
            'overview': raw.get('overview') or '',
            'year': released[:4],
            'rating': round(raw.get('vote_average') or 0, 1),
            'poster': f'{self._poster_base}{poster}' if poster else None,
            'backdrop': f'{self._backdrop_base}{backdrop}' if backdrop else None,
            'episode': None,
        }

    def _cards(self, data: Dict[str, Any], kind: str, limit: int = 20) -> List[Dict[str, Any]]:
        return [self._card(r, kind) for r in (data.get('results') or [])[:limit] if r.get('id')]

    def _with_latest_episode(self, card: Dict[str, Any]) -> Dict[str, Any]:
        """Adds the newest aired episode (season, number, air date) from the show's details"""
        details = self._fetch(f"{self._base}/tv/{card['tmdb_id']}", {}) or {}
        last = details.get('last_episode_to_air') or {}
        if last.get('episode_number'):
            card['episode'] = {'season': last.get('season_number') or 1,
                               'number': last['episode_number'],
                               'air_date': last.get('air_date') or ''}
        return card

    # ---------- Page sections ----------

    def home(self, today: Optional[date] = None) -> Dict[str, Any]:
        today = today or date.today()
        season = current_season(today)
        iso_today = today.isoformat()

        # Shows with an episode in the last 8 days, two pages so this season's shows make it in.
        # Kids shows (TMDB genre 10762: Doraemon, Pokémon...) and 1990-era family sitcoms (Chibi Maruko-chan,
        # Crayon Shin-chan) air every week and would fill the row; One Piece (1999) and Conan (1996) stay.
        airing = []
        for page in (1, 2):
            airing += self._cards(self._discover(
                'tv', page, sort_by='popularity.desc', without_genres='10762',
                **{'air_date.gte': (today - timedelta(days=8)).isoformat(), 'air_date.lte': iso_today}), 'tv')
        airing = [c for c in airing if c['year'] >= '1995']
        # One details call per show for its episode number: in parallel, and cached afterwards
        with ThreadPoolExecutor(max_workers=8) as pool:
            airing = list(pool.map(self._with_latest_episode, airing))
        latest_episodes = sorted((c for c in airing if c['episode']),
                                 key=lambda c: c['episode']['air_date'], reverse=True)[:24]

        this_season = self._cards(self._discover(
            'tv', sort_by='popularity.desc',
            **{'first_air_date.gte': season['start'], 'first_air_date.lte': season['end']}), 'tv')
        top_tv = self._cards(self._discover(
            'tv', sort_by='vote_average.desc', **{'vote_count.gte': '300'}), 'tv', limit=10)
        latest_movies = self._cards(self._discover(
            'movie', sort_by='primary_release_date.desc',
            **{'primary_release_date.lte': iso_today, 'vote_count.gte': '5'}), 'movie')
        popular_movies = self._cards(self._discover('movie', sort_by='popularity.desc'), 'movie', limit=10)

        for rank, card in enumerate(top_tv, 1):
            card['rank'] = rank
        for rank, card in enumerate(popular_movies, 1):
            card['rank'] = rank

        # Spotlight: the most popular airing shows that have a wide image to show
        spotlight = [c for c in airing if c['backdrop'] and c['overview']][:6]
        return {
            'season': season,
            'spotlight': spotlight,
            'latest_episodes': latest_episodes,
            'this_season': this_season,
            'top_tv': top_tv,
            'latest_movies': latest_movies,
            'popular_movies': popular_movies,
        }

    def browse(self, kind: str, sort: str, genre: str, page: int,
               today: Optional[date] = None) -> Dict[str, Any]:
        """One page of the Browse grid. kind: 'tv' or 'movie'; sort: one of SORTS."""
        iso_today = (today or date.today()).isoformat()
        date_field = 'first_air_date' if kind == 'tv' else 'primary_release_date'
        params: Dict[str, str] = {}
        if sort == 'top':
            params.update({'sort_by': 'vote_average.desc', 'vote_count.gte': '200'})
        elif sort == 'new':
            params.update({'sort_by': f'{date_field}.desc', f'{date_field}.lte': iso_today, 'vote_count.gte': '5'})
        else:
            params['sort_by'] = 'popularity.desc'
        if genre:
            # Keep Animation (16) and add the chosen genre: a comma means "and" in TMDB's discover
            params['with_genres'] = f'16,{genre}'
        data = self._discover(kind, page, **params)
        return {'items': self._cards(data, kind),
                'has_more': page < min(int(data.get('total_pages') or 0), 500)}
