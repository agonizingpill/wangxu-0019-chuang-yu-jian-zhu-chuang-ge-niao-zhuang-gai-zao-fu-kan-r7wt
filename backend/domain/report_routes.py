"""Expose certification and signed field-evidence retrieval."""
from fastapi import APIRouter, Depends

from core.access import allow
from core.db import transaction
from domain import reports
from domain.reports import report, sign

router = APIRouter(tags=["Controlled follow-up"])


@router.post("/retrofits/{code}/follow-up", status_code=201)
def certify(code: str, actor=Depends(allow("admin"))):
    with transaction() as conn:
        return sign(conn, code, actor["username"])


@router.get("/retrofits/{code}/follow-up")
def read_report(code: str, _actor=Depends(allow())):
    with transaction() as conn:
        return report(conn, code)


@router.get("/retrofits/{code}/follow-up/history")
def read_report_history(code: str, _actor=Depends(allow())):
    with transaction() as conn:
        return reports.history(conn, code)


@router.get("/retrofits/{code}/follow-up/versions/{version}")
def read_report_version(code: str, version: int, _actor=Depends(allow())):
    with transaction() as conn:
        return reports.version_detail(conn, code, version)


@router.post("/retrofits/{code}/follow-up/versions/{version}/restore")
def restore_report_version(code: str, version: int, actor=Depends(allow("admin"))):
    with transaction() as conn:
        return reports.restore_version(conn, code, version, actor["username"])
