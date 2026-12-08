"""Expose the cross-order measure comparison and its adoption snapshots."""
from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel, Field

from core.access import allow
from core.db import transaction
from core.errors import DomainError
from domain.catalog import building, pane
from domain.measure_comparison import (
    WEIGHT_EQUAL, compare_measures, get_snapshot, issue_snapshot, list_snapshots,
    parse_measures,
)

router = APIRouter(tags=["Measure comparison"])


class ComparisonRequest(BaseModel):
    measures: list[str] | None = Field(default=None)
    weighting: str = WEIGHT_EQUAL


@router.get("/panes/{code}/measure-comparison")
def pane_comparison(
    code: str,
    measures: str | None = Query(default=None, description="逗号分隔的措施编码，缺省为队列内全部措施"),
    weighting: str = Query(default=WEIGHT_EQUAL, description="采用口径：equal_order 或 patrol_volume"),
    _actor=Depends(allow()),
):
    with transaction() as conn:
        return compare_measures(conn, code, measures=parse_measures(measures), weighting=weighting)


@router.get("/buildings/{code}/measure-comparison")
def building_comparison(
    code: str,
    target_pane: str = Query(..., description="待选措施的目标窗格编码"),
    measures: str | None = Query(default=None),
    weighting: str = Query(default=WEIGHT_EQUAL),
    _actor=Depends(allow()),
):
    with transaction() as conn:
        building(conn, code)
        target = pane(conn, target_pane)
        if target["building_code"] != code:
            raise DomainError(404, "Target pane does not belong to this building")
        return compare_measures(
            conn, target_pane, measures=parse_measures(measures), weighting=weighting
        )


@router.get("/measure-comparisons")
def collection_comparison(
    target_pane: str = Query(...),
    measures: str | None = Query(default=None),
    weighting: str = Query(default=WEIGHT_EQUAL),
    _actor=Depends(allow()),
):
    with transaction() as conn:
        return compare_measures(
            conn, target_pane, measures=parse_measures(measures), weighting=weighting
        )


@router.get("/retrofits/measure-comparison")
def retrofit_family_comparison(
    target_pane: str = Query(...),
    measures: str | None = Query(default=None),
    weighting: str = Query(default=WEIGHT_EQUAL),
    _actor=Depends(allow()),
):
    with transaction() as conn:
        return compare_measures(
            conn, target_pane, measures=parse_measures(measures), weighting=weighting
        )


@router.post("/panes/{code}/measure-recommendations", status_code=201)
def issue_recommendation(
    code: str, body: ComparisonRequest, actor=Depends(allow("operator", "admin"))
):
    with transaction() as conn:
        return issue_snapshot(
            conn, code, actor["username"], measures=body.measures, weighting=body.weighting
        )


@router.get("/panes/{code}/measure-recommendations")
def recommendation_history(
    code: str, limit: int = Query(default=20, ge=1, le=100), _actor=Depends(allow())
):
    with transaction() as conn:
        pane(conn, code)
        return {"target_pane_code": code, "snapshots": list_snapshots(conn, code, limit)}


@router.get("/measure-recommendations/{snapshot_id}")
def recommendation_detail(snapshot_id: int, _actor=Depends(allow())):
    with transaction() as conn:
        return get_snapshot(conn, snapshot_id)
