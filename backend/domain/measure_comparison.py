"""Compare anti-collision measures across comparable retrofit orders.

The comparison never pools raw bird counts: each order already carries a
effort-normalized, control-adjusted effect (the signed DiD rate difference,
or a live preview for an unsigned but installed order). Orders are admitted
only when their target pane shares the target window's building, facade and
glazing. A measure is recommendable only when at least two distinct orders
contribute a current effect. Both per-order equal weighting and actual
patrol-volume weighting are always reported so a weighting-driven flip stays
visible and every number is traceable to its orders.
"""
from datetime import datetime, timezone
from statistics import mean

from psycopg.types.json import Jsonb

from core.errors import DomainError
from domain.catalog import pane
from domain.matched_patrols import load_rounds, pair_rounds
from domain.reports import summarize
from domain.retrofits import Measure

MIN_DISTINCT_ORDERS = 2
WEIGHT_EQUAL = "equal_order"
WEIGHT_VOLUME = "patrol_volume"
WEIGHTINGS = (WEIGHT_EQUAL, WEIGHT_VOLUME)
VOLUME_BASIS = "matched_effective_minutes"

MEASURE_LABELS = {
    Measure.EXTERIOR_PATTERN.value: "外侧图案",
    Measure.EXTERNAL_SCREEN.value: "外部屏网",
    Measure.OPAQUE_PANEL.value: "不透光挡板",
}

WEIGHTING_LABELS = {
    WEIGHT_EQUAL: "逐单等权",
    WEIGHT_VOLUME: "按实际巡查量加权",
}

EFFECT_UNIT = "每 100 有效分钟的双重差分观察率差（施工后减施工前，再减对照窗同期差）；负值表示鸟撞下降"


def measure_label(code):
    return MEASURE_LABELS.get(code, code)


def parse_measures(value):
    if not value:
        return None
    codes = [part.strip() for part in value.split(",") if part.strip()]
    if not codes:
        return None
    return validate_measures(codes)


def validate_measures(codes):
    normalized = []
    for code in codes:
        try:
            normalized.append(Measure(code).value)
        except ValueError:
            raise DomainError(
                422, f"Unknown measure {code!r}; expected one of {', '.join(m.value for m in Measure)}"
            ) from None
    # Preserve request order while de-duplicating.
    return list(dict.fromkeys(normalized))


def normalize_weighting(value):
    if value not in WEIGHTINGS:
        raise DomainError(422, f"weighting must be one of {', '.join(WEIGHTINGS)}")
    return value


def _iso(value):
    return value.isoformat() if isinstance(value, datetime) else value


def cohort_orders(conn, target):
    """All retrofit orders whose treated target pane matches the target class."""
    return conn.execute(
        "SELECT r.*, tp.facade AS target_facade, tp.glazing AS target_glazing, "
        "tp.area_m2 AS target_area_m2, tp.reflectance AS target_reflectance, "
        "CASE WHEN f.order_code IS NOT NULL THEN 'certified' "
        "WHEN r.installed_on IS NOT NULL THEN 'installed' ELSE 'planned' END AS state, "
        "f.report_version AS report_version "
        "FROM retrofit_orders r "
        "JOIN facade_panes tp ON tp.building_code = r.building_code AND tp.code = r.target_pane "
        "LEFT JOIN followup_reports f ON f.order_code = r.code "
        "WHERE r.building_code = %s AND tp.facade = %s AND tp.glazing = %s "
        "ORDER BY r.measure, r.opened_at, r.code",
        (target["building_code"], target["facade"], target["glazing"]),
    ).fetchall()


def volume_breakdown(metrics):
    total = target_total = control_total = 0.0
    for era in ("before", "after"):
        for arm in ("target", "control"):
            minutes = float(metrics[era][arm]["effective_minutes"])
            total += minutes
            if arm == "target":
                target_total += minutes
            else:
                control_total += minutes
    return {
        "total_effective_minutes": round(total, 3),
        "target_effective_minutes": round(target_total, 3),
        "control_effective_minutes": round(control_total, 3),
        "basis": VOLUME_BASIS,
    }


def order_trace(conn, order):
    """Resolve one order's current effect and the evidence behind it."""
    base = {
        "order_code": order["code"],
        "measure": order["measure"],
        "measure_label": measure_label(order["measure"]),
        "state": order["state"],
        "target_pane": order["target_pane"],
        "control_pane": order["control_pane"],
        "opened_at": _iso(order["opened_at"]),
        "installed_on": order["installed_on"].isoformat() if order["installed_on"] else None,
        "installed_by": order["installed_by"],
        "current_effect": None,
        "effect_source": "unavailable",
        "disposition": None,
        "report_version": None,
        "signed_by": None,
        "signed_at": None,
        "matched_round_count": None,
        "patrol_volume": None,
        "metrics": None,
        "paired_rounds": None,
        "effect_error": None,
        "evidence": {
            "order": f"/retrofits/{order['code']}",
            "follow_up": f"/retrofits/{order['code']}/follow-up",
            "history": f"/retrofits/{order['code']}/follow-up/history",
        },
    }
    report = conn.execute(
        "SELECT * FROM followup_reports WHERE order_code=%s", (order["code"],)
    ).fetchone()
    if report is not None:
        metrics = report["metrics"]
        base.update({
            "current_effect": float(report["observed_effect"]),
            "effect_source": "signed_report",
            "disposition": report["disposition"],
            "report_version": report["report_version"],
            "signed_by": report["signed_by"],
            "signed_at": _iso(report["signed_at"]),
            "matched_round_count": len(report["paired_rounds"]),
            "patrol_volume": volume_breakdown(metrics),
            "metrics": metrics,
            "paired_rounds": report["paired_rounds"],
        })
        return base

    if order["installed_on"] is None:
        base["effect_error"] = "改造单尚未登记施工回执，缺少施工日，无法划分前后窗口"
        return base

    # Unsigned but installed: compute the same current effect the signing
    # endpoint would produce, so late updates to unsigned orders are visible.
    try:
        before, after = load_rounds(conn, order)
        matched = pair_rounds(before, after)
        metrics, effect = summarize(matched)
    except DomainError as exc:
        base["effect_source"] = "live_preview"
        base["effect_error"] = exc.detail
        return base
    base.update({
        "current_effect": round(float(effect), 6),
        "effect_source": "live_preview",
        "disposition": "close_out" if effect < -1e-9 else "follow_up",
        "matched_round_count": len(matched),
        "patrol_volume": volume_breakdown(metrics),
        "metrics": metrics,
        "paired_rounds": [
            {"before_round": early["code"], "after_round": late["code"],
             "before_day": early["survey_date"].isoformat(), "after_day": late["survey_date"].isoformat(),
             "band": early["band"], "weather": early["weather"]}
            for early, late in matched
        ],
    })
    return base


def _rank(score_by_measure):
    return [
        {"measure": code, "measure_label": measure_label(code), "score": round(score, 6)}
        for code, score in sorted(score_by_measure.items(), key=lambda item: (item[1], item[0]))
    ]


def build_group(conn, measure, orders):
    traces = [order_trace(conn, order) for order in orders]
    evaluated = [item for item in traces if item["current_effect"] is not None]
    effects = [item["current_effect"] for item in evaluated]

    equal_score = round(mean(effects), 6) if effects else None
    weights = []
    weighted_score = None
    total_volume = 0.0
    if evaluated and all(item["patrol_volume"] for item in evaluated):
        volumes = [item["patrol_volume"]["total_effective_minutes"] for item in evaluated]
        total_volume = sum(volumes)
        if total_volume > 0:
            weighted_score = round(
                sum(volume * effect for volume, effect in zip(volumes, effects)) / total_volume, 6
            )
            weights = [
                {
                    "order_code": item["order_code"],
                    "volume_minutes": item["patrol_volume"]["total_effective_minutes"],
                    "weight_share": round(item["patrol_volume"]["total_effective_minutes"] / total_volume, 6),
                    "effect": item["current_effect"],
                }
                for item in evaluated
            ]

    distinct_count = len({order["code"] for order in orders})
    evaluated_count = len({item["order_code"] for item in evaluated})
    satisfied = distinct_count >= MIN_DISTINCT_ORDERS and evaluated_count >= MIN_DISTINCT_ORDERS
    return {
        "measure": measure,
        "measure_label": measure_label(measure),
        "distinct_order_count": distinct_count,
        "evaluated_order_count": evaluated_count,
        "signed_order_count": sum(item["effect_source"] == "signed_report" for item in traces),
        "live_preview_order_count": sum(item["effect_source"] == "live_preview" for item in traces),
        "eligible": satisfied,
        "gate": {
            "min_distinct_orders": MIN_DISTINCT_ORDERS,
            "distinct_order_count": distinct_count,
            "evaluated_order_count": evaluated_count,
            "satisfied": satisfied,
        },
        "equal_order": {
            "aggregation": "arithmetic_mean_of_distinct_order_effects",
            "score": equal_score,
            "order_effects": [
                {"order_code": item["order_code"], "effect": item["current_effect"],
                 "effect_source": item["effect_source"]}
                for item in evaluated
            ],
        },
        "patrol_volume": {
            "aggregation": "weighted_mean_by_actual_patrol_volume",
            "weight_basis": VOLUME_BASIS,
            "weight_description": "各单配对轮次在施工前后、目标与对照四格的有效巡查分钟之和",
            "score": weighted_score,
            "total_volume_minutes": round(total_volume, 3),
            "weights": weights,
        },
        "orders": traces,
    }


def _basis_text(weighting, winner_label, diverges, alternative_winner):
    if weighting == WEIGHT_EQUAL:
        text = (
            "采用逐单等权口径：队列内每张满足同朝向、同玻璃且通过至少两张不同改造单门槛的单据，"
            "都作为一个独立复勘证据单位，对其当前效应取算术平均；效应已是每百有效分钟的对照率差，"
            "不再合并原始鸟数，因此一两扇大面积或高巡查量窗不会主导结论。排序取效应最小（最负）者。"
        )
    else:
        text = (
            "采用按实际巡查量加权口径：以每张单复勘 metrics 中配对轮次四格的有效巡查分钟为权重，"
            "对各单当前效应加权平均，巡查工作量越足的单据权重越高；排序取加权效应最小（最负）者。"
        )
    if diverges and alternative_winner:
        text += (
            f"注意：另一种口径推荐 {measure_label(alternative_winner)}，两种权重结论不一致，"
            "已在 weightings 中并列保留全部单据效应与权重，需由主管结合采用依据复核。"
        )
    return text + f"本次采用口径为「{WEIGHTING_LABELS[weighting]}」，推荐措施：{winner_label}。"


def compare_measures(conn, target_code, *, measures=None, weighting=WEIGHT_EQUAL):
    weighting = normalize_weighting(weighting)
    target = pane(conn, target_code)
    rows = cohort_orders(conn, target)
    by_measure = {}
    for row in rows:
        by_measure.setdefault(row["measure"], []).append(row)

    requested = validate_measures(measures) if isinstance(measures, list) else parse_measures(measures)
    if requested is None:
        requested = sorted(by_measure.keys())

    groups = [build_group(conn, code, by_measure.get(code, [])) for code in requested]
    eligible = [group for group in groups if group["eligible"]]

    equal_scores = {g["measure"]: g["equal_order"]["score"] for g in eligible if g["equal_order"]["score"] is not None}
    volume_scores = {g["measure"]: g["patrol_volume"]["score"] for g in eligible if g["patrol_volume"]["score"] is not None}
    equal_ranking = _rank(equal_scores)
    volume_ranking = _rank(volume_scores)
    equal_winner = equal_ranking[0]["measure"] if equal_ranking else None
    volume_winner = volume_ranking[0]["measure"] if volume_ranking else None
    diverges = bool(equal_winner and volume_winner and equal_winner != volume_winner)

    gaps = []
    for group in groups:
        if not group["eligible"]:
            gaps.append(
                f"措施「{group['measure_label']}」（{group['measure']}）在同楼、同朝向（{target['facade']}）、"
                f"同玻璃（{target['glazing']}）队列中只有 {group['evaluated_order_count']} 张具备当前效应的"
                f"不同改造单（要求至少 {MIN_DISTINCT_ORDERS} 张），证据不足，不参与推荐"
            )
    if not rows:
        gaps.append(
            f"目标窗 {target_code} 所在建筑没有任何 {target['facade']} 朝向、{target['glazing']} 玻璃的改造单复勘"
        )
    if len(eligible) < 2 and not gaps:
        gaps.append("可比较的措施类别不足两类，无法给出措施推荐")

    if len(eligible) < 2:
        status = "insufficient_evidence"
        recommendation = None
        basis = {
            "selected_weighting": weighting,
            "rule": EFFECT_UNIT,
            "decision": "证据不足，不出推荐",
            "gaps": gaps,
            "lineage": [],
        }
    else:
        status = "recommended"
        ranking = equal_ranking if weighting == WEIGHT_EQUAL else volume_ranking
        winner = ranking[0]["measure"]
        winner_group = next(group for group in eligible if group["measure"] == winner)
        winner_score = winner_group["equal_order"]["score"] if weighting == WEIGHT_EQUAL else winner_group["patrol_volume"]["score"]
        alternative = volume_winner if weighting == WEIGHT_EQUAL else equal_winner
        basis_text = _basis_text(weighting, measure_label(winner), diverges, alternative)
        recommendation = {
            "measure": winner,
            "measure_label": measure_label(winner),
            "weighting": weighting,
            "weighting_label": WEIGHTING_LABELS[weighting],
            "score": winner_score,
            "score_unit": EFFECT_UNIT,
            "ranking": ranking,
            "basis": basis_text,
        }
        basis = {
            "selected_weighting": weighting,
            "rule": EFFECT_UNIT,
            "policy": basis_text,
            "diverges_between_weightings": diverges,
            "equal_order_winner": equal_winner,
            "patrol_volume_winner": volume_winner,
            "lineage": [
                {
                    "order_code": item["order_code"],
                    "measure": group["measure"],
                    "current_effect": item["current_effect"],
                    "effect_source": item["effect_source"],
                    "report_version": item["report_version"],
                    "follow_up": item["evidence"]["follow_up"],
                    "history": item["evidence"]["history"],
                }
                for group in eligible for item in group["orders"]
                if item["current_effect"] is not None
            ],
        }

    return {
        "schema": "measure-comparison/v1",
        "target": {
            "pane_code": target["code"],
            "building_code": target["building_code"],
            "facade": target["facade"],
            "glazing": target["glazing"],
            "area_m2": target["area_m2"],
            "reflectance": target["reflectance"],
        },
        "cohort_criteria": {
            "building_code": target["building_code"],
            "facade": target["facade"],
            "glazing": target["glazing"],
            "inclusion": "仅纳入改造单目标窗与目标窗同楼、同朝向、同玻璃材质的单据；不合并原始鸟数",
            "min_distinct_orders_per_measure": MIN_DISTINCT_ORDERS,
            "effect_definition": EFFECT_UNIT,
        },
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "requested_measures": requested,
        "selected_weighting": weighting,
        "status": status,
        "recommendation": recommendation,
        "weightings": {
            WEIGHT_EQUAL: {
                "label": WEIGHTING_LABELS[WEIGHT_EQUAL],
                "winner": equal_winner,
                "scores": equal_scores,
                "ranking": equal_ranking,
            },
            WEIGHT_VOLUME: {
                "label": WEIGHTING_LABELS[WEIGHT_VOLUME],
                "winner": volume_winner,
                "weight_basis": VOLUME_BASIS,
                "scores": volume_scores,
                "ranking": volume_ranking,
            },
        },
        "method_divergence": {
            "diverges": diverges,
            "equal_order_winner": equal_winner,
            "patrol_volume_winner": volume_winner,
        },
        "measures": groups,
        "evidence_gaps": gaps,
        "adoption_basis": basis,
    }


def issue_snapshot(conn, target_code, actor, *, measures=None, weighting=WEIGHT_EQUAL):
    weighting = normalize_weighting(weighting)
    requested = validate_measures(measures) if measures else None
    result = compare_measures(
        conn, target_code, measures=requested if requested is not None else None, weighting=weighting
    )
    target = result["target"]
    row = conn.execute(
        "INSERT INTO measure_recommendation_snapshots "
        "(target_pane_code, building_code, weighting, measures_filter, status, recommendation, comparison, basis, created_by) "
        "VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s) RETURNING id, created_at",
        (target_code, target["building_code"], weighting,
         Jsonb(result["requested_measures"] or []), result["status"],
         Jsonb(result["recommendation"]) if result["recommendation"] is not None else None,
         Jsonb(result), Jsonb(result["adoption_basis"]), actor),
    ).fetchone()
    result["snapshot_id"] = row["id"]
    result["snapshot_created_at"] = row["created_at"].isoformat()
    result["recorded_by"] = actor
    return result


def list_snapshots(conn, target_code, limit=20):
    return conn.execute(
        "SELECT id, target_pane_code, building_code, weighting, measures_filter, status, "
        "recommendation, created_by, created_at "
        "FROM measure_recommendation_snapshots WHERE target_pane_code=%s "
        "ORDER BY id DESC LIMIT %s",
        (target_code, limit),
    ).fetchall()


def get_snapshot(conn, snapshot_id):
    row = conn.execute(
        "SELECT * FROM measure_recommendation_snapshots WHERE id=%s", (snapshot_id,)
    ).fetchone()
    if row is None:
        raise DomainError(404, "Measure recommendation snapshot not found")
    return row
