"""Focused tests for C3 hardening: rate limiter, REST singleton lifecycle, and LRU cache."""

from __future__ import annotations

import asyncio
import time
from typing import Any
from unittest.mock import AsyncMock, patch

import httpx
import pytest
import respx

from gtex_link.api.client import GTExClient, TokenBucketRateLimiter
from gtex_link.api.routes.dependencies import get_gtex_client, get_gtex_service
from gtex_link.app import create_app
from gtex_link.config import GTExAPIConfigModel
from gtex_link.mcp.service_adapters import get_gtex_service as get_singleton_service
from gtex_link.mcp.service_adapters import reset_gtex_service
from gtex_link.utils.caching import CacheManager


@pytest.mark.asyncio
async def test_token_bucket_throttles_ten_concurrent_callers() -> None:
    """10 concurrent callers must serialize behind the bucket rather than stampeding."""
    limiter = TokenBucketRateLimiter(rate=25.0, burst=1)

    start = time.monotonic()
    wait_times = await asyncio.gather(*(limiter.acquire() for _ in range(10)))
    elapsed = time.monotonic() - start

    assert sum(1 for w in wait_times if w == 0.0) == 1
    assert sum(1 for w in wait_times if w > 0.0) == 9
    assert elapsed >= 0.30, f"expected >=0.30s for 10 callers at 25 RPS, got {elapsed:.3f}s"
    assert limiter.tokens < 1.0


@pytest.mark.asyncio
async def test_token_bucket_fifo_slot_reservation_single_wakeup_per_waiter() -> None:
    """N concurrent callers reserve FIFO slots with exactly 1 sleep per waiter (O(1))."""
    slept: list[float] = []

    async def record_sleep(delay: float) -> None:
        slept.append(delay)

    with (
        patch("gtex_link.api.client.time.monotonic", return_value=100.0),
        patch("gtex_link.api.client.asyncio.sleep", side_effect=record_sleep),
    ):
        limiter = TokenBucketRateLimiter(rate=10.0, burst=1)
        wait_times = await asyncio.gather(*(limiter.acquire() for _ in range(10)))

    assert wait_times == pytest.approx([i * 0.1 for i in range(10)])
    assert slept == pytest.approx([i * 0.1 for i in range(1, 10)])
    assert len(slept) == 9


@pytest.mark.asyncio
async def test_client_acquires_rate_limit_token_on_each_retry(
    respx_mock: respx.MockRouter,
) -> None:
    """Each retry attempt inside _make_request must acquire its own rate-limit token."""
    config = GTExAPIConfigModel(
        base_url="https://gtexportal.org/api/v2/",
        max_retries=2,
        retry_delay=0.1,
        rate_limit_per_second=20.0,
        burst_size=10,
    )
    client = GTExClient(config=config)
    acquire_spy = AsyncMock(return_value=0.0)
    client._rate_limiter.acquire = acquire_spy  # type: ignore[method-assign]

    attempts = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal attempts
        attempts += 1
        if attempts < 3:
            raise httpx.ConnectError("transient failure", request=request)
        return httpx.Response(200, json={"ok": True})

    respx_mock.get("https://gtexportal.org/api/v2/service/info").mock(side_effect=handler)
    try:
        result = await client._make_request("GET", "service/info")
        assert result == {"ok": True}
        assert attempts == 3
        assert acquire_spy.await_count == 3
    finally:
        await client.close()


@pytest.mark.asyncio
async def test_rest_dependencies_reuse_singleton_and_lifespan_closes_on_shutdown() -> None:
    """REST dependencies share the MCP singleton and lifespan closes/resets it on exit."""
    reset_gtex_service()
    app = create_app()
    try:
        async with app.router.lifespan_context(app):
            singleton = get_singleton_service()
            gen1 = get_gtex_client()
            client1 = await anext(gen1)
            gen2 = get_gtex_client()
            client2 = await anext(gen2)
            assert client1 is singleton.client
            assert client2 is singleton.client

            svc1 = await get_gtex_service(client=client1)
            svc2 = await get_gtex_service(client=client2)
            assert svc1 is singleton
            assert svc2 is singleton

            session = await singleton.client._get_session()
            assert not session.is_closed

            await gen1.aclose()
            await gen2.aclose()
            # Closing request generator must NOT close the shared singleton session.
            assert not session.is_closed

        # Lifespan shutdown must close the session and reset the singleton cache.
        assert session.is_closed
        assert singleton.client._session is None
        assert get_singleton_service() is not singleton
    finally:
        await get_singleton_service().client.close()
        reset_gtex_service()


@pytest.mark.asyncio
async def test_cache_manager_true_lru_and_deepcopy_isolation() -> None:
    """CacheManager uses OrderedDict LRU (move_to_end on hit) and deep-copies read/write."""
    manager = CacheManager()
    calls: list[str] = []

    @manager.cached(maxsize=2, ttl=60)
    async def fetch(key: str) -> dict[str, Any]:
        calls.append(key)
        return {"key": key, "items": [key]}

    first = await fetch("a")
    # Mutating the returned value on a miss must not corrupt the cached copy.
    first["items"].append("mutated_after_miss")

    await fetch("b")

    # Touch "a" -> moves "a" to MRU so "b" is now LRU.
    hit_a = await fetch("a")
    assert hit_a == {"key": "a", "items": ["a"]}
    # Mutating the returned value on a hit must not corrupt the cached copy either.
    hit_a["items"].append("mutated_after_hit")

    # Inserting "c" must evict "b" (LRU), NOT "a" (recently hit).
    await fetch("c")
    assert calls == ["a", "b", "c"]

    still_a = await fetch("a")
    assert still_a == {"key": "a", "items": ["a"]}
    assert calls == ["a", "b", "c"]

    # "b" was evicted and must re-run upstream.
    await fetch("b")
    assert calls == ["a", "b", "c", "b"]
