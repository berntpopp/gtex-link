"""Centralized caching utilities and decorators."""

from __future__ import annotations

import copy
import functools
import hashlib
import json
import time
from collections import OrderedDict
from collections.abc import Callable
from contextvars import ContextVar
from typing import TYPE_CHECKING, Any, TypeVar

from pydantic import BaseModel

from gtex_link.logging_config import log_cache_operation
from gtex_link.observability.metrics import record_cache_event

if TYPE_CHECKING:
    from collections.abc import Awaitable

    from structlog.typing import FilteringBoundLogger

# Type variables for generic function signatures
P = TypeVar("P")
R = TypeVar("R")

# Unix times of the upstream fetches behind the current tool call; None outside one. The
# oldest is the envelope's `_meta.retrieved_at` (Response-Envelope Standard v1.2).
_FETCH_TIMES: ContextVar[list[float] | None] = ContextVar("gtex_fetch_times", default=None)


def _note_fetch(at: float) -> None:
    times = _FETCH_TIMES.get()
    if times is not None:
        times.append(at)


async def with_fetch_times[T](call: Callable[[], Awaitable[T]]) -> tuple[T, list[float]]:
    """Run ``call``; return its result with the fetch times of the data it used."""
    times: list[float] = []
    token = _FETCH_TIMES.set(times)
    try:
        return await call(), times
    finally:
        _FETCH_TIMES.reset(token)


def _make_hashable_key(*args: Any, **kwargs: Any) -> str:
    """Create a hashable key from arguments including Pydantic models."""

    def _serialize_value(value: Any) -> Any:
        """Convert unhashable values to hashable representations."""
        if isinstance(value, BaseModel):
            # Convert Pydantic model to sorted dict representation
            return (
                "__pydantic__",
                value.__class__.__name__,
                tuple(sorted(value.model_dump().items())),
            )
        if isinstance(value, list):
            return ("__list__", tuple(_serialize_value(item) for item in value))
        if isinstance(value, dict):
            return (
                "__dict__",
                tuple(sorted((_serialize_value(k), _serialize_value(v)) for k, v in value.items())),
            )
        if isinstance(value, set):
            return ("__set__", tuple(sorted(_serialize_value(item) for item in value)))
        return value

    # Serialize all arguments and keyword arguments
    serialized_args = tuple(_serialize_value(arg) for arg in args)
    serialized_kwargs = tuple(sorted((k, _serialize_value(v)) for k, v in kwargs.items()))

    # Create a JSON representation and hash it
    key_data = {"args": serialized_args, "kwargs": serialized_kwargs}
    key_json = json.dumps(key_data, sort_keys=True, default=str)

    # Create a shorter hash for use as cache key
    return hashlib.md5(key_json.encode(), usedforsecurity=False).hexdigest()


# Weight budget of one cache. A unit is one per-sample number (about 32 bytes), so a
# full cache stays near 32 MB. An entry count alone does not bound memory: one
# all-tissue expression page holds hundreds of thousands of numbers.
MAX_CACHE_WEIGHT = 1_000_000
_ROW_WEIGHT = 40


def _weight(result: Any) -> int:
    """Approximate size of a cached response in units of one number."""
    rows = getattr(result, "data", None)
    if not isinstance(rows, list):
        return _ROW_WEIGHT
    samples = (getattr(row, "data", None) for row in rows)
    return _ROW_WEIGHT * (len(rows) + 1) + sum(len(s) for s in samples if isinstance(s, list))


class CacheManager:
    """Centralized cache management with statistics tracking."""

    def __init__(self, logger: FilteringBoundLogger | None = None) -> None:
        """Initialize cache manager.

        Args:
            logger: Optional logger for cache operations
        """
        self.logger = logger
        self._cache_stats = {"hits": 0, "misses": 0}
        self._cached_functions: list[Any] = []

    @property
    def cache_stats(self) -> dict[str, Any]:
        """Get comprehensive cache statistics."""
        total_requests = self._cache_stats["hits"] + self._cache_stats["misses"]
        hit_rate = self._cache_stats["hits"] / total_requests if total_requests > 0 else 0.0

        return {
            "hits": self._cache_stats["hits"],
            "misses": self._cache_stats["misses"],
            "hit_rate": hit_rate * 100.0,  # Convert to percentage
            "total_requests": total_requests,
            "cached_functions": len(self._cached_functions),
        }

    def _log_cache_hit(self, key: str, cache_name: str) -> None:
        """Log cache hit."""
        self._cache_stats["hits"] += 1
        record_cache_event(cache=cache_name, hit=True)
        if self.logger:
            self.logger.debug("Cache hit", cache_key=key)

    def _log_cache_miss(self, key: str, cache_name: str) -> None:
        """Log cache miss."""
        self._cache_stats["misses"] += 1
        record_cache_event(cache=cache_name, hit=False)
        if self.logger:
            self.logger.debug("Cache miss", cache_key=key)

    def cached(
        self,
        maxsize: int = 128,
        ttl: float = 3600,
        key_pattern: str | None = None,
    ) -> Callable[[Callable[..., Awaitable[R]]], Callable[..., Awaitable[R]]]:
        """Create a caching decorator with custom key generation for Pydantic models.

        Args:
            maxsize: Maximum number of cached items
            ttl: Time-to-live in seconds
            key_pattern: Optional pattern for cache key generation

        Returns:
            Decorated function with caching capabilities
        """

        def decorator(func: Callable[..., Awaitable[R]]) -> Callable[..., Awaitable[R]]:
            # Maps hash_key -> (cached_result_copy, monotonic_ts, wall_unix_ts)
            cache_dict: OrderedDict[str, tuple[R, float, float]] = OrderedDict()
            weights: dict[str, int] = {}
            hits = 0
            misses = 0

            @functools.wraps(func)
            async def wrapper(*args: Any, **kwargs: Any) -> R:
                nonlocal hits, misses

                # Skip 'self' parameter for method calls
                cache_args = args[1:] if args and hasattr(args[0], func.__name__) else args

                # Create a hashable key from the arguments
                hash_key = _make_hashable_key(*cache_args, **kwargs)

                # Generate cache key for logging
                if key_pattern:
                    display_key = f"{key_pattern}:{hash_key[:8]}..."  # Show first 8 chars of hash
                else:
                    display_key = f"{func.__name__}:{hash_key[:8]}..."
                cache_name = key_pattern or func.__name__

                was_cache_hit = False
                entry = cache_dict.get(hash_key)
                if entry is not None:
                    cached_result, mono_ts, wall_ts = entry
                    if time.monotonic() - mono_ts < ttl:
                        cache_dict.move_to_end(hash_key)
                        result = copy.deepcopy(cached_result)
                        fetch_wall_ts = wall_ts
                        was_cache_hit = True
                        hits += 1
                    else:
                        del cache_dict[hash_key], weights[hash_key]
                        entry = None

                if entry is None:
                    misses += 1
                    result = await func(*args, **kwargs)
                    fetch_wall_ts = time.time()
                    cache_dict[hash_key] = (
                        copy.deepcopy(result),
                        time.monotonic(),
                        fetch_wall_ts,
                    )
                    cache_dict.move_to_end(hash_key)
                    weights[hash_key] = _weight(result)
                    while len(cache_dict) > maxsize or sum(weights.values()) > MAX_CACHE_WEIGHT:
                        evicted, _ = cache_dict.popitem(last=False)
                        del weights[evicted]

                # A hit reports the fetch that filled the entry, a miss the one just made.
                _note_fetch(fetch_wall_ts)

                # Log cache operation
                if was_cache_hit:
                    self._log_cache_hit(display_key, cache_name)
                else:
                    self._log_cache_miss(display_key, cache_name)

                # Log performance metrics if logger is available
                if self.logger:
                    log_cache_operation(
                        self.logger,
                        "cache_hit" if was_cache_hit else "cache_miss",
                        display_key,
                        was_cache_hit,
                        len(cache_dict),
                    )

                return result

            # Add cache info method with actual stats
            def cache_info() -> Any:
                return type(
                    "CacheInfo",
                    (),
                    {
                        "hits": hits,
                        "misses": misses,
                        "maxsize": maxsize,
                        "currsize": len(cache_dict),
                    },
                )()

            def cache_clear() -> None:
                nonlocal hits, misses
                cache_dict.clear()
                weights.clear()
                hits = 0
                misses = 0

            wrapper.cache_info = cache_info  # type: ignore
            wrapper.cache_clear = cache_clear  # type: ignore

            self._cached_functions.append(wrapper)
            return wrapper

        return decorator

    def get_cache_info(self) -> dict[str, dict[str, Any]]:
        """Get cache information for all cached functions."""
        cache_info = {}
        for i, func in enumerate(self._cached_functions):
            if hasattr(func, "cache_info"):
                info = func.cache_info()
                cache_info[f"function_{i}"] = {
                    "hits": info.hits,
                    "misses": info.misses,
                    "current_size": info.currsize,
                    "max_size": info.maxsize,
                    "hit_rate": (
                        (info.hits / (info.hits + info.misses) * 100.0)
                        if (info.hits + info.misses) > 0
                        else 0.0
                    ),
                }
        return cache_info

    def clear_all_caches(self) -> None:
        """Clear all cached functions."""
        for func in self._cached_functions:
            if hasattr(func, "cache_clear"):
                func.cache_clear()


def create_service_cache_decorator(logger: FilteringBoundLogger | None = None) -> CacheManager:
    """Create a cache manager instance for service-level caching.

    Args:
        logger: Optional logger for cache operations

    Returns:
        Configured cache manager instance
    """
    return CacheManager(logger)
