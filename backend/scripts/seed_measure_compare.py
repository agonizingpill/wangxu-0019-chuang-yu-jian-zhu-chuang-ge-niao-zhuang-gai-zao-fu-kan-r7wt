"""Seed the west-wing measure-comparison demo scenario.

Builds LAN-EAST's next west mirror window ``LAN-W09`` plus seven comparable
retrofit orders:

* exterior_pattern: two west-mirror orders -- one large/high-volume (WP01,
  weak effect) and one small/low-volume (WP02, strong effect);
* external_screen: two west-mirror orders -- one large/high-volume (WS01,
  strong effect) and one small/low-volume (WS02, weak-moderate effect);
* opaque_panel: a single west-mirror order (evidence gate fails);
* external_screen on a west *clear* pane and exterior_pattern on an *east*
  mirror pane (cohort exclusions).

The counts are chosen so per-order DiD effects give:
  equal-order mean   -> exterior_pattern (-2.667) beats external_screen (-1.500)
  volume-weighted    -> external_screen (-1.389) beats exterior_pattern (-1.111)

Run inside the backend image:  python -m scripts.seed_measure_compare
"""
from datetime import date, timedelta

from psycopg.types.json import Jsonb  # noqa: F401  (kept for script-local SQL helpers)

from core.bootstrap import migrate
from core.db import transaction
from domain.catalog import PaneInput, register_pane
from domain.measure_comparison import compare_measures
from domain.retrofits import InstallationInput, Measure, OrderInput, open_order, record_installation
from domain.reports import sign
from scripts.seed_demo import demo

BUILDING = "LAN-EAST"
TARGET = "LAN-W09"


def spread(total, n):
    base, extra = divmod(int(total), n)
    return [base + (1 if i < extra else 0) for i in range(n)]


def ensure_pane(conn, code, facade, glazing, area, reflectance, greenery=6):
    exists = conn.execute("SELECT 1 FROM facade_panes WHERE code=%s", (code,)).fetchone()
    if exists:
        return
    register_pane(conn, PaneInput(
        code=code, building_code=BUILDING, facade=facade, glazing=glazing,
        area_m2=area, reflectance=reflectance, greenery_distance_m=greenery,
    ))


def ensure_screening(conn, pane_code):
    row = conn.execute(
        "SELECT id FROM pane_screenings WHERE pane_code=%s ORDER BY id DESC LIMIT 1", (pane_code,)
    ).fetchone()
    if row:
        return row["id"]
    # Direct attested-style screening row; the worker model path is covered by
    # the main demo seed flow and tests.
    return conn.execute(
        "INSERT INTO pane_screenings (pane_code, exposure_minutes, predicted_incidents, "
        "training_digest, training_count) VALUES (%s, 360, 1.25, %s, 270) RETURNING id",
        (pane_code, "a" * 64),
    ).fetchone()["id"]


def add_evidence(conn, tag, d0, *, high_volume, totals, target, control):
    """Create matched-format rounds; every order gets >=3 paired days."""
    if high_volume:
        before_offsets = [-20, -17, -14, -11, -8]
        after_offsets = [3, 6, 9, 12, 15]
        search_minutes, coverage_pct = 60, 100
    else:
        before_offsets = [-18, -12, -6]
        after_offsets = [4, 10, 16]
        search_minutes, coverage_pct = 25, 80

    bt, bc, at, ac = totals
    schedule = (
        ("B", before_offsets, (spread(bt, len(before_offsets)), spread(bc, len(before_offsets)))),
        ("A", after_offsets, (spread(at, len(after_offsets)), spread(ac, len(after_offsets)))),
    )
    for era, offsets, (target_counts, control_counts) in schedule:
        for i, offset in enumerate(offsets):
            day = d0 + timedelta(days=offset)
            round_code = f"LAN-RD-{tag}-{era}{i + 1}"
            conn.execute(
                "INSERT INTO patrol_rounds (code,building_code,survey_date,band,weather,recorded_by) "
                "VALUES (%s,%s,%s,'morning','bright','operator') ON CONFLICT (code) DO NOTHING",
                (round_code, BUILDING, day),
            )
            for pane_code, counts in ((target, target_counts), (control, control_counts)):
                conn.execute(
                    "INSERT INTO pane_observations "
                    "(round_code,pane_code,building_code,search_minutes,coverage_pct,incidents) "
                    "VALUES (%s,%s,%s,%s,%s,%s) "
                    "ON CONFLICT (round_code,pane_code) DO UPDATE SET "
                    "search_minutes=EXCLUDED.search_minutes, coverage_pct=EXCLUDED.coverage_pct, "
                    "incidents=EXCLUDED.incidents",
                    (round_code, pane_code, BUILDING, search_minutes, coverage_pct, counts[i]),
                )


def create_signed_order(
    conn, *, code, measure, target, control, d0, high_volume, totals, purpose, sign_it=True
):
    ensure_screening(conn, target)
    screening_id = conn.execute(
        "SELECT id FROM pane_screenings WHERE pane_code=%s ORDER BY id DESC LIMIT 1", (target,)
    ).fetchone()["id"]
    open_order(conn, BUILDING, OrderInput(
        code=code, target_pane=target, control_pane=control, screening_id=screening_id,
        measure=Measure(measure), purpose=purpose,
    ), "operator")
    record_installation(conn, code, InstallationInput(
        installed_on=d0, installation_ref=f"LAN-INSTALL-{code[-4:]}",
    ), "operator")
    add_evidence(conn, code[-4:], d0, high_volume=high_volume, totals=totals,
                 target=target, control=control)
    if sign_it:
        return sign(conn, code, "admin")
    return None


def build_west_scenario(conn):
    if conn.execute("SELECT 1 FROM facade_panes WHERE code=%s", (TARGET,)).fetchone():
        return {"already_present": True}

    # The next west window to decide for (no order yet).
    ensure_pane(conn, TARGET, "west", "mirror", 4.5, 0.72, greenery=7)

    # Measure A: exterior_pattern — one large high-volume weak order, one small
    # low-volume strong order.
    ensure_pane(conn, "LAN-W01", "west", "mirror", 8.0, 0.78, greenery=3)
    ensure_pane(conn, "LAN-W02", "west", "mirror", 7.6, 0.75, greenery=4)
    ensure_pane(conn, "LAN-W03", "west", "mirror", 1.2, 0.70, greenery=18)
    ensure_pane(conn, "LAN-W04", "west", "mirror", 1.1, 0.68, greenery=20)
    create_signed_order(
        conn, code="LAN-RT-WP01", measure="exterior_pattern", target="LAN-W01", control="LAN-W02",
        d0=date(2025, 1, 15), high_volume=True, totals=(12, 12, 11, 12),
        purpose="西窗外侧图案复勘：大面积高巡查量单，效应较弱，用于检验等权不被大单带偏",
    )
    create_signed_order(
        conn, code="LAN-RT-WP02", measure="exterior_pattern", target="LAN-W03", control="LAN-W04",
        d0=date(2025, 3, 1), high_volume=False, totals=(9, 6, 6, 6),
        purpose="西窗外侧图案复勘：小面积低巡查量单，效应强，逐单等权时与 WP01 平均",
    )

    # Measure B: external_screen — large high-volume strong order, small
    # low-volume moderate order.
    ensure_pane(conn, "LAN-W05", "west", "mirror", 6.0, 0.74, greenery=5)
    ensure_pane(conn, "LAN-W06", "west", "mirror", 5.8, 0.72, greenery=6)
    ensure_pane(conn, "LAN-W07", "west", "mirror", 1.5, 0.71, greenery=15)
    ensure_pane(conn, "LAN-W08", "west", "mirror", 1.4, 0.69, greenery=17)
    create_signed_order(
        conn, code="LAN-RT-WS01", measure="external_screen", target="LAN-W05", control="LAN-W06",
        d0=date(2025, 4, 15), high_volume=True, totals=(15, 15, 11, 15),
        purpose="西窗外部屏网复勘：大面积高巡查量单，效应强，巡查量加权时主导结论",
    )
    create_signed_order(
        conn, code="LAN-RT-WS02", measure="external_screen", target="LAN-W07", control="LAN-W08",
        d0=date(2025, 6, 1), high_volume=False, totals=(6, 6, 5, 6),
        purpose="西窗外部屏网复勘：小面积低巡查量单，效应中等",
    )

    # Third measure with only one distinct order in the cohort -> gate fails.
    ensure_pane(conn, "LAN-W13", "west", "mirror", 2.6, 0.73, greenery=10)
    ensure_pane(conn, "LAN-W14", "west", "mirror", 2.4, 0.71, greenery=11)
    create_signed_order(
        conn, code="LAN-RT-WO01", measure="opaque_panel", target="LAN-W13", control="LAN-W14",
        d0=date(2025, 7, 20), high_volume=False, totals=(9, 6, 6, 6),
        purpose="西窗不透光挡板复勘：队列内仅一张改造单，不满足至少两张单的推荐门槛",
    )

    # Cohort exclusions: same building but different glazing / facade.
    ensure_pane(conn, "LAN-W11", "west", "clear", 3.0, 0.12, greenery=40)
    ensure_pane(conn, "LAN-W12", "west", "clear", 2.8, 0.10, greenery=42)
    create_signed_order(
        conn, code="LAN-RT-WC01", measure="external_screen", target="LAN-W11", control="LAN-W12",
        d0=date(2025, 9, 5), high_volume=False, totals=(12, 6, 3, 6),
        purpose="西窗清玻璃屏网复勘：玻璃材质不同，不得进入镜面西窗比较队列",
    )
    ensure_pane(conn, "LAN-E15", "east", "mirror", 4.0, 0.75, greenery=5)
    ensure_pane(conn, "LAN-E16", "east", "mirror", 3.8, 0.73, greenery=6)
    create_signed_order(
        conn, code="LAN-RT-EC01", measure="exterior_pattern", target="LAN-E15", control="LAN-E16",
        d0=date(2025, 10, 20), high_volume=False, totals=(12, 6, 3, 6),
        purpose="东楼东向镜面图案复勘：朝向不同，不得进入西窗比较队列",
    )
    return {"already_present": False, "target": TARGET}


def main():
    migrate()
    demo()
    with transaction() as conn:
        built = build_west_scenario(conn)
        result = compare_measures(conn, TARGET)
    print(json_dumps_summary(result, built))


def json_dumps_summary(result, built):
    import json
    summary = {
        "built": built,
        "status": result["status"],
        "recommendation": result["recommendation"],
        "equal_order_winner": result["weightings"]["equal_order"]["winner"],
        "equal_order_scores": result["weightings"]["equal_order"]["scores"],
        "patrol_volume_winner": result["weightings"]["patrol_volume"]["winner"],
        "patrol_volume_scores": result["weightings"]["patrol_volume"]["scores"],
        "diverges": result["method_divergence"]["diverges"],
        "evidence_gaps": result["evidence_gaps"],
        "orders": [
            {"measure": g["measure"], "order": o["order_code"], "effect": o["current_effect"],
             "source": o["effect_source"], "volume": o["patrol_volume"] and o["patrol_volume"]["total_effective_minutes"]}
            for g in result["measures"] for o in g["orders"]
        ],
    }
    return json.dumps(summary, ensure_ascii=False, indent=2)


if __name__ == "__main__":
    main()
