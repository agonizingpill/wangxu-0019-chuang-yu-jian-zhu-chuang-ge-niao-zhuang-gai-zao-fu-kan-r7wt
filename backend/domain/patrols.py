"""Capture explicit survey effort and zeros from comparable inspection rounds."""
from datetime import date
from enum import StrEnum

from pydantic import BaseModel, Field

from core.errors import DomainError
from domain.catalog import Reference, building, local_date, pane


class Band(StrEnum):
    MORNING = "morning"
    MIDDAY = "midday"
    EVENING = "evening"


class Weather(StrEnum):
    BRIGHT = "bright"
    OVERCAST = "overcast"
    WET = "wet"


class RoundInput(BaseModel):
    code: Reference
    survey_date: date
    band: Band
    weather: Weather


class ObservationInput(BaseModel):
    pane_code: Reference
    search_minutes: int = Field(ge=1, le=120)
    coverage_pct: int = Field(ge=1, le=100)
    incidents: int = Field(ge=0, le=50)


class ObservationUpdateInput(BaseModel):
    search_minutes: int = Field(ge=1, le=120)
    coverage_pct: int = Field(ge=1, le=100)
    incidents: int = Field(ge=0, le=50)


def patrol_round(conn, code):
    row = conn.execute("SELECT * FROM patrol_rounds WHERE code=%s", (code,)).fetchone()
    if row is None:
        raise DomainError(404, "Patrol round not found")
    return row


def signed_orders_touching(conn, round_row, pane_code):
    """Certified orders whose frozen follow-up scope contains this observation.

    The scope mirrors ``matched_patrols.load_rounds``: the pane is the order's
    target or control and the round falls in the +-21 day window around the
    installation date (installation day itself is excluded).
    """
    return conn.execute(
        "SELECT r.code FROM retrofit_orders r "
        "JOIN followup_reports f ON f.order_code = r.code "
        "WHERE r.building_code = %s AND %s IN (r.target_pane, r.control_pane) "
        "AND r.installed_on IS NOT NULL "
        "AND %s BETWEEN r.installed_on - 21 AND r.installed_on + 21 "
        "AND %s <> r.installed_on "
        "ORDER BY r.code",
        (round_row["building_code"], pane_code,
         round_row["survey_date"], round_row["survey_date"]),
    ).fetchall()


def assert_observation_editable(conn, round_row, pane_code):
    locked = signed_orders_touching(conn, round_row, pane_code)
    if locked:
        codes = ", ".join(row["code"] for row in locked)
        raise DomainError(
            409,
            f"Late patrol record belongs to signed retrofit order(s) {codes}; the signed "
            "follow-up is frozen and archived. Late records may only update unsigned orders, "
            "and signed reports stay recoverable through /follow-up/history.",
        )


def start_round(conn, building_code, body, actor):
    site = building(conn, building_code, lock=True)
    if not date(2000, 1, 1) <= body.survey_date <= local_date(site):
        raise DomainError(422, "Patrol date must be a completed or ongoing survey day")
    return conn.execute(
        "INSERT INTO patrol_rounds (code,building_code,survey_date,band,weather,recorded_by) "
        "VALUES (%s,%s,%s,%s,%s,%s) RETURNING *",
        (body.code, building_code, body.survey_date, body.band.value, body.weather.value, actor),
    ).fetchone()


def observe(conn, round_code, body):
    round_info = patrol_round(conn, round_code)
    building(conn, round_info["building_code"], lock=True)
    inventory = pane(conn, body.pane_code)
    if inventory["building_code"] != round_info["building_code"]:
        raise DomainError(409, "Only panes at this round's building can be observed")
    assert_observation_editable(conn, round_info, body.pane_code)
    return conn.execute(
        "INSERT INTO pane_observations (round_code,pane_code,building_code,search_minutes,coverage_pct,incidents) "
        "VALUES (%s,%s,%s,%s,%s,%s) RETURNING *",
        (round_code, body.pane_code, round_info["building_code"],
         body.search_minutes, body.coverage_pct, body.incidents),
    ).fetchone()


def update_observation(conn, round_code, pane_code, body):
    """Insert or correct one late observation for an existing round/pane.

    The write is refused whenever the observation feeds a signed order;
    unsigned orders (planned/installed) accept late corrections.
    """
    round_info = patrol_round(conn, round_code)
    building(conn, round_info["building_code"], lock=True)
    inventory = pane(conn, pane_code)
    if inventory["building_code"] != round_info["building_code"]:
        raise DomainError(409, "Only panes at this round's building can be observed")
    assert_observation_editable(conn, round_info, pane_code)
    row = conn.execute(
        "INSERT INTO pane_observations (round_code,pane_code,building_code,search_minutes,coverage_pct,incidents) "
        "VALUES (%s,%s,%s,%s,%s,%s) "
        "ON CONFLICT (round_code, pane_code) DO UPDATE SET "
        "search_minutes=EXCLUDED.search_minutes, coverage_pct=EXCLUDED.coverage_pct, "
        "incidents=EXCLUDED.incidents "
        "RETURNING *",
        (round_code, pane_code, round_info["building_code"],
         body.search_minutes, body.coverage_pct, body.incidents),
    ).fetchone()
    return {**row, "updated": True}
