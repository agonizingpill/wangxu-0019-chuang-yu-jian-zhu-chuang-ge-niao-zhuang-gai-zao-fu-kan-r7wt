"""Tests for the cross-order measure comparison recommendation."""
import pytest

from conftest import make_pane


def test_comparison_requires_authentication(api):
    status, body = api.call("GET", "/panes/LAN-W09/measure-comparison")
    assert status == 401
    assert "detail" in body


def test_flip_scenario_equal_vs_volume(api, tokens):
    status, result = api.call(
        "GET", "/panes/LAN-W09/measure-comparison", token=tokens["viewer"]
    )
    assert status == 200, result
    assert result["schema"] == "measure-comparison/v1"
    assert result["status"] == "recommended"
    assert result["target"]["pane_code"] == "LAN-W09"
    assert result["target"]["facade"] == "west"
    assert result["target"]["glazing"] == "mirror"
    assert result["cohort_criteria"]["min_distinct_orders_per_measure"] == 2

    # Default adoption basis is per-order equal weighting.
    assert result["selected_weighting"] == "equal_order"
    assert result["recommendation"]["measure"] == "exterior_pattern"
    assert result["recommendation"]["score"] == pytest.approx(-2.666667, abs=1e-5)

    weightings = result["weightings"]
    assert weightings["equal_order"]["winner"] == "exterior_pattern"
    assert weightings["equal_order"]["scores"]["exterior_pattern"] == pytest.approx(-2.666667, abs=1e-5)
    assert weightings["equal_order"]["scores"]["external_screen"] == pytest.approx(-1.5, abs=1e-5)

    assert weightings["patrol_volume"]["winner"] == "external_screen"
    assert weightings["patrol_volume"]["scores"]["exterior_pattern"] == pytest.approx(-1.111111, abs=1e-5)
    assert weightings["patrol_volume"]["scores"]["external_screen"] == pytest.approx(-1.388889, abs=1e-5)
    assert result["method_divergence"] == {
        "diverges": True,
        "equal_order_winner": "exterior_pattern",
        "patrol_volume_winner": "external_screen",
    }

    groups = {g["measure"]: g for g in result["measures"]}
    assert set(groups) == {"exterior_pattern", "external_screen", "opaque_panel"}

    pattern_orders = {o["order_code"]: o for o in groups["exterior_pattern"]["orders"]}
    assert set(pattern_orders) == {"LAN-RT-WP01", "LAN-RT-WP02"}
    assert pattern_orders["LAN-RT-WP01"]["current_effect"] == pytest.approx(-1 / 3, abs=1e-9)
    assert pattern_orders["LAN-RT-WP02"]["current_effect"] == pytest.approx(-5.0, abs=1e-9)
    assert pattern_orders["LAN-RT-WP01"]["effect_source"] == "signed_report"
    assert pattern_orders["LAN-RT-WP01"]["report_version"] == 1
    assert pattern_orders["LAN-RT-WP01"]["patrol_volume"]["total_effective_minutes"] == 1200.0
    assert pattern_orders["LAN-RT-WP02"]["patrol_volume"]["total_effective_minutes"] == 240.0
    # Weights are exposed so the weighted score is recomputable from the payload.
    pv = groups["exterior_pattern"]["patrol_volume"]
    assert [w["order_code"] for w in pv["weights"]] == ["LAN-RT-WP01", "LAN-RT-WP02"]
    assert pv["weights"][0]["weight_share"] == pytest.approx(1200 / 1440, abs=1e-6)
    assert pv["score"] == pytest.approx(-1600 / 1440, abs=1e-6)

    screen_orders = {o["order_code"]: o for o in groups["external_screen"]["orders"]}
    assert set(screen_orders) == {"LAN-RT-WS01", "LAN-RT-WS02"}

    # The single-order opaque measure fails the two-distinct-order gate.
    opaque = groups["opaque_panel"]
    assert opaque["distinct_order_count"] == 1
    assert opaque["eligible"] is False
    assert opaque["gate"]["satisfied"] is False
    assert any("opaque_panel" in gap and "至少 2 张" in gap for gap in result["evidence_gaps"])

    # Cohort filtering: west-clear and east-mirror orders must not appear.
    all_codes = {o["order_code"] for g in result["measures"] for o in g["orders"]}
    assert "LAN-RT-WC01" not in all_codes  # west but clear glazing
    assert "LAN-RT-EC01" not in all_codes  # mirror but east facade

    # Traceability links and adoption basis are present.
    lineage = result["adoption_basis"]["lineage"]
    lineage_codes = {item["order_code"] for item in lineage}
    assert {"LAN-RT-WP01", "LAN-RT-WP02", "LAN-RT-WS01", "LAN-RT-WS02"} <= lineage_codes
    for item in lineage:
        assert item["follow_up"].endswith("/follow-up")
        assert item["history"].endswith("/follow-up/history")
    assert "逐单等权" in result["adoption_basis"]["policy"]
    assert result["recommendation"]["basis"]


def test_volume_weighting_query_changes_adopted_recommendation(api, tokens):
    status, result = api.call(
        "GET", "/panes/LAN-W09/measure-comparison?weighting=patrol_volume",
        token=tokens["operator"],
    )
    assert status == 200, result
    assert result["selected_weighting"] == "patrol_volume"
    assert result["recommendation"]["measure"] == "external_screen"
    assert result["recommendation"]["score"] == pytest.approx(-1.388889, abs=1e-5)
    assert "实际巡查量加权" in result["recommendation"]["basis"]


def test_invalid_weighting_and_measure(api, tokens):
    status, body = api.call(
        "GET", "/panes/LAN-W09/measure-comparison?weighting=bogus", token=tokens["viewer"]
    )
    assert status == 422
    status, body = api.call(
        "GET", "/panes/LAN-W09/measure-comparison?measures=teleport", token=tokens["viewer"]
    )
    assert status == 422


def test_measures_filter_and_gate(api, tokens):
    status, result = api.call(
        "GET", "/panes/LAN-W09/measure-comparison?measures=external_screen",
        token=tokens["viewer"],
    )
    assert status == 200
    assert [g["measure"] for g in result["measures"]] == ["external_screen"]
    # The single group itself passes the two-order gate, but a comparison
    # recommendation needs at least two eligible measure categories.
    assert result["measures"][0]["eligible"] is True
    assert result["status"] == "insufficient_evidence"
    assert result["recommendation"] is None
    assert any("不足两类" in gap for gap in result["evidence_gaps"])

    status, result = api.call(
        "GET", "/panes/LAN-W09/measure-comparison?measures=opaque_panel",
        token=tokens["viewer"],
    )
    assert status == 200
    assert result["status"] == "insufficient_evidence"
    assert result["recommendation"] is None
    assert result["measures"][0]["eligible"] is False

    status, result = api.call(
        "GET", "/panes/LAN-W09/measure-comparison?measures=exterior_pattern,opaque_panel",
        token=tokens["viewer"],
    )
    assert status == 200
    assert result["status"] == "insufficient_evidence"
    assert result["recommendation"] is None


def test_insufficient_evidence_for_empty_cohort(api, tokens):
    make_pane("LAN-S01", facade="south", glazing="mirror", area=3.2, reflectance=0.6)
    status, result = api.call(
        "GET", "/panes/LAN-S01/measure-comparison", token=tokens["viewer"]
    )
    assert status == 200
    assert result["status"] == "insufficient_evidence"
    assert result["recommendation"] is None
    assert result["evidence_gaps"]
    assert "LAN-S01" in result["evidence_gaps"][0]


def test_different_glazing_target_cohort(api, tokens):
    make_pane("LAN-WC9", facade="west", glazing="clear", area=2.6, reflectance=0.12)
    status, result = api.call(
        "GET", "/panes/LAN-WC9/measure-comparison", token=tokens["viewer"]
    )
    assert status == 200
    assert result["status"] == "insufficient_evidence"
    # Only the west-clear external_screen order exists for this class.
    assert [g["measure"] for g in result["measures"]] == ["external_screen"]
    assert result["measures"][0]["distinct_order_count"] == 1


def test_route_aliases_and_building_scope(api, tokens):
    for path in (
        "/buildings/LAN-EAST/measure-comparison?target_pane=LAN-W09",
        "/measure-comparisons?target_pane=LAN-W09",
        "/retrofits/measure-comparison?target_pane=LAN-W09",
    ):
        status, result = api.call("GET", path, token=tokens["viewer"])
        assert status == 200, (path, result)
        assert result["recommendation"]["measure"] == "exterior_pattern"

    status, _ = api.call(
        "GET", "/buildings/NO-SUCH-BUILDING/measure-comparison?target_pane=LAN-W09",
        token=tokens["viewer"],
    )
    assert status == 404


def test_recommendation_snapshot_lifecycle_and_roles(api, tokens):
    # Viewer cannot issue a recommendation snapshot.
    status, body = api.call(
        "POST", "/panes/LAN-W09/measure-recommendations",
        token=tokens["viewer"], body={"weighting": "equal_order"},
    )
    assert status == 403

    # Operator issues a volume-weighted adoption record.
    status, result = api.call(
        "POST", "/panes/LAN-W09/measure-recommendations",
        token=tokens["operator"], body={"weighting": "patrol_volume"},
    )
    assert status == 201, result
    snapshot_id = result["snapshot_id"]
    assert result["recommendation"]["measure"] == "external_screen"
    assert result["snapshot_created_at"]
    assert result["recorded_by"] == "operator"

    status, listing = api.call(
        "GET", "/panes/LAN-W09/measure-recommendations", token=tokens["viewer"]
    )
    assert status == 200
    assert any(s["id"] == snapshot_id for s in listing["snapshots"])

    status, detail = api.call(
        "GET", f"/measure-recommendations/{snapshot_id}", token=tokens["viewer"]
    )
    assert status == 200
    assert detail["status"] == "recommended"
    assert detail["weighting"] == "patrol_volume"
    assert detail["comparison"]["method_divergence"]["diverges"] is True
    assert detail["basis"]["selected_weighting"] == "patrol_volume"
    assert len(detail["basis"]["lineage"]) == 4

    status, missing = api.call(
        "GET", "/measure-recommendations/999999", token=tokens["admin"]
    )
    assert status == 404
