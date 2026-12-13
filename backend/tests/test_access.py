"""Access of In-charge users: cameras and resources over REST and WebSocket, and changing them."""

import sqlite3
from datetime import timedelta

import cv2
import jwt
import pytest
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from app.api.ws import manager, may_receive
from app.config import config
from app.core.db import get_connection
from app.core.security import create_access_token, encrypt_url, get_password_hash, signing_key
from app.main import app
from app.models.user import UserOut
from app.services.alerts import AlertService

client = TestClient(app)
API = "/api/v1"
NOW = 1793578670000
CAMERAS = ("cam1", "cam2", "cam3")
USERS = {"owner": [], "admin": [], "incharge_one": ["cam1"], "incharge_two": ["cam1", "cam2"], "incharge_none": []}


@pytest.fixture(autouse=True)
def alerts(isolate_test_db) -> dict[str, str]:
    """One event with alert per camera, a camera alert on cam2 and a disk alert. Returns alert ids by name."""
    conn = get_connection()
    for cam in CAMERAS:
        conn.execute("INSERT INTO cameras (id, name, rtsp_url_enc, enabled, status, created_at) VALUES (?,?,?,1,'x',?)",
                     (cam, cam, encrypt_url("rtsp://127.0.0.1:1/none"), NOW))
        conn.execute("INSERT INTO events (id, camera_id, severity, kind, status, started_at, subject_json) "
                     "VALUES (?, ?, 'medium', 'presence', 'open', ?, '{}')", (f"ev_{cam}", cam, NOW))
    password = get_password_hash("pw")
    for name, cameras in USERS.items():
        conn.execute("INSERT INTO users (id, username, password_hash, role, active, created_at) VALUES (?,?,?,?,1,?)",
                     (name, name, password, name.split("_")[0], NOW))
        conn.executemany("INSERT INTO user_cameras (user_id, camera_id) VALUES (?, ?)", [(name, c) for c in cameras])
    conn.commit()
    service = AlertService()
    made = {cam: service.create_alert(conn, "medium", "rule", f"rule {cam}", "action", f"act_{cam}", f"ev_{cam}", NOW)
            for cam in CAMERAS}
    made["offline_cam2"] = service.raise_camera_offline("cam2", "cam2", NOW, conn)
    made["disk"] = service.raise_disk_low(1.0, NOW, conn)
    return {name: alert["id"] for name, alert in made.items()}


def token(user: str, **kwargs) -> str:
    return create_access_token({"sub": user, "role": user.split("_")[0]}, **kwargs)


def call(user: str, method: str, path: str, **kwargs):
    return client.request(method, API + path, headers={"Authorization": f"Bearer {token(user)}"}, **kwargs)


def grant(user: str, *access: str, cameras: list[str] | None = None):
    response = call("owner", "PATCH", f"/users/{user}/access",
                    json={"cameras": USERS[user] if cameras is None else cameras, "access": list(access)})
    assert response.status_code == 200, response.text
    return response.json()


# --- REST ---

@pytest.mark.parametrize("user, expected", [
    ("owner", {"cam1", "cam2", "cam3", "offline_cam2", "disk"}),
    ("admin", {"cam1", "cam2", "cam3", "offline_cam2", "disk"}),
    ("incharge_one", {"cam1", "disk"}),
    ("incharge_two", {"cam1", "cam2", "offline_cam2", "disk"}),
    ("incharge_none", set()),
])
def test_alerts_and_events_follow_the_cameras(alerts, user, expected):
    seen = {a["id"] for a in call(user, "GET", "/alerts").json()}
    assert seen == {alerts[name] for name in expected}
    events = {e["camera_id"] for e in call(user, "GET", "/events").json()}
    assert events == {name for name in expected if name in CAMERAS}
    for name, alert_id in alerts.items():
        assert call(user, "POST", f"/alerts/{alert_id}/ack").status_code == (200 if name in expected else 403)
    for cam in CAMERAS:
        allowed = cam in expected
        for method, path in [("GET", ""), ("POST", "/ack")]:
            assert call(user, method, f"/events/ev_{cam}{path}").status_code == (200 if allowed else 403)
        for path in ("/clip", "/keyframes/first", "/plate-crop"):  # allowed users get 404: these events have no clip
            assert call(user, "GET", f"/events/ev_{cam}{path}").status_code == (404 if allowed else 403)


def test_camera_filter_cannot_widen_the_alerts(alerts):
    assert call("incharge_one", "GET", "/alerts", params={"camera_id": "cam3"}).json() == []


@pytest.mark.parametrize("user, cameras", [
    ("owner", set(CAMERAS)), ("incharge_two", {"cam1", "cam2"}), ("incharge_none", set()),
])
def test_cameras_and_health_follow_the_cameras(user, cameras):
    assert {c["id"] for c in call(user, "GET", "/cameras").json()} == cameras
    assert {c["id"] for c in call(user, "GET", "/system/health").json()["cameras"]} == cameras
    for cam in CAMERAS:
        for path in ("stream-info", "zones"):
            assert call(user, "GET", f"/cameras/{cam}/{path}").status_code == (200 if cam in cameras else 403)


@pytest.mark.parametrize("resource, paths", [
    ("live", ["/cameras/cam1/stream-info", "/cameras/cam1/zones", "/cameras/cam1/snapshot"]),
    ("events", ["/events", "/events/ev_cam1", "/events/ev_cam1/clip", "/events/ev_cam1/plate-crop"]),
    ("alerts", ["/alerts"]),
    ("system", ["/system/health", "/system/config-summary"]),
    ("audit", ["/audit"]),
])
def test_each_resource_can_be_granted_alone(resource, paths, monkeypatch):
    closed = cv2.VideoCapture()
    monkeypatch.setattr("app.api.cameras.cv2.VideoCapture", lambda *_: closed)  # offline camera, without waiting
    everything = ["live", "events", "alerts", "system", "audit"]
    grant("incharge_one", *[r for r in everything if r != resource])
    for path in paths:
        assert call("incharge_one", "GET", path).status_code == 403, path
        assert call("admin", "GET", path).status_code != 403, path
    grant("incharge_one", resource)
    for path in paths:
        assert call("incharge_one", "GET", path).status_code != 403, path


def test_disk_alert_needs_system_access(alerts):
    grant("incharge_one", "alerts")
    assert {a["id"] for a in call("incharge_one", "GET", "/alerts").json()} == {alerts["cam1"]}


def test_accounts_from_before_keep_their_access_without_the_audit_log():
    me = call("incharge_one", "GET", "/auth/me").json()
    assert (me["cameras"], me["access"]) == (["cam1"], ["live", "events", "alerts", "system"])
    assert call("incharge_one", "GET", "/audit").status_code == 403
    assert call("owner", "GET", "/auth/me").json()["access"] == ["live", "events", "alerts", "system", "audit"]


# --- Creating and changing users ---

def test_owner_creates_an_incharge_with_access():
    body = {"username": "gate", "password": "pw", "role": "incharge", "cameras": ["cam2"], "access": ["events", "audit"]}
    created = call("owner", "POST", "/users", json=body)
    assert created.status_code == 200
    assert (created.json()["cameras"], created.json()["access"]) == (["cam2"], ["audit", "events"])
    listed = {u["username"]: u for u in call("owner", "GET", "/users").json()}
    assert listed["gate"] == created.json()
    audit = call("owner", "GET", "/audit", params={"action": "user_created"}).json()[0]
    assert audit["detail"] == {"role": "incharge", "cameras": ["cam2"], "access": ["audit", "events"]}


def test_new_incharge_without_cameras_sees_nothing():
    created = call("owner", "POST", "/users", json={"username": "new", "password": "pw", "role": "incharge"}).json()
    headers = {"Authorization": f"Bearer {create_access_token({'sub': created['id']})}"}
    for path in ("/cameras", "/events", "/alerts"):
        assert client.get(API + path, headers=headers).json() == []


def test_access_change_applies_at_once_and_is_audited():
    grant("incharge_one", "events", cameras=["cam3"])
    assert [e["camera_id"] for e in call("incharge_one", "GET", "/events").json()] == ["cam3"]
    assert call("incharge_one", "GET", "/alerts").status_code == 403
    audit = call("owner", "GET", "/audit", params={"action": "user_access_changed"}).json()
    assert [(a["target"], a["detail"]) for a in audit] == [
        ("incharge_one", {"cameras": ["cam3"], "access": ["events"]})]


@pytest.mark.parametrize("target, body, status", [
    ("incharge_one", {"cameras": ["nope"], "access": []}, 422),
    ("incharge_one", {"cameras": [], "access": ["everything"]}, 422),
    ("incharge_one", {"cameras": []}, 422),
    ("admin", {"cameras": [], "access": []}, 422),
    ("missing", {"cameras": [], "access": []}, 404),
])
def test_invalid_changes_are_refused_and_change_nothing(target, body, status):
    assert call("owner", "PATCH", f"/users/{target}/access", json=body).status_code == status
    assert call("incharge_one", "GET", "/auth/me").json()["cameras"] == ["cam1"]


def test_unknown_camera_creates_no_user():
    body = {"username": "bad", "password": "pw", "role": "incharge", "cameras": ["nope"]}
    assert call("owner", "POST", "/users", json=body).status_code == 422
    assert "bad" not in {u["username"] for u in call("owner", "GET", "/users").json()}


@pytest.mark.parametrize("user", ["admin", "incharge_two"])
def test_only_the_owner_changes_access(user):
    body = {"cameras": list(CAMERAS), "access": ["audit"]}
    assert call(user, "PATCH", "/users/incharge_two/access", json=body).status_code == 403


def test_database_refuses_broken_access():
    with pytest.raises(sqlite3.IntegrityError):
        get_connection().execute("UPDATE users SET access_json = 'x' WHERE id = 'incharge_one'")


# --- Signing key ---

def test_token_signed_with_the_public_key_is_refused():
    forged = jwt.encode({"sub": "owner", "exp": 4102444800}, config.auth["secret_key"], algorithm="HS256")
    assert client.get(API + "/auth/me", headers={"Authorization": f"Bearer {forged}"}).status_code == 401
    with pytest.raises(WebSocketDisconnect), client.websocket_connect(f"/ws?token={forged}"):
        pass


def test_signing_key_refuses_weak_and_public_values():
    good = "p" * 32
    assert signing_key(good, "x" * 40) == good
    for private, public in [(None, None), ("", None), ("short", None), (good, good)]:
        key = signing_key(private, public)
        assert key != private and len(key) >= 32
        assert key != signing_key(private, public)


# --- WebSocket ---

@pytest.mark.parametrize("query", ["", "?token=", "?token=bad", "?token=EXPIRED", "?token=DISABLED", "?token=UNKNOWN"])
@pytest.mark.parametrize("path", ["/ws", "/ws/tracks/cam1"])
def test_websocket_needs_a_valid_login(path, query):
    conn = get_connection()
    conn.execute("UPDATE users SET active = 0 WHERE id = 'incharge_two'")
    conn.commit()
    query = (query.replace("EXPIRED", token("owner", expires_delta=timedelta(seconds=-1)))
             .replace("DISABLED", token("incharge_two")).replace("UNKNOWN", token("nobody")))
    with pytest.raises(WebSocketDisconnect), client.websocket_connect(path + query):
        pass
    assert not manager.clients


def test_track_feed_checks_the_camera():
    with client.websocket_connect(f"/ws/tracks/cam1?token={token('incharge_one')}"):
        pass
    for user, cam in [("incharge_one", "cam2"), ("incharge_none", "cam1")]:
        with pytest.raises(WebSocketDisconnect), client.websocket_connect(f"/ws/tracks/{cam}?token={token(user)}"):
            pass


def messages(cam: str | None) -> list[dict]:
    return [
        {"type": "event.created", "data": {"camera_id": cam, "subject": {"plate": "KA05AB1234"}}},
        {"type": "alert.created", "data": {"camera_id": cam, "kind": "rule", "event_id": "e", "message": "KA05AB1234"}},
        {"type": "tracks", "camera_id": cam},
        {"type": "camera.status", "camera_id": cam},
    ]


@pytest.mark.parametrize("user, cameras", [
    ("owner", {"cam1", "cam2", "cam3", None}), ("admin", {"cam1", "cam2", "cam3", None}),
    ("incharge_one", {"cam1"}), ("incharge_two", {"cam1", "cam2"}), ("incharge_none", set()),
])
def test_websocket_messages_follow_the_cameras(user, cameras):
    """Sends every message to a real connection, then a marker, and checks what arrived before the marker."""
    with client.websocket_connect(f"/ws?token={token(user)}") as ws:
        sent = [m for cam in (*CAMERAS, None) for m in messages(cam)]
        for message in sent:
            ws.portal.call(manager.broadcast, message)
        ws.send_text('{"type": "ping"}')
        received = []
        while (message := ws.receive_json()) != {"type": "pong"}:
            received.append(message)
    assert received == [m for cam in (*CAMERAS, None) if cam in cameras for m in messages(cam)]


def test_websocket_messages_follow_the_resources():
    def user(*access: str) -> UserOut:
        return UserOut(id="u", username="u", role="incharge", active=True, created_at=0, cameras=["cam1"], access=access)

    event, alert, tracks, status = messages("cam1")
    disk = {"type": "alert.created", "data": {"kind": "disk_low", "event_id": None}}
    assert [may_receive(user(), m) for m in (event, alert, tracks, status)] == [False, False, False, True]
    assert may_receive(user("events"), event) and not may_receive(user("events"), alert)
    assert may_receive(user("alerts"), alert) and not may_receive(user("alerts"), disk)
    assert may_receive(user("alerts", "system"), disk)
    assert may_receive(user("live"), tracks)
    assert not may_receive(user("live", "events", "alerts", "system", "audit"), {"type": "something.new"})


def test_open_connection_gets_new_access_at_once(monkeypatch):
    with client.websocket_connect(f"/ws?token={token('incharge_one')}") as ws:
        monkeypatch.setattr(manager, "loop", ws.portal.call(__import__("asyncio").get_running_loop))
        grant("incharge_one", "events", cameras=["cam3"])
        assert ws.receive_json() == {"type": "access.changed"}
        for cam in ("cam1", "cam3"):
            ws.portal.call(manager.broadcast, messages(cam)[0])
        assert ws.receive_json()["data"]["camera_id"] == "cam3"


def test_open_connection_ends_with_the_login():
    with client.websocket_connect(f"/ws?token={token('owner')}") as ws:
        next(iter(manager.clients.values())).expires_at = 0
        ws.portal.call(manager.broadcast, messages("cam1")[0])
        with pytest.raises(WebSocketDisconnect):
            ws.receive_json()
    assert not manager.clients
