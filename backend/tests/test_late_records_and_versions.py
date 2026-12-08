"""Late-record intake guards and signed-report version recovery."""
from datetime import date

import pytest
from psycopg.types.json import Jsonb

from conftest import make_pane
from core.db import transaction
from scripts.seed_measure_compare import create_signed_order

SIGNED_ORDER = "LAN-RT-GS01"
SIGNED_TARGET = "LAN-NG01"
SIGNED_CONTROL = "LAN-NG02"
SIGNED_ROUND_B1 = "LAN-RD-GS01-B1"
SIGNED_V1_EFFECT = -5 / 3  # totals (6,6,5,6), low-volume schedule


@pytest.fixture(scope="module")
def guard_orders(api):
    make_pane("LAN-NG01", facade="north", glazing="clear", area=2.0, reflectance=0.1)
    make_pane("LAN-NG02", facade="north", glazing="clear", area=1.9, reflectance=0.11)
    make_pane("LAN-NG03", facade="north", glazing="clear", area=2.2, reflectance=0.12)
    make_pane("LAN-NG04", facade="north", glazing="clear", area=2.1, reflectance=0.1)
    with transaction() as conn:
        report = create_signed_order(
            conn, code=SIGNED_ORDER, measure="exterior_pattern",
            target=SIGNED_TARGET, control=SIGNED_CONTROL,
            d0=date(2025, 11, 10), high_volume=False, totals=(6, 6, 5, 6),
            purpose="守卫测试：已签北向清玻璃单，晚到记录必须被拒绝",
        )
        assert report is not None
        create_signed_order(
            conn, code="LAN-RT-GU01", measure="exterior_pattern",
            target="LAN-NG03", control="LAN-NG04",
            d0=date(2026, 1, 15), high_volume=False, totals=(9, 6, 6, 6),
            purpose="守卫测试：未签北向清玻璃单，晚到记录允许更新", sign_it=False,
        )
    return {"signed_effect": float(report["observed_effect"])}


def _observation_incidents(api, token, round_code, pane_code):
    status, sheet = api.call("GET", f"/rounds/{round_code}", token=token)
    assert status == 200, sheet
    for obs in sheet["observations"]:
        if obs["pane_code"] == pane_code:
            return obs["incidents"]
    raise AssertionError(f"observation {pane_code} missing in {round_code}")


def test_late_update_blocked_for_signed_order(api, tokens, guard_orders):
    operator = tokens["operator"]
    # Original B1 target count for totals (6,6,5,6) spread over 3 rounds is 2.
    assert _observation_incidents(api, tokens["viewer"], SIGNED_ROUND_B1, SIGNED_TARGET) == 2

    status, body = api.call(
        "PUT", f"/rounds/{SIGNED_ROUND_B1}/observations/{SIGNED_TARGET}",
        token=operator, body={"search_minutes": 25, "coverage_pct": 80, "incidents": 40},
    )
    assert status == 409, body
    assert SIGNED_ORDER in body["detail"]

    # The insert path is guarded too, and the control pane is protected.
    status, body = api.call(
        "POST", f"/rounds/{SIGNED_ROUND_B1}/observations",
        token=operator,
        body={"pane_code": SIGNED_TARGET, "search_minutes": 25, "coverage_pct": 80, "incidents": 40},
    )
    assert status == 409 and SIGNED_ORDER in body["detail"]

    status, body = api.call(
        "PUT", f"/rounds/{SIGNED_ROUND_B1}/observations/{SIGNED_CONTROL}",
        token=operator, body={"search_minutes": 25, "coverage_pct": 80, "incidents": 40},
    )
    assert status == 409

    # Signed evidence is untouched.
    assert _observation_incidents(api, tokens["viewer"], SIGNED_ROUND_B1, SIGNED_TARGET) == 2
    status, report = api.call("GET", f"/retrofits/{SIGNED_ORDER}/follow-up", token=tokens["viewer"])
    assert status == 200
    assert report["observed_effect"] == pytest.approx(guard_orders["signed_effect"], abs=1e-9)
    assert report["report_version"] == 1


def test_late_update_allowed_for_unsigned_order_and_live_effect(api, tokens, guard_orders):
    round_b1 = "LAN-RD-GU01-B1"
    assert _observation_incidents(api, tokens["viewer"], round_b1, "LAN-NG03") == 3

    # Viewer is not allowed to write patrol evidence.
    status, _ = api.call(
        "PUT", f"/rounds/{round_b1}/observations/LAN-NG03",
        token=tokens["viewer"], body={"search_minutes": 25, "coverage_pct": 80, "incidents": 7},
    )
    assert status == 403

    # Late correction to the unsigned order succeeds.
    status, updated = api.call(
        "PUT", f"/rounds/{round_b1}/observations/LAN-NG03",
        token=tokens["operator"], body={"search_minutes": 25, "coverage_pct": 80, "incidents": 7},
    )
    assert status == 200, updated
    assert updated["updated"] is True
    assert _observation_incidents(api, tokens["viewer"], round_b1, "LAN-NG03") == 7

    # The comparison resolves the unsigned order's current effect live and
    # labels its source, so the late update is traceable without a signature.
    status, comparison = api.call(
        "GET", "/panes/LAN-NG03/measure-comparison", token=tokens["viewer"]
    )
    assert status == 200
    gu = next(
        o for g in comparison["measures"] for o in g["orders"] if o["order_code"] == "LAN-RT-GU01"
    )
    assert gu["effect_source"] == "live_preview"
    assert gu["current_effect"] is not None

    # Only admin can certify; the operator's sign attempt is forbidden.
    status, _ = api.call("POST", "/retrofits/LAN-RT-GU01/follow-up", token=tokens["operator"])
    assert status == 403

    status, report = api.call("POST", "/retrofits/LAN-RT-GU01/follow-up", token=tokens["admin"])
    assert status == 201, report
    assert report["report_version"] == 1
    assert report["disposition"] in ("close_out", "follow_up")


def test_signed_report_history_and_restore(api, tokens, guard_orders):
    # First signature is already in the append-only ledger.
    status, history = api.call(
        "GET", f"/retrofits/{SIGNED_ORDER}/follow-up/history", token=tokens["viewer"]
    )
    assert status == 200
    assert history["current_version"] == 1
    assert len(history["versions"]) == 1
    v1_effect = history["versions"][0]["observed_effect"]
    assert v1_effect == pytest.approx(guard_orders["signed_effect"], abs=1e-9)

    status, version = api.call(
        "GET", f"/retrofits/{SIGNED_ORDER}/follow-up/versions/1", token=tokens["viewer"]
    )
    assert status == 200
    assert version["observed_effect"] == pytest.approx(v1_effect, abs=1e-9)
    assert version["paired_rounds"] and version["metrics"]

    status, _ = api.call(
        "GET", f"/retrofits/{SIGNED_ORDER}/follow-up/versions/99", token=tokens["viewer"]
    )
    assert status == 404

    # Simulate an overwrite of the current report (e.g. a later revision or
    # maintenance write): the old signed snapshot must remain recoverable.
    with transaction() as conn:
        v1 = conn.execute(
            "SELECT * FROM followup_report_versions WHERE order_code=%s AND version=1",
            (SIGNED_ORDER,),
        ).fetchone()
        conn.execute(
            "INSERT INTO followup_report_versions "
            "(order_code, version, observed_effect, disposition, paired_rounds, metrics, signed_by) "
            "VALUES (%s, 2, 9.99, 'follow_up', %s, %s, 'admin')",
            (SIGNED_ORDER, Jsonb(v1["paired_rounds"]), Jsonb(v1["metrics"])),
        )
        conn.execute(
            "UPDATE followup_reports SET observed_effect=9.99, disposition='follow_up', "
            "report_version=2 WHERE order_code=%s",
            (SIGNED_ORDER,),
        )

    status, current = api.call("GET", f"/retrofits/{SIGNED_ORDER}/follow-up", token=tokens["viewer"])
    assert status == 200 and current["observed_effect"] == 9.99
    status, history = api.call(
        "GET", f"/retrofits/{SIGNED_ORDER}/follow-up/history", token=tokens["viewer"]
    )
    assert status == 200
    assert history["current_version"] == 2
    assert [v["version"] for v in history["versions"]] == [1, 2]
    assert history["versions"][0]["observed_effect"] == pytest.approx(v1_effect, abs=1e-9)

    # Restore is admin-only and brings the archived signature back as current.
    status, _ = api.call(
        "POST", f"/retrofits/{SIGNED_ORDER}/follow-up/versions/1/restore",
        token=tokens["operator"],
    )
    assert status == 403
    status, restored = api.call(
        "POST", f"/retrofits/{SIGNED_ORDER}/follow-up/versions/1/restore",
        token=tokens["admin"],
    )
    assert status == 200, restored
    assert restored["report_version"] == 1
    assert restored["observed_effect"] == pytest.approx(v1_effect, abs=1e-9)

    status, current = api.call("GET", f"/retrofits/{SIGNED_ORDER}/follow-up", token=tokens["viewer"])
    assert current["report_version"] == 1
    assert current["observed_effect"] == pytest.approx(v1_effect, abs=1e-9)

    # A certified order cannot be re-certified through the sign endpoint, so
    # the signed current report cannot be silently replaced there either.
    status, body = api.call(
        "POST", f"/retrofits/{SIGNED_ORDER}/follow-up", token=tokens["admin"]
    )
    assert status == 409
    assert "unsigned order" in body["detail"]


def test_restore_unknown_version_is_404(api, tokens, guard_orders):
    status, body = api.call(
        "POST", f"/retrofits/{SIGNED_ORDER}/follow-up/versions/42/restore",
        token=tokens["admin"],
    )
    assert status == 404
