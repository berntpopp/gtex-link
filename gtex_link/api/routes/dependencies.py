"""FastAPI dependencies for GTEx-Link routes.

This module provides dependency injection for common services
and utilities used across route handlers.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from fastapi import Depends

from gtex_link.api.client import GTExClient
from gtex_link.config import get_cache_config
from gtex_link.logging_config import configure_logging
from gtex_link.mcp.service_adapters import get_gtex_service as _get_singleton_gtex_service
from gtex_link.services.gtex_service import GTExService

if TYPE_CHECKING:
    from collections.abc import AsyncGenerator

    from structlog.typing import FilteringBoundLogger


async def get_gtex_client() -> AsyncGenerator[GTExClient]:
    """Dependency yielding the shared singleton GTEx client."""
    yield _get_singleton_gtex_service().client


def get_logger_dependency() -> FilteringBoundLogger:
    """Dependency to get logger instance.

    Returns:
        Structured logger instance
    """
    return configure_logging()


# Type aliases for cleaner route signatures
GTExClientDep = Depends(get_gtex_client)
LoggerDep = Depends(get_logger_dependency)


async def get_gtex_service(
    client: GTExClient = GTExClientDep,
    logger: FilteringBoundLogger = LoggerDep,
) -> GTExService:
    """Dependency returning the shared singleton GTEx service.

    Falls back to a fresh GTExService only when ``get_gtex_client`` has been
    overridden (e.g. in tests injecting a fake client).
    """
    service = _get_singleton_gtex_service()
    if service.client is client:
        return service
    cache_config = get_cache_config()
    return GTExService(
        client=client,
        cache_config=cache_config,
        logger=logger,
    )


GTExServiceDep = Depends(get_gtex_service)
