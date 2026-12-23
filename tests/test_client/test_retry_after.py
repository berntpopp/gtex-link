"""Retry-After comes as seconds or as an HTTP date; neither may break the 429 mapping."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from email.utils import format_datetime

import httpx
import pytest
import respx

from gtex_link.api.client import GTExClient, parse_retry_after
from gtex_link.config import GTExAPIConfigModel
from gtex_link.exceptions import RateLimitError


@pytest.mark.parametrize(
    ("value", "seconds"),
    [("7", 7.0), (None, 60.0), ("soon", 60.0), ("Wed, 21 Oct 2015 07:28:00 GMT", 0.0)],
)
def test_parse_retry_after(value: str | None, seconds: float) -> None:
    assert parse_retry_after(value) == seconds


@pytest.mark.asyncio
async def test_http_date_retry_after_is_still_a_rate_limit(respx_mock: respx.MockRouter) -> None:
    later = format_datetime(datetime.now(UTC) + timedelta(seconds=120), usegmt=True)
    respx_mock.get(url__regex=r".*/reference/geneSearch.*").mock(
        return_value=httpx.Response(429, headers={"Retry-After": later})
    )
    client = GTExClient(config=GTExAPIConfigModel())
    try:
        with pytest.raises(RateLimitError) as exc_info:
            await client.search_genes(query="BRCA1")
        assert 100 < (exc_info.value.retry_after or 0) <= 120
        assert client.stats["total_requests"] == 1
        assert client.stats["success_rate"] == 0
    finally:
        await client.close()
