import asyncio
import logging
import os
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

import ulid
from dotenv import load_dotenv
from fastapi import FastAPI

from app.api import (
    actions,
    alerts,
    auth,
    calendar,
    cameras,
    events,
    system,
    templates,
    users,
    ws,
    zones,
)
from app.config import config
from app.core.access_log import install as install_log_redaction
from app.core.background import PeriodicThread
from app.core.clock import Clock
from app.core.db import get_connection
from app.core.health import get_health_status, register_component
from app.core.security import decrypt_url, get_password_hash
from app.core.startup import check_database, check_folder, check_gpu, check_program, run_checks
from app.pipeline.analyzer import Analyzer
from app.pipeline.camera_runtime import (
    CameraRuntime,
    load_rules_for_camera,
    register_runtime,
    unregister_runtime,
)
from app.plates.settings import load_plate_settings
from app.plates.worker import PlateWorker
from app.recorder.clipper import Clipper
from app.recorder.ffmpeg_recorder import FFmpegRecorder
from app.recorder.policy import load_storage_settings
from app.recorder.storage import StorageCare
from app.services.alerts import AlertService
from app.services.events import EventService
from app.services.mediamtx import mediamtx_service
from app.sources.rtsp import RTSPSource
from app.tools.migrate import migrate
from app.vision.detector import Detector
from app.vision.tracker import Tracker

load_dotenv()

logging.basicConfig(level=logging.INFO)
install_log_redaction()
logger = logging.getLogger(__name__)

clock = Clock()
active_sources: dict[str, RTSPSource] = {}
active_runtimes_map: dict[str, CameraRuntime] = {}
active_recorders: dict[str, FFmpegRecorder] = {}

alert_service = AlertService()
clipper = Clipper()
plate_worker = PlateWorker(load_plate_settings())
register_component("plate_reader", lambda: plate_worker.status())
storage = StorageCare(
    load_storage_settings(), clipper, alert_service, config.app.get("timezone", "Asia/Kolkata"),
    backup_dir=Path(config.paths["backup"]) if config.paths.get("backup") else None,
)
register_component("storage", lambda: storage.status(get_connection()))
event_service = EventService(
    alert_service=alert_service, clipper=clipper, plates_available=lambda: plate_worker.available,
    recording_allowed=lambda: not storage.emergency, defer_clips=True,
)
shared_detector: Detector | None = None
_detector_error = ""
_detector_retry_at = 0.0


def _get_detector() -> Detector | None:
    """Load the detector once. After a failure it is tried again later; live video and recording go on without it."""
    global shared_detector, _detector_error, _detector_retry_at
    if shared_detector is None and time.monotonic() >= _detector_retry_at:
        try:
            shared_detector, _detector_error = Detector(), ""
        except Exception as e:  # noqa: BLE001 - whatever is wrong with the weights, the rest keeps running
            _detector_error = f"The vehicle detector could not be loaded: {type(e).__name__}. No alerts are created"
            _detector_retry_at = time.monotonic() + float(config.health.get("detector_retry_s", 60))
            logger.error("%s (%s)", _detector_error, e)
    return shared_detector


def _detector_status() -> dict[str, str]:
    if shared_detector is not None:
        return {"status": "ok", "message": "Running"}
    return {"status": "off", "message": _detector_error} if _detector_error else {
        "status": "idle", "message": "Starts with the first online camera"}


register_component("detector", _detector_status)


def monitor_cameras() -> None:
    """One round: open, close and restart cameras, analysis and recorders to match the database."""
    conn = get_connection()
    cams = conn.execute(
        "SELECT id, name, rtsp_url_enc, enabled, status, width, height, fps FROM cameras"
    ).fetchall()
    cam_ids_in_db = {c["id"] for c in cams}

    # Stop and remove any cameras deleted from DB
    for cid in list(active_sources.keys()):
        if cid not in cam_ids_in_db:
            if cid in active_runtimes_map:
                rt = active_runtimes_map.pop(cid)
                rt.stop()
                unregister_runtime(cid)
            if cid in active_recorders:
                rec = active_recorders.pop(cid)
                rec.stop()
            src = active_sources.pop(cid)
            src.stop()

    for cam in cams:
        cam_id = cam["id"]
        if not cam["enabled"]:
            if cam_id in active_runtimes_map:
                rt = active_runtimes_map.pop(cam_id)
                rt.stop()
                unregister_runtime(cam_id)
            if cam_id in active_recorders:
                rec = active_recorders.pop(cam_id)
                rec.stop()
            if cam_id in active_sources:
                active_sources[cam_id].stop()
                del active_sources[cam_id]
            continue

        if cam_id not in active_sources:
            try:
                url = decrypt_url(cam["rtsp_url_enc"])
            except Exception as e:  # noqa: BLE001
                logger.error(f"Failed to decrypt RTSP URL for camera {cam_id}: {type(e).__name__} {e}")
                continue
            src = RTSPSource(url, clock, frozen_timeout=2.5, camera_id=cam_id)
            src.start()
            active_sources[cam_id] = src

        src = active_sources[cam_id]
        new_status = "online" if src.online else "offline"

        # Update camera dimensions and fps if stream is online and db lacks them
        if src.online and src.width and src.height:
            if cam["width"] is None or cam["height"] is None or cam["fps"] is None:
                conn.execute(
                    "UPDATE cameras SET width = ?, height = ?, fps = ? WHERE id = ?",
                    (src.width, src.height, src.fps, cam_id)
                )
                conn.commit()

        if new_status != cam["status"]:
            now_ms = clock.now_ms()
            conn.execute("UPDATE cameras SET status = ? WHERE id = ?", (new_status, cam_id))
            conn.commit()

            ws.manager.broadcast_sync({
                "type": "camera.status",
                "camera_id": cam_id,
                "status": new_status,
                "ts_ms": now_ms,
            })

            if new_status == "offline":
                alert_service.raise_camera_offline(cam_id, cam["name"], now_ms, conn)
            elif new_status == "online":
                alert_service.clear_camera_offline(cam_id, conn)

        # Start analysis runtime and recorder once online
        if src.online:
            if cam_id not in active_runtimes_map and (detector := _get_detector()) is not None:
                try:
                    analyzer = Analyzer(
                        camera_id=cam_id,
                        source=src,
                        detector=detector,
                        tracker=Tracker(fps=int(src.fps or 25))
                    )
                    plate_worker.start()
                    rules, zones = load_rules_for_camera(cam_id, conn)
                    runtime = CameraRuntime(
                        camera_id=cam_id,
                        analyzer=analyzer,
                        event_service=event_service,
                        rules=rules,
                        zones=zones,
                        clipper=clipper,
                        clock=clock,
                        camera_name=cam["name"],
                        plate_worker=plate_worker
                    )
                    register_runtime(runtime)
                    runtime.start()
                    active_runtimes_map[cam_id] = runtime
                    logger.info(f"Started analysis runtime for camera {cam_id} ({cam['name']})")
                except Exception as e:  # noqa: BLE001
                    logger.error(f"Failed to start CameraRuntime for {cam_id}: {e}", exc_info=True)

            if storage.emergency:
                if cam_id in active_recorders:
                    logger.error("Disk almost full: recording of camera %s stopped", cam_id)
                    active_recorders.pop(cam_id).stop()
            elif cam_id not in active_recorders:
                try:
                    url = decrypt_url(cam["rtsp_url_enc"])
                    rec = FFmpegRecorder(camera_id=cam_id, rtsp_url=url, clock=clock)
                    rec.start()
                    active_recorders[cam_id] = rec
                    logger.info(f"Started continuous recorder for camera {cam_id}")
                except Exception as e:  # noqa: BLE001
                    logger.error(f"Failed to start FFmpegRecorder for {cam_id}: {e}", exc_info=True)
            else:
                active_recorders[cam_id].check_health()  # restarts it when FFmpeg has ended


_jobs: list[PeriodicThread] = []
_shutdown = threading.Event()  # long jobs check it between two items


def repair_clips() -> None:
    """Cut the clips of ended events once their recording is complete."""
    conn = get_connection()

    def on_failed(clip_id: str) -> None:
        alert_service.raise_clip_damaged(clip_id, "missing", clock.now_ms(), conn)

    for clip in clipper.repair_all_pending(conn, on_failed=on_failed, stop=_shutdown.is_set):
        row = conn.execute("SELECT id FROM events WHERE clip_id = ?", (clip.clip_id,)).fetchone()
        if row:  # open pages can show the video now
            ws.manager.broadcast_event("event.updated", event_service.get_event_by_id(conn, row["id"]) or {})


def care_for_storage() -> None:
    """Retention, disk check, file check and backup; also ends alerts whose time is over."""
    conn = get_connection()
    storage.tick(conn)
    alert_service.expire_alerts(clock.now_ms(), conn)


def sync_mediamtx() -> None:
    """Keep MediaMTX informed about the cameras; it forgets them when it is restarted."""
    mediamtx_service.sync_all_cameras(get_connection())




def start_jobs() -> None:
    """Start all background work."""
    _shutdown.clear()
    _jobs.extend([
        PeriodicThread("camera-monitor", 1.0, monitor_cameras),
        PeriodicThread("clip-repair", float(config.clips.get("retry_interval_s", 5.0)), repair_clips),
        PeriodicThread("storage-care", storage.settings.disk.check_interval_s, care_for_storage),
        PeriodicThread("mediamtx-sync", float(config.health.get("mediamtx_sync_s", 30)), sync_mediamtx),
    ])
    for job in _jobs:
        job.start()


def _stop_all(what: str, items: dict[str, Any]) -> None:
    """Stop several cameras at once, so shutdown takes as long as the slowest one, and log what goes wrong."""
    def stop(entry: tuple[str, Any]) -> None:
        try:
            entry[1].stop()
        except Exception as e:  # noqa: BLE001 - the others must still be stopped
            logger.error("Could not stop %s of camera %s: %s: %s", what, entry[0], type(e).__name__, e)

    if items:
        with ThreadPoolExecutor(len(items), thread_name_prefix="shutdown") as pool:
            list(pool.map(stop, items.items()))
        items.clear()


def stop_everything() -> None:
    """Stop the jobs first, so that nothing is started again, then analysis, plates, recorders and cameras."""
    _shutdown.set()
    limit = float(config.health.get("shutdown_job_s", 15))
    for job in _jobs:
        job.stop(limit)
    _jobs.clear()
    for camera_id in list(active_runtimes_map):
        unregister_runtime(camera_id)
    _stop_all("analysis", active_runtimes_map)
    plate_worker.stop()
    _stop_all("recorder", active_recorders)
    _stop_all("source", active_sources)


@asynccontextmanager
async def lifespan(app: FastAPI):
    # Set event loop for WebSocket thread-safe broadcasts
    ws.manager.set_loop(asyncio.get_running_loop())

    # Run migrations
    conn = get_connection()
    check_database(conn)
    migrate(clock)

    # Bootstrap owner
    owner_username = os.getenv("OWNER_USERNAME", "admin")
    owner_password = os.getenv("OWNER_PASSWORD", "admin")

    existing = conn.execute("SELECT id FROM users WHERE username = ?", (owner_username,)).fetchone()
    if not existing:
        # Check if any owner exists
        any_owner = conn.execute("SELECT id FROM users WHERE role = 'owner'").fetchone()
        if not any_owner:
            user_id = str(ulid.ULID())
            pwd_hash = get_password_hash(owner_password)
            conn.execute(
                "INSERT INTO users (id, username, password_hash, role, active, created_at) VALUES (?, ?, ?, ?, ?, ?)",
                (user_id, owner_username, pwd_hash, 'owner', 1, clock.now_ms())
            )
            conn.commit()
            logger.info(f"Bootstrapped default owner: {owner_username}")
            if not os.getenv("OWNER_PASSWORD"):
                logger.warning("OWNER_PASSWORD is not set in .env, so the first password is 'admin'. Set one now")

    startup = run_checks([
        lambda: check_folder(Path(config.paths.get("data_dir", "data"))),
        lambda: check_program("ffmpeg"),
        lambda: check_program("ffprobe"),
        lambda: check_gpu(config.app.get("device", "cuda")),
    ])
    register_component("startup", lambda: {"status": "ok", "checks": startup})

    start_jobs()
    yield
    await asyncio.to_thread(stop_everything)


app = FastAPI(title="MCVMS", lifespan=lifespan)

app.include_router(auth.router, prefix="/api/v1")
app.include_router(users.router, prefix="/api/v1")
app.include_router(cameras.router, prefix="/api/v1")
app.include_router(zones.router, prefix="/api/v1")
app.include_router(actions.router, prefix="/api/v1")
app.include_router(templates.router, prefix="/api/v1")
app.include_router(calendar.router, prefix="/api/v1")
app.include_router(events.router, prefix="/api/v1")
app.include_router(alerts.router, prefix="/api/v1")
app.include_router(system.router, prefix="/api/v1")
app.include_router(ws.router)


@app.get("/health")
def health_check():
    return {"status": "ok"}


@app.get("/system/health")
def system_health():
    return get_health_status().model_dump()
