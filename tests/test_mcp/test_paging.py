"""An offset inside a GTEx page returns exactly the requested rows."""

from __future__ import annotations

import pytest

from gtex_link.mcp.envelope import _pagination_meta
from gtex_link.mcp.paging import fetch_window
from gtex_link.mcp.shaping import group_median
from gtex_link.models.responses import MedianGeneExpression, PaginatedResponse, PaginationInfo

TOTAL = 25


async def _page(page: int, limit: int) -> PaginatedResponse[int]:
    return PaginatedResponse[int](
        data=list(range(TOTAL))[page * limit : (page + 1) * limit],
        pagingInfo=PaginationInfo(
            numberOfPages=-(-TOTAL // limit),
            page=page,
            maxItemsPerPage=limit,
            totalNumberOfItems=TOTAL,
        ),
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("limit", [1, 4, 10, 25, 40])
async def test_window_and_has_more_match_a_plain_slice(limit: int) -> None:
    for offset in range(TOTAL + 3):
        result = await fetch_window(lambda page: _page(page, limit), offset=offset, limit=limit)

        assert result.data == list(range(TOTAL))[offset : offset + limit], offset
        pagination = _pagination_meta(result.model_dump(by_alias=True)["pagingInfo"])
        assert pagination is not None
        assert pagination["total_count"] == TOTAL
        assert pagination["has_more"] is (offset + limit < TOTAL), offset


def test_median_genes_are_windowed_by_offset() -> None:
    rows = [
        MedianGeneExpression.model_validate(
            {
                "datasetId": "gtex_v8",
                "ontologyId": "UBERON:0013756",
                "gencodeId": f"ENSG0000000000{i}.1",
                "geneSymbol": f"G{i}",
                "median": 1.0,
                "numSamples": 1,
                "tissueSiteDetailId": "Whole_Blood",
                "unit": "TPM",
            }
        )
        for i in range(5)
    ]

    def page(offset: int) -> tuple[list[str], bool]:
        shaped = group_median(
            rows,
            counts={},
            sort="desc",
            top_n=None,
            response_mode="compact",
            spread_by_key={},
            offset=offset,
            page_size=2,
        ).model_dump(by_alias=True)
        meta = _pagination_meta(shaped["pagingInfo"])
        assert meta is not None
        return [g["geneSymbol"] for g in shaped["genes"]], meta["has_more"]

    assert page(0) == (["G0", "G1"], True)
    assert page(1) == (["G1", "G2"], True)
    assert page(3) == (["G3", "G4"], False)
