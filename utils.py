"""
Utility functions for common operations
Centralized helper functions for better code reuse
"""
import time
import logging
import requests
from functools import wraps
from typing import Any, Callable, Optional, Dict, Tuple
from config import api_config

logger = logging.getLogger(__name__)


class CacheManager:
    """Smart cache manager with automatic expiration"""
    
    def __init__(self):
        self._caches: Dict[str, Dict[str, Tuple[Any, float]]] = {}
    
    def get_cache(self, cache_name: str) -> dict:
        """Get or create a named cache"""
        if cache_name not in self._caches:
            self._caches[cache_name] = {}
        return self._caches[cache_name]
    
    def get(self, cache_name: str, key: str, duration: int) -> Optional[Any]:
        """Get value from cache if not expired"""
        cache = self.get_cache(cache_name)
        if key in cache:
            value, timestamp = cache[key]
            if time.time() - timestamp < duration:
                return value
            else:
                # Remove expired entry
                del cache[key]
        return None
    
    def set(self, cache_name: str, key: str, value: Any):
        """Set value in cache with current timestamp"""
        cache = self.get_cache(cache_name)
        cache[key] = (value, time.time())
    
    def clear(self, cache_name: Optional[str] = None):
        """Clear specific cache or all caches"""
        if cache_name:
            self._caches[cache_name] = {}
        else:
            self._caches = {}
    
    def size(self, cache_name: Optional[str] = None) -> int:
        """Get size of specific cache or total size"""
        if cache_name:
            return len(self._caches.get(cache_name, {}))
        return sum(len(cache) for cache in self._caches.values())
    
    def cleanup_expired(self, cache_name: str, duration: int):
        """Remove expired entries from cache"""
        cache = self.get_cache(cache_name)
        now = time.time()
        expired_keys = [
            key for key, (_, timestamp) in cache.items()
            if now - timestamp >= duration
        ]
        for key in expired_keys:
            del cache[key]


# Global cache manager instance
cache_manager = CacheManager()


def timed_cache(cache_name: str, duration: int):
    """
    Decorator for caching function results with expiration
    
    Args:
        cache_name: Name of the cache to use
        duration: Cache duration in seconds
    """
    def decorator(func: Callable) -> Callable:
        @wraps(func)
        def wrapper(*args, **kwargs):
            # Create cache key from function name and arguments
            cache_key = f"{func.__name__}_{str(args)}_{str(kwargs)}"
            
            # Try to get from cache
            cached_value = cache_manager.get(cache_name, cache_key, duration)
            if cached_value is not None:
                return cached_value
            
            # Call function and cache result
            result = func(*args, **kwargs)
            cache_manager.set(cache_name, cache_key, result)
            return result
        
        return wrapper
    return decorator


def retry_on_failure(max_retries: int = 3, delay: float = 1.0, backoff: float = 2.0):
    """
    Decorator to retry function on failure with exponential backoff
    
    Args:
        max_retries: Maximum number of retry attempts
        delay: Initial delay between retries in seconds
        backoff: Multiplier for delay after each retry
    """
    def decorator(func: Callable) -> Callable:
        @wraps(func)
        def wrapper(*args, **kwargs):
            current_delay = delay
            last_exception = None
            
            for attempt in range(max_retries + 1):
                try:
                    return func(*args, **kwargs)
                except Exception as e:
                    last_exception = e
                    # A client error (e.g. 404) won't succeed on retry; 429 rate limiting might
                    response = getattr(e, 'response', None)
                    if response is not None and 400 <= response.status_code < 500 and response.status_code != 429:
                        raise
                    if attempt < max_retries:
                        logger.warning(
                            f"Attempt {attempt + 1}/{max_retries} failed for {func.__name__}: {e}. "
                            f"Retrying in {current_delay}s..."
                        )
                        time.sleep(current_delay)
                        current_delay *= backoff
                    else:
                        logger.error(f"All {max_retries} retries failed for {func.__name__}: {e}")
            
            raise last_exception
        
        return wrapper
    return decorator


@retry_on_failure(max_retries=api_config.MAX_RETRIES)
def make_api_request(url: str, headers: Optional[dict] = None, params: Optional[dict] = None) -> dict:
    """
    Make API request with retry logic and error handling
    
    Args:
        url: API endpoint URL
        headers: Optional request headers
        params: Optional query parameters
    
    Returns:
        JSON response as dictionary
    
    Raises:
        requests.RequestException: If all retries fail
    """
    try:
        response = requests.get(
            url,
            headers=headers,
            params=params,
            timeout=api_config.REQUEST_TIMEOUT
        )
        response.raise_for_status()
        return response.json()
    except requests.RequestException as e:
        logger.error(f"API request failed for {url}: {e}")
        raise


def measure_time(func: Callable) -> Callable:
    """
    Decorator to measure function execution time
    Useful for performance monitoring
    """
    @wraps(func)
    def wrapper(*args, **kwargs):
        start_time = time.time()
        result = func(*args, **kwargs)
        end_time = time.time()
        duration = end_time - start_time
        
        if duration > 1.0:  # Only log if takes more than 1 second
            logger.info(f"{func.__name__} took {duration:.2f}s to execute")
        
        return result
    return wrapper


# ---------------------------------------------------------------------------
# Fuzzy title matching (typo-tolerant search fallback)
# ---------------------------------------------------------------------------
import re
import unicodedata


def normalize_title(text: Optional[str]) -> str:
    """Lowercase, strip accents and punctuation, collapse whitespace."""
    if not text:
        return ''
    decomposed = unicodedata.normalize('NFKD', str(text))
    ascii_text = ''.join(ch for ch in decomposed if not unicodedata.combining(ch))
    ascii_text = ascii_text.casefold()
    ascii_text = re.sub(r'[^a-z0-9]+', ' ', ascii_text)
    return ' '.join(ascii_text.split())


def edit_distance(a: str, b: str, max_distance: Optional[int] = None) -> int:
    """Damerau-Levenshtein distance (insert, delete, replace, adjacent swap)."""
    if a == b:
        return 0
    if not a:
        return len(b)
    if not b:
        return len(a)
    if max_distance is not None and abs(len(a) - len(b)) > max_distance:
        return max_distance + 1
    prev2 = None
    prev = list(range(len(b) + 1))
    for i, ca in enumerate(a, 1):
        curr = [i] + [0] * len(b)
        row_min = i
        for j, cb in enumerate(b, 1):
            cost = 0 if ca == cb else 1
            curr[j] = min(prev[j] + 1, curr[j - 1] + 1, prev[j - 1] + cost)
            if i > 1 and j > 1 and ca == b[j - 2] and a[i - 2] == cb:
                curr[j] = min(curr[j], prev2[j - 2] + 1)
            if curr[j] < row_min:
                row_min = curr[j]
        if max_distance is not None and row_min > max_distance:
            return max_distance + 1
        prev2, prev = prev, curr
    return prev[-1]


def _allowed_edits(token: str, max_edits: int) -> int:
    # Short words need stricter limits so "it" doesn't match everything
    if len(token) <= 3:
        return 1
    if len(token) <= 6:
        return min(2, max_edits)
    return max_edits


def _token_score(query_token: str, title_token: str, max_edits: int) -> float:
    if query_token == title_token:
        return 1.0
    if title_token.startswith(query_token):
        return 0.95
    limit = _allowed_edits(query_token, max_edits)
    dist = edit_distance(query_token, title_token, max_distance=limit)
    if dist > limit:
        return 0.0
    return 1.0 - dist / max(len(query_token), len(title_token))


def title_similarity(query: str, title: str, max_edits: int = 2,
                     min_score: float = 0.62) -> float:
    """Similarity in [0, 1] between a user query and a title; 0 = not close enough."""
    q = normalize_title(query)
    t = normalize_title(title)
    if not q or not t:
        return 0.0
    if q == t:
        return 1.0
    if t.startswith(q):
        return 0.97
    if len(q) >= 3 and q in t:
        return 0.9

    # Whole-string distance (helps single-word titles and joined/split words)
    limit = _allowed_edits(q, max_edits)
    dist = edit_distance(q, t, max_distance=limit)
    whole = 1.0 - dist / max(len(q), len(t)) if dist <= limit else 0.0

    # Token-by-token: each query word matches its closest title word; typos in
    # one word still pass as long as the average is good enough.
    token_floor = max(0.5, min_score - 0.12)
    q_tokens = q.split()
    t_tokens = t.split()
    token_scores = []
    for qt in q_tokens:
        best = max((_token_score(qt, tt, max_edits) for tt in t_tokens), default=0.0)
        token_scores.append(best)
    tokens = 0.0
    if token_scores and all(score >= token_floor for score in token_scores):
        tokens = sum(token_scores) / len(token_scores)

    score = max(whole, tokens)
    return score if score >= min_score else 0.0


def fuzzy_rank(items, query: str, title_key: str = 'title',
               min_score: Optional[float] = None, max_edits: Optional[int] = None,
               limit: Optional[int] = None):
    """Filter and rank dicts by fuzzy title similarity; ties break by popularity."""
    from config import search_config

    if not search_config.FUZZY_ENABLED:
        return []
    if len(normalize_title(query)) < search_config.FUZZY_MIN_QUERY_LEN:
        return []
    min_score = search_config.FUZZY_MIN_SCORE if min_score is None else min_score
    max_edits = search_config.FUZZY_MAX_EDIT_DISTANCE if max_edits is None else max_edits

    scored = []
    for item in items:
        title = item.get(title_key) or item.get('name') or item.get('original_name') or ''
        score = title_similarity(query, title, max_edits=max_edits, min_score=min_score)
        if score > 0:
            scored.append((score, item))
    scored.sort(key=lambda pair: (-pair[0], -(pair[1].get('popularity') or 0)))
    ranked = [item for _, item in scored]
    return ranked[:limit] if limit else ranked
