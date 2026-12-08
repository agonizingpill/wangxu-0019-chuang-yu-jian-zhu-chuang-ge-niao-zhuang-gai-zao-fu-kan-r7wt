"""Issue an immutable controlled before-and-after field report.

Each signing creates a new version in ``followup_report_versions`` while
``followup_reports`` always holds the single current report for an order.
Superseded signatures stay in the ledger and can be inspected or restored,
so a signed order can never be overwritten into unrecoverability.
"""
from psycopg.types.json import Jsonb

from core.errors import DomainError
from domain.catalog import building
from domain.matched_patrols import load_rounds, pair_rounds
from domain.retrofits import order


def report(conn, code):
    row = conn.execute("SELECT * FROM followup_reports WHERE order_code=%s", (code,)).fetchone()
    if row is None:
        raise DomainError(404, "Signed follow-up evidence not found")
    return row


def history(conn, code):
    order(conn, code)
    current = conn.execute(
        "SELECT report_version FROM followup_reports WHERE order_code=%s", (code,)
    ).fetchone()
    versions = conn.execute(
        "SELECT id, order_code, version, observed_effect, disposition, paired_rounds, metrics, "
        "signed_by, signed_at, restored_from_version, superseded_at, superseded_by "
        "FROM followup_report_versions WHERE order_code=%s ORDER BY version",
        (code,),
    ).fetchall()
    return {
        "order_code": code,
        "current_version": current["report_version"] if current else None,
        "versions": versions,
    }


def version_detail(conn, code, version):
    row = conn.execute(
        "SELECT * FROM followup_report_versions WHERE order_code=%s AND version=%s",
        (code, version),
    ).fetchone()
    if row is None:
        raise DomainError(404, "Signed report version not found")
    return row


def restore_version(conn, code, version, actor):
    """Move the current pointer back to an archived signed snapshot.

    The version ledger is append-only; restoration never deletes or rewrites
    any signature, and the restore action itself is captured by the audit log.
    """
    pending = order(conn, code)
    building(conn, pending["building_code"], lock=True)
    archived = version_detail(conn, code, version)
    current = conn.execute(
        "SELECT report_version FROM followup_reports WHERE order_code=%s FOR UPDATE", (code,)
    ).fetchone()
    if current is None:
        raise DomainError(409, "Order has no current signed report to restore")
    if current["report_version"] == version:
        return report(conn, code)
    conn.execute(
        "UPDATE followup_reports SET observed_effect=%s, disposition=%s, paired_rounds=%s, metrics=%s, "
        "signed_by=%s, signed_at=%s, report_version=%s, restored_from_version=%s "
        "WHERE order_code=%s",
        (archived["observed_effect"], archived["disposition"], Jsonb(archived["paired_rounds"]),
         Jsonb(archived["metrics"]), archived["signed_by"], archived["signed_at"],
         version, version, code),
    )
    return report(conn, code)


def aggregate(readings, arm):
    effort = sum(item[f"{arm}_effort"] for item in readings)
    total = sum(item[f"{arm}_count"] for item in readings)
    return {"effective_minutes": effort / 100, "incidents": total, "rate_per_100": total * 10000 / effort}


def summarize(matched):
    before, after = zip(*matched, strict=True) if matched else ((), ())
    if any(len({item["survey_date"] for item in side}) < 3 for side in (before, after)):
        raise DomainError(409, "Before and after each need three matched patrol days with complete control evidence")
    metrics = {
        era: {arm: aggregate(readings, arm) for arm in ("target", "control")}
        for era, readings in (("before", before), ("after", after))
    }
    if any(item["effective_minutes"] < 60 for era in metrics.values() for item in era.values()):
        raise DomainError(409, "Each target and control phase needs 60 matched effective patrol minutes")
    effect = (
        metrics["after"]["target"]["rate_per_100"] - metrics["before"]["target"]["rate_per_100"]
        - metrics["after"]["control"]["rate_per_100"] + metrics["before"]["control"]["rate_per_100"]
    )
    return metrics, effect


def sign(conn, code, actor):
    pending = order(conn, code)
    building(conn, pending["building_code"], lock=True)
    pending = order(conn, code)
    if pending["state"] != "installed":
        raise DomainError(409, "Certification requires a verified installation and an unsigned order")
    if pending["installed_by"] == actor:
        raise DomainError(409, "Installer and certifying inspector must be different")
    before, after = load_rounds(conn, pending)
    matched = pair_rounds(before, after)
    metrics, effect = summarize(matched)
    evidence = [
        {"before_round": early["code"], "after_round": late["code"],
         "before_day": early["survey_date"].isoformat(), "after_day": late["survey_date"].isoformat(),
         "band": early["band"], "weather": early["weather"]}
        for early, late in matched
    ]
    disposition = "close_out" if effect < -1e-9 else "follow_up"

    current = conn.execute(
        "SELECT report_version FROM followup_reports WHERE order_code=%s FOR UPDATE", (code,)
    ).fetchone()
    version = (current["report_version"] + 1) if current else 1
    conn.execute(
        "INSERT INTO followup_report_versions "
        "(order_code, version, observed_effect, disposition, paired_rounds, metrics, signed_by) "
        "VALUES (%s,%s,%s,%s,%s,%s,%s)",
        (code, version, effect, disposition, Jsonb(evidence), Jsonb(metrics), actor),
    )
    if current is not None:
        conn.execute(
            "UPDATE followup_report_versions SET superseded_at=now(), superseded_by=%s "
            "WHERE order_code=%s AND version=%s AND superseded_at IS NULL",
            (actor, code, current["report_version"]),
        )
    return conn.execute(
        "INSERT INTO followup_reports (order_code, observed_effect, disposition, paired_rounds, metrics, signed_by, "
        "report_version) VALUES (%s,%s,%s,%s,%s,%s,%s) "
        "ON CONFLICT (order_code) DO UPDATE SET "
        "observed_effect=EXCLUDED.observed_effect, disposition=EXCLUDED.disposition, "
        "paired_rounds=EXCLUDED.paired_rounds, metrics=EXCLUDED.metrics, signed_by=EXCLUDED.signed_by, "
        "signed_at=now(), report_version=EXCLUDED.report_version, restored_from_version=NULL "
        "RETURNING *",
        (code, effect, disposition, Jsonb(evidence), Jsonb(metrics), actor, version),
    ).fetchone()
