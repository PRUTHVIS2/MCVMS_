"""Fill an EMPTY data folder with SYNTHETIC demo events, so every page can be shown without any real footage.

WHY: a demo must not depend on a camera, a network or recordings of real people. The videos are drawn boxes with
"SYNTHETIC DEMO" written in the picture, and the plates start with XX, which no Indian state uses. Events, alerts,
clips and plates go through the same services as live ones. The demo gets its own folder, so it never mixes with real
data: the tool refuses a database that already has cameras.

  cd backend
  .venv\\Scripts\\python -m app.tools.seed_demo                 (creates data/demo, asks nothing)
  cd ..\\data\\demo                                             (start the backend from there to see it)
  ..\\..\\backend\\.venv\\Scripts\\python -m uvicorn --app-dir ..\\..\\backend app.main:app --port 8000

To start again, delete the folder data/demo.
"""

import argparse
import json
import os
import sys
from pathlib import Path
from typing import Any

import cv2
import numpy as np

from app.core.clock import Clock
from app.core.db import get_connection, set_db_path
from app.core.security import encrypt_url
from app.plates.voting import PlateVerdict
from app.plates.worker import PlateResult
from app.recorder.clipper import Clipper, ClipRequest, ClipResult
from app.rules.engine import Decision
from app.rules.models import RegisteredActionSpec
from app.services.alerts import AlertService
from app.services.events import EventService
from app.tools.migrate import migrate

ROOT = Path(__file__).resolve().parents[3]
W, H, FPS, SECONDS = 1280, 720, 25, 12
COLOURS = {"truck": (60, 60, 220), "car": (210, 130, 50), "person": (80, 190, 90)}
MINUTE = 60_000
# When the drawn box reaches the zone, in seconds of the video: the line is in the middle, the polygon starts earlier.
REACHES_ZONE_S = {"line_crossing": 6, "presence": 4}
EVENT_MS = 3000

CAMERAS = {"demo-gate": "DEMO Gate (synthetic)", "demo-yard": "DEMO Yard (synthetic)"}
ZONES = {
    "demo-z1": ("demo-gate", "Entry line", "line", [[0.5, 0.1], [0.5, 0.95]], "both"),
    "demo-z2": ("demo-yard", "No trucks here", "polygon", [[0.25, 0.3], [0.8, 0.3], [0.8, 0.95], [0.25, 0.95]], None),
}
RULES = {
    "demo-r1": ("demo-z1", "Vehicle crosses the gate", "vehicle", [], "line_crossing", "low"),
    "demo-r2": ("demo-z2", "Heavy vehicle in the yard", "vehicle", [{"attr": "heavy", "op": "eq", "value": True}],
                "presence", "critical"),
    "demo-r3": ("demo-z2", "Person in the yard", "person", [], "presence", "medium"),
}
# rule, seen as, plate, plate status, minutes ago
EVENTS = [
    ("demo-r1", "car", "XX01DM1001", "ok", 1400), ("demo-r3", "person", None, None, 1250),
    ("demo-r1", "truck", "XX02DM2002", "ok", 900), ("demo-r2", "truck", "XX02DM2002", "ok", 895),
    ("demo-r1", "car", "XX03DM30", "flagged", 600), ("demo-r1", "car", None, "unreadable", 420),
    ("demo-r3", "person", None, None, 300), ("demo-r1", "car", "XX01DM1001", "ok", 120),
    ("demo-r2", "truck", "XX04DM4004", "ok", 30), ("demo-r1", "car", "XX05DM5005", "ok", 12),
]


def draw_video(path: Path, kind: str) -> None:
    """A labelled box crosses the picture."""
    out = cv2.VideoWriter(str(path), cv2.VideoWriter_fourcc(*"mp4v"), FPS, (W, H))
    bw, bh = {"truck": (300, 220), "car": (200, 120), "person": (60, 160)}[kind]
    for i in range(FPS * SECONDS):
        frame = np.full((H, W, 3), 55, dtype=np.uint8)
        cv2.rectangle(frame, (0, H // 2 + 120), (W, H), (75, 75, 75), -1)
        x = int(-bw + (W + bw) * i / (FPS * SECONDS))
        y = H // 2 + 160 - bh
        cv2.rectangle(frame, (x, y), (x + bw, y + bh), COLOURS[kind], -1)
        cv2.putText(frame, kind, (x + 8, y + 30), cv2.FONT_HERSHEY_SIMPLEX, 0.8, (255, 255, 255), 2)
        cv2.putText(frame, "SYNTHETIC DEMO - no real camera", (30, 60), cv2.FONT_HERSHEY_SIMPLEX, 1.2, (0, 200, 255), 3)
        out.write(frame)
    out.release()


def plate_image(text: str) -> np.ndarray:
    """A drawn number plate."""
    image = np.full((60, 260, 3), 245, dtype=np.uint8)
    cv2.putText(image, text, (10, 42), cv2.FONT_HERSHEY_SIMPLEX, 1.1, (20, 20, 20), 3)
    return image


def seed(folder: Path) -> int:
    """Create the demo in `folder`/data and return the number of events."""
    data = folder / "data"
    data.mkdir(parents=True, exist_ok=True)
    set_db_path(data / "mcvms.db")
    clock = Clock()
    migrate(clock)
    conn = get_connection()
    if conn.execute("SELECT COUNT(*) FROM cameras").fetchone()[0]:
        raise SystemExit(f"{data / 'mcvms.db'} already has cameras. The demo needs an empty folder; nothing was changed.")

    now = clock.now_ms()
    for cam, name in CAMERAS.items():
        # Disabled: there is no stream behind it, and an offline alert would only confuse.
        conn.execute("INSERT INTO cameras (id,name,rtsp_url_enc,enabled,width,height,fps,status,created_at) "
                     "VALUES (?,?,?,0,?,?,?,'offline',?)",
                     (cam, name, encrypt_url(f"rtsp://localhost:8554/{cam}"), W, H, FPS, now))
    for zone, (cam, name, shape, points, direction) in ZONES.items():
        conn.execute("INSERT INTO zones (id,camera_id,name,kind,shape,points_json,direction,created_at,updated_at) "
                     "VALUES (?,?,?,'special',?,?,?,?,?)", (zone, cam, name, shape, json.dumps(points), direction, now, now))
    specs = {}
    for rule, (zone, name, kind, where, template, severity) in RULES.items():
        spec = RegisteredActionSpec.model_validate({
            "name": name, "subject": {"kind": kind, "where": where}, "trigger": {"template": template},
            "response": {"severity": severity, "pre_roll_s": 2, "hold_s": 2},
        })
        specs[rule] = spec
        conn.execute("INSERT INTO registered_actions (id,zone_id,name,spec_json,severity,created_at,updated_at) "
                     "VALUES (?,?,?,?,?,?,?)", (rule, zone, name, spec.model_dump_json(), severity, now, now))

    videos = {}
    for kind in COLOURS:
        videos[kind] = data / f"demo_{kind}.mp4"
        draw_video(videos[kind], kind)

    # The paths in the database are relative, as in normal use, because the backend is started from `folder`.
    before = Path.cwd()
    os.chdir(folder)
    try:
        for track, (rule, seen_as, plate, status, minutes) in enumerate(EVENTS, 1):
            start = now - minutes * MINUTE
            zone = RULES[rule][0]
            cam, zone_name = ZONES[zone][:2]
            attributes = {} if seen_as == "person" else {
                "category": {"value": seen_as, "conf": 1.0, "state": "known"},
                "heavy": {"value": seen_as == "truck", "conf": 1.0, "state": "known"},
            }
            # The alert time is the event time, so the list looks like a normal day.
            service = EventService(AlertService(), _DemoClipper(REACHES_ZONE_S[RULES[rule][4]]), _At(start), plates_available=lambda: True)
            common = {"camera_id": cam, "db_conn": conn, "camera_name": CAMERAS[cam], "rule_spec": specs[rule],
                      "source_file": videos[seen_as].resolve()}
            subject = {"cls": seen_as, "track_id": track, "attributes": attributes, "synthetic": True}
            evidence = {"rule_name": RULES[rule][1], "zone_id": zone, "zone_name": zone_name,
                        "template": RULES[rule][4], "severity": RULES[rule][5], "synthetic": True}
            service.handle_decision(Decision("start", rule, track, start, subject, 0.9, evidence), **common)
            service.handle_decision(Decision("end", rule, track, start + EVENT_MS, subject, 0.9, evidence), **common)
            if status:
                verdict = PlateVerdict(status, plate, 0.95 if status == "ok" else 0.5 if plate else 0.0)
                crop = plate_image(plate) if plate else None
                service.bind_plate(cam, track, PlateResult(verdict, crop), True, conn)
    finally:
        os.chdir(before)
        for video in videos.values():
            video.unlink()
        set_db_path(None)
    return len(EVENTS)


class _DemoClipper(Clipper):
    """Cuts from a drawn video in which the event happens some seconds after the start, so there is a pre-roll."""

    def __init__(self, event_at_s: int) -> None:
        super().__init__()
        self._event_at_ms = event_at_s * 1000

    def process_clip_request(self, req: ClipRequest, **options: Any) -> ClipResult:
        return super().process_clip_request(req, **options, source_start_ms=req.start_ts_ms - self._event_at_ms)


class _At(Clock):
    """A clock that stands at one moment."""

    def __init__(self, ms: int) -> None:
        self._ms = ms

    def now_ms(self) -> int:
        return self._ms


def main(argv: list[str] | None = None) -> int:
    """Command-line entry point."""
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--folder", type=Path, default=ROOT / "data/demo")
    args = parser.parse_args(argv)
    count = seed(args.folder.resolve())
    print(f"{count} SYNTHETIC demo events written to {args.folder / 'data'}.")
    print("Start the backend from that folder to see them (README, 'Demo without cameras').")
    return 0


if __name__ == "__main__":
    sys.exit(main())
