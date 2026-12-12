from sqlalchemy import create_engine, Column, Integer, String, Text, Float, DateTime, Boolean, JSON, Index, inspect, text
from sqlalchemy.ext.declarative import declarative_base
from sqlalchemy.orm import sessionmaker, scoped_session
from sqlalchemy.pool import QueuePool
from datetime import datetime
from contextlib import contextmanager
from config import db_config, api_config

Base = declarative_base()


def tmdb_poster_url(poster_path):
    """Visitors load images straight from TMDB's servers, not through HomeFlix and the tunnel"""
    return f'{api_config.TMDB_IMAGE_BASE_URL}{poster_path}' if poster_path else None


def tmdb_backdrop_url(backdrop_path):
    return f'{api_config.TMDB_BACKDROP_BASE_URL}{backdrop_path}' if backdrop_path else None


class Movie(Base):
    __tablename__ = 'movies'
    
    id = Column(Integer, primary_key=True)
    imdb_id = Column(String(20), unique=True, index=True, nullable=False)
    tmdb_id = Column(Integer, unique=True, index=True)
    title = Column(String(255), nullable=False, index=True)
    overview = Column(Text)
    release_date = Column(String(20), index=True)  # Index for sorting by date
    year = Column(String(4))
    rating = Column(String(10))
    duration = Column(String(20))
    genres = Column(JSON)
    poster_path = Column(String(255))
    backdrop_path = Column(String(255))
    vote_average = Column(Float)
    vote_count = Column(Integer)
    popularity = Column(Float, index=True)  # Index for sorting by popularity
    quality = Column(String(10), default='HD')
    is_trending = Column(Boolean, default=False, index=True)  # Index for filtering trending
    created_at = Column(DateTime, default=datetime.utcnow)
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)
    
    # Composite indexes for common query patterns
    __table_args__ = (
        Index('idx_movie_trending_popularity', 'is_trending', 'popularity'),
        Index('idx_movie_release_date', 'release_date'),
    )
    
    def to_dict(self):
        return {
            'type': 'movie',  # Add type field
            'imdb_id': self.imdb_id,
            'id': self.imdb_id,  # Add id alias for consistency
            'tmdb_id': self.tmdb_id,
            'title': self.title,
            'overview': self.overview,
            'release_date': self.release_date,
            'year': self.year,
            'rating': self.rating,
            'duration': self.duration,
            'genres': self.genres,
            'poster_url': tmdb_poster_url(self.poster_path),
            'backdrop_url': tmdb_backdrop_url(self.backdrop_path),
            'vote_average': self.vote_average,
            'popularity': self.popularity,
            'quality': self.quality,
            'is_trending': self.is_trending,
        }

class TVShow(Base):
    __tablename__ = 'tvshows'
    
    id = Column(Integer, primary_key=True)
    imdb_id = Column(String(20), unique=True, index=True, nullable=False)
    tmdb_id = Column(Integer, unique=True, index=True)
    title = Column(String(255), nullable=False, index=True)
    overview = Column(Text)
    first_air_date = Column(String(20), index=True)  # Index for sorting by date
    year = Column(String(4))
    rating = Column(String(10))
    number_of_seasons = Column(Integer)
    genres = Column(JSON)
    poster_path = Column(String(255))
    backdrop_path = Column(String(255))
    vote_average = Column(Float)
    vote_count = Column(Integer)
    popularity = Column(Float, index=True)  # Index for sorting by popularity
    is_trending = Column(Boolean, default=False, index=True)  # Index for filtering trending
    created_at = Column(DateTime, default=datetime.utcnow)
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)
    
    # Composite indexes for common query patterns
    __table_args__ = (
        Index('idx_tvshow_trending_popularity', 'is_trending', 'popularity'),
        Index('idx_tvshow_first_air_date', 'first_air_date'),
    )
    
    def to_dict(self):
        return {
            'type': 'series',  # Add type field
            'imdb_id': self.imdb_id,
            'id': self.imdb_id,  # Add id alias for consistency
            'tmdb_id': self.tmdb_id,
            'title': self.title,
            'overview': self.overview,
            'first_air_date': self.first_air_date,
            'year': self.year,
            'rating': self.rating,
            'number_of_seasons': self.number_of_seasons,
            'genres': self.genres,
            'poster_url': tmdb_poster_url(self.poster_path),
            'backdrop_url': tmdb_backdrop_url(self.backdrop_path),
            'vote_average': self.vote_average,
            'popularity': self.popularity,
            'is_trending': self.is_trending,
        }

class User(Base):
    """A person who signs in; My List, watch history and watched marks belong to one user"""
    __tablename__ = 'users'

    id = Column(Integer, primary_key=True)
    username = Column(String(30), unique=True, nullable=False, index=True)  # stored lowercase
    password_hash = Column(String(255), nullable=False)
    created_at = Column(DateTime, default=datetime.utcnow)


class ProviderApiUsage(Base):
    """Shared daily request budget for optional quota-limited sports providers."""
    __tablename__ = 'provider_api_usage'

    provider = Column(String(40), primary_key=True)
    usage_date = Column(String(10), primary_key=True)
    request_count = Column(Integer, nullable=False, default=0)


class MyList(Base):
    __tablename__ = 'my_list'

    id = Column(Integer, primary_key=True)
    user_id = Column(Integer, index=True)
    media_type = Column(String(10), nullable=False, index=True)  # 'movie' or 'series'
    media_id = Column(String(20), nullable=False, index=True)  # imdb_id
    tmdb_id = Column(Integer)
    title = Column(String(255), nullable=False)
    created_at = Column(DateTime, default=datetime.utcnow, index=True)  # Index for sorting
    
    # Composite unique constraint to prevent duplicates
    __table_args__ = (
        Index('idx_mylist_user_type_id', 'user_id', 'media_type', 'media_id', unique=True),
    )
    
    def to_dict(self):
        # Simple dict representation without nested queries
        return {
            'type': self.media_type,
            'id': self.media_id,
            'imdb_id': self.media_id,
            'tmdb_id': self.tmdb_id,
            'title': self.title,
            'created_at': self.created_at.isoformat() if self.created_at else None,
        }


class WatchHistory(Base):
    """Track user's watch history and progress"""
    __tablename__ = 'watch_history'

    id = Column(Integer, primary_key=True)
    user_id = Column(Integer, index=True)
    media_type = Column(String(10), nullable=False, index=True)  # 'movie' or 'series'
    media_id = Column(String(20), nullable=False, index=True)  # imdb_id
    tmdb_id = Column(Integer)
    title = Column(String(255), nullable=False)
    
    # Progress tracking
    progress_seconds = Column(Integer, default=0)  # Current position in seconds
    duration_seconds = Column(Integer, default=0)  # Total duration in seconds
    progress_percent = Column(Float, default=0.0)  # Progress percentage
    
    # Episode tracking (for TV shows)
    season_number = Column(Integer, nullable=True)
    episode_number = Column(Integer, nullable=True)
    
    # Metadata
    poster_path = Column(String(255))
    is_completed = Column(Boolean, default=False)  # Marked as watched if >95% complete
    last_watched = Column(DateTime, default=datetime.utcnow, index=True)  # Index for sorting
    created_at = Column(DateTime, default=datetime.utcnow)
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)
    
    # Composite unique constraint for movies, unique per episode for series
    __table_args__ = (
        Index('idx_watch_history_user_lookup', 'user_id', 'media_type', 'media_id', 'season_number', 'episode_number', unique=True),
        Index('idx_watch_history_last_watched', 'last_watched'),
    )
    
    def _poster_url(self):
        if self.poster_path:
            return self.poster_path if self.poster_path.startswith(('http', '/poster/')) else tmdb_poster_url(self.poster_path)
        return f'/poster/{self.media_type}/{self.tmdb_id}' if self.tmdb_id else None

    def to_dict(self):
        """Convert to dictionary for API responses"""
        result = {
            'type': self.media_type,
            'id': self.media_id,
            'imdb_id': self.media_id,
            'tmdb_id': self.tmdb_id,
            'title': self.title,
            'progress_seconds': self.progress_seconds,
            'duration_seconds': self.duration_seconds,
            'progress_percent': round(self.progress_percent, 2),
            'is_completed': self.is_completed,
            'last_watched': self.last_watched.isoformat() if self.last_watched else None,
            'poster_url': self._poster_url(),
        }
        
        # Add episode info for series
        if self.media_type == 'series' and self.season_number and self.episode_number:
            result['season'] = self.season_number
            result['episode'] = self.episode_number
            result['episode_title'] = f"S{self.season_number}E{self.episode_number}"
        
        return result

class WatchedItems(Base):
    """Track items manually marked as watched by the user"""
    __tablename__ = 'watched_items'

    id = Column(Integer, primary_key=True)
    user_id = Column(Integer, index=True)
    media_type = Column(String(10), nullable=False, index=True)  # 'movie' or 'series'
    media_id = Column(String(20), nullable=False, index=True)  # imdb_id
    tmdb_id = Column(Integer)
    title = Column(String(255), nullable=False)
    
    # Episode tracking (for TV shows)
    season_number = Column(Integer, nullable=True)
    episode_number = Column(Integer, nullable=True)
    
    # Metadata
    marked_at = Column(DateTime, default=datetime.utcnow, index=True)
    created_at = Column(DateTime, default=datetime.utcnow)
    
    # Composite unique constraint for movies, unique per episode for series
    __table_args__ = (
        Index('idx_watched_items_user_lookup', 'user_id', 'media_type', 'media_id', 'season_number', 'episode_number', unique=True),
        Index('idx_watched_items_marked_at', 'marked_at'),
    )
    
    def to_dict(self):
        """Convert to dictionary for API responses"""
        result = {
            'type': self.media_type,
            'id': self.media_id,
            'imdb_id': self.media_id,
            'tmdb_id': self.tmdb_id,
            'title': self.title,
            'marked_at': self.marked_at.isoformat() if self.marked_at else None,
            'is_watched': True
        }
        
        # Add episode info for series
        if self.media_type == 'series' and self.season_number and self.episode_number:
            result['season'] = self.season_number
            result['episode'] = self.episode_number
            result['episode_title'] = f"S{self.season_number}E{self.episode_number}"
        
        return result


class SubtitleTrack(Base):
    """A subtitle file HomeFlix found or made (arabic_subtitles.py), stored as WebVTT.

    Kept so each episode is downloaded or translated only once; served by /subtitles/<id>.vtt.
    """
    __tablename__ = 'subtitle_tracks'

    id = Column(Integer, primary_key=True)
    cache_key = Column(String(255), unique=True, nullable=False, index=True)
    source = Column(String(20), nullable=False)    # 'subdl', 'opensubtitles' or 'deepl'
    language = Column(String(10), nullable=False)  # 'ar'
    label = Column(String(80), nullable=False)     # shown in the player's Subtitles menu
    vtt = Column(Text, nullable=False)
    created_at = Column(DateTime, default=datetime.utcnow)



# ---------------------------------------------------------------------------
# Football (football_store.py). Ids are HomeFlix ids such as 'football-data:2021';
# times are naive UTC. Rows are copies of provider data, kept so the sports pages
# still work after a restart or while a provider is down.
# ---------------------------------------------------------------------------

class FootballCompetition(Base):
    __tablename__ = 'football_competitions'

    id = Column(String(64), primary_key=True)
    provider = Column(String(40), nullable=False, index=True)
    name = Column(String(255), nullable=False)
    code = Column(String(20))
    area = Column(String(120))
    emblem = Column(String(500))
    season_start = Column(String(10))
    season_end = Column(String(10))
    data = Column(JSON, nullable=False)  # the normalized competition as the API returns it
    synced_at = Column(DateTime, nullable=False, default=datetime.utcnow)


class FootballTeam(Base):
    __tablename__ = 'football_teams'

    id = Column(String(64), primary_key=True)
    provider = Column(String(40), nullable=False, index=True)
    name = Column(String(255), nullable=False)
    short_name = Column(String(120))
    tla = Column(String(10))
    crest = Column(String(500))
    venue = Column(String(255))
    founded = Column(Integer)
    provider_updated_at = Column(String(32))
    synced_at = Column(DateTime, nullable=False, default=datetime.utcnow)


class FootballCompetitionTeam(Base):
    """Which teams a competition lists (a team can play in several)."""
    __tablename__ = 'football_competition_teams'

    competition_id = Column(String(64), primary_key=True)
    team_id = Column(String(64), primary_key=True, index=True)


class FootballMatch(Base):
    __tablename__ = 'football_matches'

    id = Column(String(64), primary_key=True)
    provider = Column(String(40), nullable=False)
    competition_id = Column(String(64), index=True)
    competition_name = Column(String(255))
    home_team_id = Column(String(64), index=True)
    away_team_id = Column(String(64), index=True)
    home_team_name = Column(String(255))
    away_team_name = Column(String(255))
    kickoff = Column(DateTime, index=True)
    status = Column(String(20), nullable=False)          # UPCOMING, LIVE, FINISHED or UNKNOWN
    status_detail = Column(String(40))
    minute = Column(Integer)
    score_home = Column(Integer)
    score_away = Column(Integer)
    provider_updated_at = Column(String(32))             # the provider's lastUpdated, when it sends one
    data = Column(JSON, nullable=False)                  # the normalized match, without events
    synced_at = Column(DateTime, nullable=False, default=datetime.utcnow)

    __table_args__ = (
        Index('idx_football_match_status_kickoff', 'status', 'kickoff'),
    )


class FootballMatchEvent(Base):
    __tablename__ = 'football_match_events'

    id = Column(Integer, primary_key=True)
    match_id = Column(String(64), nullable=False, index=True)
    event_type = Column(String(20), nullable=False)      # goal, card, substitution, var
    detail = Column(String(80))
    minute = Column(Integer)
    extra_minute = Column(Integer)
    team_id = Column(String(64))
    team_name = Column(String(255))
    player_name = Column(String(255))


class FootballStreamProvider(Base):
    """A source of football video HomeFlix may point to. Filled and managed from Phase 4 on."""
    __tablename__ = 'football_stream_providers'

    id = Column(String(40), primary_key=True)            # e.g. 'uefa-tv'
    name = Column(String(120), nullable=False)
    provider_type = Column(String(30), nullable=False)   # official_link, official_embed, authorized_feed
    website_url = Column(String(500))
    terms_url = Column(String(500))
    allowed_hosts = Column(JSON)                         # hosts its playback URLs may use
    enabled = Column(Boolean, nullable=False, default=False)
    notes = Column(Text)
    created_at = Column(DateTime, default=datetime.utcnow)
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)


class FootballStream(Base):
    """One way to watch one match. Shown only once authorization_status is 'verified' (Phase 4)."""
    __tablename__ = 'football_streams'

    id = Column(Integer, primary_key=True)
    match_id = Column(String(64), nullable=False, index=True)
    provider_id = Column(String(40), nullable=False, index=True)
    playback_type = Column(String(30), nullable=False)   # official_external, official_embed, authorized_hls, authorized_dash
    playback_url = Column(Text, nullable=False)
    availability_countries = Column(JSON)                # ISO country codes; empty or null means worldwide
    language = Column(String(10))
    authorization_status = Column(String(20), nullable=False, default='pending')  # pending, verified, rejected, expired
    authorization_note = Column(Text)                    # who authorized it and where that is written
    starts_at = Column(DateTime)
    expires_at = Column(DateTime)
    created_by = Column(Integer)                         # users.id of the admin who added it
    created_at = Column(DateTime, default=datetime.utcnow)
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)


class FootballApiSnapshot(Base):
    """The last good answer to each football provider request (standings, scorers, fixtures...).

    Read after a restart, and whenever the provider fails or its request limit is reached.
    """
    __tablename__ = 'football_api_snapshots'

    cache_key = Column(String(255), primary_key=True)
    provider = Column(String(40), nullable=False)
    dataset = Column(String(40), nullable=False)
    payload = Column(JSON, nullable=False)
    fetched_at = Column(DateTime, nullable=False, index=True)


class FootballSyncLog(Base):
    """One line per save of provider data, or per provider failure that fell back to saved data."""
    __tablename__ = 'football_sync_log'

    id = Column(Integer, primary_key=True)
    provider = Column(String(40), nullable=False, index=True)
    dataset = Column(String(40), nullable=False)
    status = Column(String(10), nullable=False)          # ok, stale, failed
    items = Column(Integer, nullable=False, default=0)
    error = Column(String(500))
    created_at = Column(DateTime, nullable=False, default=datetime.utcnow, index=True)


# Database setup with optimized connection pooling
engine = create_engine(
    db_config.URL,
    echo=db_config.ECHO,
    poolclass=QueuePool,
    pool_size=db_config.POOL_SIZE,
    max_overflow=db_config.MAX_OVERFLOW,
    pool_recycle=db_config.POOL_RECYCLE,
    pool_pre_ping=db_config.POOL_PRE_PING,
    connect_args={'check_same_thread': False} if 'sqlite' in db_config.URL else {}
)

# Thread-safe session factory
SessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine)
ScopedSession = scoped_session(SessionLocal)


def init_db():
    """Initialize the database with all tables and indexes"""
    Base.metadata.create_all(bind=engine)
    _add_user_columns()
    _add_missing_columns({FootballStreamProvider: ['allowed_hosts']})
    print("✅ Database initialized successfully with optimized indexes")


def _add_user_columns():
    """Databases made before accounts existed: give each personal table a user_id.

    create_all doesn't change tables that already exist. Rows made before accounts keep
    user_id NULL until the first account is created, which takes them over.
    """
    old_indexes = {
        MyList: 'idx_mylist_type_id',
        WatchHistory: 'idx_watch_history_lookup',
        WatchedItems: 'idx_watched_items_lookup',
    }
    for model, old_index in old_indexes.items():
        table = model.__tablename__
        columns = {column['name'] for column in inspect(engine).get_columns(table)}
        with engine.begin() as conn:
            if 'user_id' not in columns:
                conn.execute(text(f'ALTER TABLE {table} ADD COLUMN user_id INTEGER'))
            # The old unique index would stop two people from saving the same title
            conn.execute(text(f'DROP INDEX IF EXISTS {old_index}'))
        for index in model.__table__.indexes:
            index.create(bind=engine, checkfirst=True)


def _add_missing_columns(columns_by_model):
    """Adds nullable columns created after their table (create_all leaves existing tables alone)."""
    for model, names in columns_by_model.items():
        table = model.__tablename__
        existing = {column['name'] for column in inspect(engine).get_columns(table)}
        for name in names:
            if name in existing:
                continue
            column_type = model.__table__.columns[name].type.compile(dialect=engine.dialect)
            with engine.begin() as conn:
                conn.execute(text(f'ALTER TABLE {table} ADD COLUMN {name} {column_type}'))


def get_db():
    """
    Get database session
    Prefer using the context manager for automatic cleanup
    """
    return ScopedSession()


def close_db(db):
    """Close database session and return to pool"""
    if db:
        try:
            db.close()
        except Exception:
            pass


@contextmanager
def get_db_session():
    """
    Context manager for database sessions
    Automatically handles commits and rollbacks
    
    Usage:
        with get_db_session() as session:
            session.query(Movie).all()
    """
    session = get_db()
    try:
        yield session
        session.commit()
    except Exception:
        session.rollback()
        raise
    finally:
        close_db(session)
