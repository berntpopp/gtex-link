"""Serve an arbitrary row offset from GTEx's page-number pagination."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from gtex_link.models.responses import PaginatedResponse

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable


def pages_through(*, page: int, limit: int, remaining: int) -> int:
    """Page count that makes `page` the last one exactly when nothing remains after it."""
    return page + 1 + -(-max(remaining, 0) // limit)


async def fetch_window[R: PaginatedResponse[Any]](
    fetch: Callable[[int], Awaitable[R]], *, offset: int, limit: int
) -> R:
    """Return exactly the rows ``[offset, offset + limit)``.

    GTEx takes a page number, so an offset that is not a multiple of ``limit``
    falls inside a page: read that page and the next one, and cut the window out.
    """
    page, skip = divmod(offset, limit)
    first = await fetch(page)
    if skip == 0:
        return first
    rows = first.data[skip:]
    if page + 1 < first.paging_info.number_of_pages:
        rows = rows + (await fetch(page + 1)).data[:skip]
    remaining = first.paging_info.total_number_of_items - offset - len(rows)
    paging = first.paging_info.model_copy(
        update={
            "number_of_pages": pages_through(
                page=page, limit=limit, remaining=remaining if rows else 0
            )
        }
    )
    return first.model_copy(update={"data": rows, "paging_info": paging})
