"""Permission matrix of docs/08 s1: every endpoint x every role, and the source checks of docs/09 s2.

The first test fails when an endpoint is added without a line in MATRIX, so nobody can forget to decide who may use it.
In-charge rights per resource and per camera are tested in test_access.py.
"""

import json
import re
import sqlite3
from pathlib import Path

import pytest
from fastapi.routing import APIRoute
from fastapi.testclient import TestClient

import app.main as main_module
from app.core.db import get_connection
from app.core.security import create_access_token
from app.models.user import ALL_RESOURCES

app = main_module.app
client = TestClient(app)
ROLES = ("owner", "admin", "incharge")
PUBLIC, ANY, ADMIN, OWNER = "public", {"owner", "admin", "incharge"}, {"owner", "admin"}, {"owner"}
V1 = "/api/v1"

MATRIX = {
    ("GET", "/health"): PUBLIC, ("GET", "/system/health"): PUBLIC,  # only say that the program answers
    ("POST", f"{V1}/auth/login"): PUBLIC,
    ("POST", f"{V1}/auth/logout"): ANY, ("GET", f"{V1}/auth/me"): ANY,
    ("GET", f"{V1}/users"): OWNER, ("POST", f"{V1}/users"): OWNER, ("PATCH", f"{V1}/users/{{user_id}}/access"): OWNER,
    # An In-charge sees the cameras, live pictures and zones of their own cameras
    ("GET", f"{V1}/cameras"): ANY, ("GET", f"{V1}/cameras/{{cam_id}}"): ANY,
    ("GET", f"{V1}/cameras/{{cam_id}}/stream-info"): ANY, ("GET", f"{V1}/cameras/{{cam_id}}/snapshot"): ANY,
    ("GET", f"{V1}/cameras/{{camera_id}}/zones"): ANY,
    ("POST", f"{V1}/cameras"): ADMIN, ("PATCH", f"{V1}/cameras/{{cam_id}}"): ADMIN,
    ("DELETE", f"{V1}/cameras/{{cam_id}}"): ADMIN, ("POST", f"{V1}/cameras/{{cam_id}}/test"): ADMIN,
    ("POST", f"{V1}/cameras/{{camera_id}}/zones"): ADMIN, ("GET", f"{V1}/zones/{{zone_id}}"): ADMIN,
    ("PATCH", f"{V1}/zones/{{zone_id}}"): ADMIN, ("DELETE", f"{V1}/zones/{{zone_id}}"): ADMIN,
    ("GET", f"{V1}/zones/{{zone_id}}/actions"): ADMIN, ("POST", f"{V1}/zones/{{zone_id}}/actions"): ADMIN,
    ("GET", f"{V1}/actions/sample-clips"): ADMIN, ("POST", f"{V1}/actions/dry-run-draft"): ADMIN,
    ("GET", f"{V1}/actions/{{action_id}}"): ADMIN, ("PATCH", f"{V1}/actions/{{action_id}}"): ADMIN,
    ("DELETE", f"{V1}/actions/{{action_id}}"): ADMIN, ("POST", f"{V1}/actions/{{action_id}}/dry-run"): ADMIN,
    ("GET", f"{V1}/rule-templates"): ADMIN,
    ("GET", f"{V1}/calendar"): ADMIN, ("POST", f"{V1}/calendar"): ADMIN,
    ("DELETE", f"{V1}/calendar/{{exemption_id}}"): ADMIN,
    ("GET", f"{V1}/events"): ANY, ("GET", f"{V1}/events/{{event_id}}"): ANY,
    ("POST", f"{V1}/events/{{event_id}}/ack"): ANY, ("GET", f"{V1}/events/{{event_id}}/clip"): ANY,
    ("GET", f"{V1}/events/{{event_id}}/keyframes/{{label}}"): ANY, ("GET", f"{V1}/events/{{event_id}}/plate-crop"): ANY,
    ("POST", f"{V1}/events/{{event_id}}/false-alarm"): ADMIN, ("POST", f"{V1}/events/{{event_id}}/pin"): ADMIN,
    ("GET", f"{V1}/alerts"): ANY, ("POST", f"{V1}/alerts/{{alert_id}}/ack"): ANY,
    ("POST", f"{V1}/alerts/{{alert_id}}/dismiss"): ADMIN,
    ("GET", f"{V1}/system/health"): ANY, ("GET", f"{V1}/system/config-summary"): ANY,
    # Beyond docs/08: the owner can grant the audit log to an In-charge (asked for by the human, 2026-12-13)
    ("GET", f"{V1}/audit"): ANY,
}
PROTECTED = sorted(key for key, allowed in MATRIX.items() if allowed != PUBLIC)
IDS = [f"{method} {path.removeprefix(V1)}" for method, path in PROTECTED]


def url(path: str) -> str:
    """The path with ids that do not exist, so that no call changes anything."""
    return re.sub(r"{\w+}", "nothing-here", path)


@pytest.fixture
def users(isolate_test_db) -> None:
    """One user per role plus an In-charge without any grant."""
    conn: sqlite3.Connection = get_connection()
    for name, role, access in [*((r, r, ALL_RESOURCES) for r in ROLES), ("nobody", "incharge", [])]:
        conn.execute("INSERT INTO users (id, username, password_hash, role, active, created_at, access_json) "
                     "VALUES (?, ?, 'x', ?, 1, 0, ?)", (name, name, role, json.dumps(list(access))))
    conn.commit()


def status_for(user: str, method: str, path: str) -> int:
    headers = {"Authorization": f"Bearer {create_access_token({'sub': user})}"}
    return client.request(method, url(path), headers=headers).status_code


def declared_endpoints() -> set[tuple[str, str]]:
    """Every REST endpoint of the application, read from its API description."""
    return {(method.upper(), path) for path, item in app.openapi()["paths"].items() for method in item}


def test_matrix_covers_every_endpoint():
    assert declared_endpoints() == set(MATRIX)
    hidden = [r.path for r in app.routes if isinstance(r, APIRoute) and not r.include_in_schema]
    assert hidden == [], "endpoints hidden from the API description would escape this test"


@pytest.mark.parametrize(("method", "path"), PROTECTED, ids=IDS)
def test_each_role_gets_what_the_matrix_says(users, method, path):
    allowed = MATRIX[(method, path)]
    assert client.request(method, url(path)).status_code == 401, "without a login"
    for role in ROLES:
        got = status_for(role, method, path)
        if role in allowed:
            # 404 and 422 mean: let through, but there is no such item
            not_their_camera = role == "incharge" and "{" in path and got == 403
            assert got in (200, 404, 422) or not_their_camera, (role, got)
        else:
            assert got == 403, (role, got)


def test_incharge_without_grants_sees_only_their_own_login(users):
    for method, path in PROTECTED:
        if path in (f"{V1}/auth/me", f"{V1}/auth/logout"):
            assert status_for("nobody", method, path) == 200
        elif (method, path) == ("GET", f"{V1}/cameras"):
            headers = {"Authorization": f"Bearer {create_access_token({'sub': 'nobody'})}"}
            assert client.get(path, headers=headers).json() == []
        else:
            assert status_for("nobody", method, path) in (403, 404), (method, path)


def test_public_health_says_nothing_about_cameras():
    for path in ("/health", "/system/health"):
        assert client.get(path).status_code == 200
        assert "camera" not in client.get(path).text.lower()


# --- Source checks (docs/09 s2) ---

APP_DIR = Path(main_module.__file__).resolve().parent


def test_no_time_time_in_pure_packages():
    """Voting and normalising must give the same answer for the same reads, whenever they run."""
    clock = re.compile(r"\b(time\.time|datetime\.now|datetime\.utcnow)\b")
    files = [*(APP_DIR / "rules").rglob("*.py"), *(APP_DIR / "attributes").rglob("*.py"),
             APP_DIR / "plates/voting.py", APP_DIR / "plates/normalise.py", APP_DIR / "recorder/policy.py"]
    assert len(files) > 5
    assert [str(f) for f in files if clock.search(f.read_text(encoding="utf-8"))] == []


def test_no_print_in_application_code():
    """Only the command-line tools print; everything else writes to the log."""
    tools = {APP_DIR / "tools", APP_DIR / "plates/awiros_worker.py"}
    found = [f"{f.relative_to(APP_DIR)}:{n}" for f in APP_DIR.rglob("*.py") if not tools & {f, *f.parents}
             for n, line in enumerate(f.read_text(encoding="utf-8").splitlines(), 1) if re.match(r"\s*print\(", line)]
    assert found == []
