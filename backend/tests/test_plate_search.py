"""Step 14: plate search on GET /events, its camera scoping, the plate image and log redaction."""

import json
import logging

import pytest
from fastapi.testclient import TestClient

from app.core.access_log import RedactQuery, install
from app.core.db import get_connection
from app.core.security import create_access_token, get_password_hash
from app.main import app
from app.plates.normalise import search_key

client = TestClient(app)
NOW = 1793578670000
EVENTS = [  # id, camera, severity, started_at, plate
    ("ev1", "cam1", "critical", NOW, "KA05AB1234"),
    ("ev2", "cam2", "medium", NOW + 1000, "KA05AB9999"),
    ("ev3", "cam3", "medium", NOW + 2000, "MH12XY0534"),
    ("ev4", "cam1", "medium", NOW + 3000, None),
]
USERS = {"owner": [], "admin": [], "incharge_two": ["cam1", "cam2"], "incharge_one": ["cam3"], "incharge_none": []}


@pytest.fixture(autouse=True)
def data() -> None:
    conn = get_connection()
    for cam in ("cam1", "cam2", "cam3"):
        conn.execute(
            "INSERT INTO cameras (id, name, rtsp_url_enc, enabled, features_json, status, created_at) "
            "VALUES (?, ?, '', 1, '{}', 'offline', ?)", (cam, cam, NOW))
    password = get_password_hash("pw")
    for name, cameras in USERS.items():
        conn.execute("INSERT INTO users (id, username, password_hash, role, active, created_at) VALUES (?,?,?,?,1,?)",
                     (name, name, password, name.split("_")[0], NOW))
        conn.executemany("INSERT INTO user_cameras (user_id, camera_id) VALUES (?, ?)", [(name, c) for c in cameras])
    for event_id, cam, severity, ts, plate in EVENTS:
        conn.execute(
            "INSERT INTO events (id, camera_id, severity, kind, status, started_at, subject_json, plate_key) "
            "VALUES (?, ?, ?, 'line_crossing', 'open', ?, ?, ?)",
            (event_id, cam, severity, ts, json.dumps({"cls": "car", "plate": plate}), plate))
    conn.commit()


def auth(user: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {create_access_token(data={'sub': user, 'role': user.split('_')[0]})}"}


def found(user: str = "owner", **params: object) -> list[str]:
    response = client.get("/api/v1/events", headers=auth(user), params=params)
    assert response.status_code == 200
    return sorted(e["id"] for e in response.json())


def test_search_finds_part_of_a_plate():
    assert found(plate="05AB") == ["ev1", "ev2"]
    assert found(plate="05AB1") == ["ev1"]
    assert found(plate="KA05AB1234") == ["ev1"]
    assert found(plate="1234") == ["ev1"]


@pytest.mark.parametrize("query", ["ka05ab1234", " KA 05 AB 1234 ", "ka-05-ab-1234", "05 ab-12"])
def test_search_ignores_case_spaces_and_hyphens(query: str):
    assert found(plate=query) == ["ev1"]


def test_search_with_fewer_than_three_characters():
    """The trigram index cannot answer these, so they take another path."""
    assert found(plate="05") == ["ev1", "ev2", "ev3"]
    assert found(plate="x") == ["ev3"]


def test_search_without_match_returns_an_empty_list():
    assert found(plate="ZZ99") == []
    assert found(plate="4321") == []


def test_blank_search_is_no_filter_but_symbols_match_nothing():
    assert found(plate="  ") == ["ev1", "ev2", "ev3", "ev4"]
    assert found(plate="--") == []


@pytest.mark.parametrize("query", ['"', "%", "_", '05AB" OR "MH12', "05AB*", "KA OR MH", "'; DROP TABLE events; --"])
def test_search_syntax_has_no_effect(query: str):
    expected = {"05AB*": ["ev1", "ev2"]}
    assert found(plate=query) == expected.get(query, [])
    assert len(found()) == len(EVENTS)


def test_search_text_that_is_too_long_is_refused():
    assert client.get("/api/v1/events", headers=auth("owner"), params={"plate": "A" * 33}).status_code == 422


def test_search_combines_with_camera_severity_and_dates():
    assert found(plate="05AB", camera_id="cam2") == ["ev2"]
    assert found(plate="05AB", severity="critical") == ["ev1"]
    assert found(plate="05AB", from_ts=NOW + 500) == ["ev2"]
    assert found(plate="05AB", to_ts=NOW + 500) == ["ev1"]
    assert found(plate="05AB", camera_id="cam2", severity="critical") == []


def test_search_sees_a_plate_that_was_bound_later():
    conn = get_connection()
    conn.execute("UPDATE events SET plate_key = 'TN09ZZ0001' WHERE id = 'ev4'")
    conn.commit()
    assert found(plate="09zz") == ["ev4"]


@pytest.mark.parametrize("user, expected", [
    ("owner", ["ev1", "ev2", "ev3"]),
    ("admin", ["ev1", "ev2", "ev3"]),
    ("incharge_two", ["ev1", "ev2"]),
    ("incharge_one", ["ev3"]),
    ("incharge_none", []),
])
def test_permission_matrix_for_plate_search(user: str, expected: list[str]):
    assert found(user, plate="05") == expected


def test_incharge_scope_also_holds_without_search_and_with_a_camera_filter():
    assert found("incharge_two") == ["ev1", "ev2", "ev4"]
    assert found("incharge_two", camera_id="cam3", plate="MH12") == []
    assert found("incharge_two", camera_id="cam2", plate="05AB") == ["ev2"]


def test_search_needs_a_login():
    assert client.get("/api/v1/events", params={"plate": "05AB"}).status_code == 401
    assert client.get("/api/v1/events/ev1/plate-crop").status_code == 401


def test_plate_image_is_served_to_allowed_users_only(tmp_path):
    (tmp_path / "clips").mkdir()
    (tmp_path / "clips" / "c1_plate.jpg").write_bytes(b"jpeg")
    (tmp_path / "secret.jpg").write_bytes(b"secret")
    conn = get_connection()
    columns = {r["name"]: r for r in conn.execute("PRAGMA table_info(clips)")}
    values = {"id": "c1", "camera_id": "cam3", "path": str(tmp_path / "clips" / "c1.mp4")}
    for name, c in columns.items():
        if c["notnull"] and c["dflt_value"] is None and name not in values:
            values[name] = 0 if c["type"] == "INTEGER" else "event" if name == "kind" else "x"
    conn.execute(f"INSERT INTO clips ({','.join(values)}) VALUES ({','.join('?' * len(values))})", list(values.values()))

    def set_crop(name: str) -> None:
        conn.execute("UPDATE events SET clip_id = 'c1', subject_json = ? WHERE id = 'ev3'",
                     (json.dumps({"plate": "MH12XY0534", "plate_crop": name}),))
        conn.commit()

    set_crop("c1_plate.jpg")
    response = client.get("/api/v1/events/ev3/plate-crop", headers=auth("incharge_one"))
    assert (response.status_code, response.content) == (200, b"jpeg")
    assert client.get("/api/v1/events/ev3/plate-crop", headers=auth("incharge_two")).status_code == 403
    assert client.get("/api/v1/events/ev1/plate-crop", headers=auth("owner")).status_code == 404  # no clip
    set_crop("../secret.jpg")
    assert client.get("/api/v1/events/ev3/plate-crop", headers=auth("owner")).status_code == 404


def test_plates_and_tokens_are_kept_out_of_the_web_server_log():
    install()
    install()
    access = logging.getLogger("uvicorn.access")
    assert sum(isinstance(f, RedactQuery) for f in access.filters) == 1
    record = logging.LogRecord("uvicorn.access", logging.INFO, "", 0, '%s - "%s %s HTTP/%s" %d',
                               ("127.0.0.1:1", "GET", "/api/v1/events?plate=KA05AB1234&limit=5&token=abc.def", "1.1", 200),
                               None)
    assert access.filter(record)
    assert record.getMessage() == '127.0.0.1:1 - "GET /api/v1/events?plate=***&limit=5&token=*** HTTP/1.1" 200'


def test_search_key():
    assert search_key(" ka-05 ab 1234 ") == "KA05AB1234"
    assert search_key("--") == ""
