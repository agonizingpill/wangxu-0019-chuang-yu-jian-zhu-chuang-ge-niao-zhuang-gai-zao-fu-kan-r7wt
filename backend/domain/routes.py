"""Mount the catalog, patrol, screening, intervention, comparison and follow-up APIs."""
from fastapi import APIRouter

from domain import (
    comparison_routes, patrol_routes, report_routes, retrofit_routes,
    risk_routes, site_routes,
)

router = APIRouter()
for section in (
    site_routes,
    patrol_routes,
    risk_routes,
    comparison_routes,
    retrofit_routes,
    report_routes,
):
    router.include_router(section.router)
