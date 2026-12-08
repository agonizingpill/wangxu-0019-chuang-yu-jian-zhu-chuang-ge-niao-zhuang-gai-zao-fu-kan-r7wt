"""End-to-end tests for the measure comparison and signed-report safeguards.

Uses a throwaway PostgreSQL database (default 127.0.0.1:17939/wangxu_test) and
serves the real FastAPI app over uvicorn in a background thread, driving the
HTTP API with the standard library only.
"""
import json
import os
import threading
import time
import urllib.error
import urllib.request
from urllib.parse import urlsplit, urlunsplit

# Environment must be set before core.config is imported anywhere.
def _test_database_url():
    explicit = os.environ.get("TEST_DATABASE_URL")
    if explicit:
        return explicit
    base = os.environ.get(
        "DATABASE_URL", "postgresql://wangxu@127.0.0.1:17939/wangxu"
    )
    parts = urlsplit(base)
    # Same server/credentials as the configured database, isolated test database.
    return urlunsplit((parts.scheme, parts.netloc, "/wangxu_test", parts.query, parts.fragment))


TEST_DB_URL = _test_database_url()
# Point the application under test at the throwaway test database.
os.environ["DATABASE_URL"] = TEST_DB_URL
os.environ.setdefault("REDIS_URL", "redis://127.0.0.1:6399/0")
os.environ.setdefault("JWT_SECRET", "test-secret-key-0123456789abcdefghijklmnopqrstuvwxyz")
os.environ.setdefault("PROJECT_ID", "wangxu-0019")
os.environ.setdefault("SEED_DEMO", "false")

import psycopg  # noqa: E402
import pytest  # noqa: E402
import uvicorn  # noqa: E402

from core.bootstrap import migrate  # noqa: E402
from core.db import transaction  # noqa: E402
from core.passwords import encode_password  # noqa: E402
from domain.seed import seed as seed_catalog  # noqa: E402
from scripts.seed_measure_compare import build_west_scenario  # noqa: E402

BASE_URL = "http://127.0.0.1:19443"
PASSWORDS = {
    "admin": "admin-wangxu-demo",
    "operator": "operator-wangxu-demo",
    "viewer": "viewer-wangxu-demo",
}


def _ensure_test_database():
    maintenance_url = TEST_DB_URL.rsplit("/", 1)[0] + "/postgres"
    with psycopg.connect(maintenance_url, autocommit=True) as conn:
        # The test database is throwaway: recreate it for every session so the
        # fixed scenario codes stay unique and assertions stay deterministic.
        conn.execute("DROP DATABASE IF EXISTS wangxu_test WITH (FORCE)")
        conn.execute("CREATE DATABASE wangxu_test")


_ensure_test_database()


class Api:
    def __init__(self, base_url):
        self.base_url = base_url
        self.tokens = {}

    def call(self, method, path, *, token=None, body=None):
        data = json.dumps(body).encode("utf-8") if body is not None else None
        request = urllib.request.Request(self.base_url + path, data=data, method=method)
        request.add_header("Content-Type", "application/json")
        if token:
            request.add_header("Authorization", f"Bearer {token}")
        try:
            with urllib.request.urlopen(request, timeout=20) as response:
                raw = response.read().decode("utf-8")
                return response.status, (json.loads(raw) if raw else None)
        except urllib.error.HTTPError as exc:
            raw = exc.read().decode("utf-8")
            try:
                payload = json.loads(raw)
            except json.JSONDecodeError:
                payload = raw
            return exc.code, payload

    def login(self, role):
        status, body = self.call(
            "POST", "/auth/login", body={"username": role, "password": PASSWORDS[role]}
        )
        assert status == 200, (status, body)
        self.tokens[role] = body["access_token"]
        return self.tokens[role]

    def token(self, role):
        return self.tokens.get(role) or self.login(role)


@pytest.fixture(scope="session")
def api():
    migrate()
    with transaction() as conn:
        for role, password in PASSWORDS.items():
            conn.execute(
                "INSERT INTO users (username,password,role) VALUES (%s,%s,%s) "
                "ON CONFLICT (username) DO NOTHING",
                (role, encode_password(password), role),
            )
        seed_catalog(conn)
        built = build_west_scenario(conn)
        assert built["already_present"] is False

    import main  # imported after env configuration

    config = uvicorn.Config(main.app, host="127.0.0.1", port=19443, log_level="error")
    server = uvicorn.Server(config)
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    deadline = time.time() + 40
    while not server.started and time.time() < deadline:
        time.sleep(0.05)
    assert server.started, "uvicorn test server did not start"
    try:
        yield Api(BASE_URL)
    finally:
        server.should_exit = True
        thread.join(timeout=15)


@pytest.fixture()
def tokens(api):
    return {role: api.login(role) for role in PASSWORDS}


def make_pane(code, facade="south", glazing="mirror", area=3.0, reflectance=0.5):
    from domain.catalog import PaneInput, register_pane

    with transaction() as conn:
        register_pane(conn, PaneInput(
            code=code, building_code="LAN-EAST", facade=facade, glazing=glazing,
            area_m2=area, reflectance=reflectance, greenery_distance_m=8,
        ))
