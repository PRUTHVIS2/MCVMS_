"""Clip cutting service for event and sighting clips.

docs/07 s3 & docs/05 s6:
- Event clip: start - pre_roll_s (15s) to end + hold_s (20s), capped at max_clip_min.
- Sighting clip: exactly 10s anchor window [anchor - 4s, anchor + 6s].
- Method: segment lookup, wait up to 15s for covering segments, concat, trim,
  re-encode (h264_nvenc with libx264 fallback), atomic write, SHA-256, sidecar, key frames.
- Batch mode: cuts directly from source video file.
"""

import os
import json
import hashlib
import subprocess
import threading
import time
import logging
from datetime import datetime, timezone
from pathlib import Path
from collections.abc import Callable
from typing import Dict, List, Optional, Tuple, Any
from dataclasses import dataclass, field
import ulid

from app.config import config
from app.core.clock import Clock
from app.recorder.policy import RetentionPolicy, expiry, load_storage_settings

logger = logging.getLogger(__name__)

SEGMENT_S = 10  # length of one file of the continuous recording (docs/07 s2)


@dataclass
class ClipRequest:
    """Request to generate a clip."""
    kind: str  # 'event' | 'sighting'
    camera_id: str
    start_ts_ms: int
    end_ts_ms: int
    anchor_ts_ms: Optional[int] = None
    pre_roll_s: float = 15.0
    hold_s: float = 20.0
    max_clip_min: float = 15.0
    sighting_length_s: float = 10.0
    sighting_pre_s: float = 4.0
    retention_class: Optional[str] = None
    metadata: Dict[str, Any] = field(default_factory=dict)
    clip_id: Optional[str] = None


@dataclass
class ClipResult:
    """Outcome of clip cutting."""
    clip_id: str
    kind: str
    camera_id: str
    path: str
    sidecar_path: str
    start_ts: int
    end_ts: int
    duration_s: float
    size_bytes: int
    sha256: str
    status: str  # 'ready' | 'incomplete' | 'needs_repair' | 'failed'
    key_frames: List[str]
    created_at: int
    status_reason: str = ""
    window_start_ts: Optional[int] = None
    window_end_ts: Optional[int] = None


def compute_clip_window(
    kind: str,
    start_ts_ms: int,
    end_ts_ms: int,
    pre_roll_s: float = 15.0,
    hold_s: float = 20.0,
    max_clip_min: float = 15.0,
    anchor_ts_ms: Optional[int] = None,
    sighting_length_s: float = 10.0,
    sighting_pre_s: float = 4.0
) -> Tuple[int, int, float]:
    """Calculate exact [window_start_ms, window_end_ms] and duration_s.
    
    docs/07 s3:
    Event: start - pre_roll_s to end + hold_s, capped at max_clip_min.
    Sighting: exactly 10s anchored around anchor_ts_ms [anchor - pre_s, anchor + (length_s - pre_s)].
    """
    if kind == "sighting":
        anchor = anchor_ts_ms if anchor_ts_ms is not None else start_ts_ms
        window_start = anchor - int(sighting_pre_s * 1000)
        window_end = window_start + int(sighting_length_s * 1000)
        duration_s = sighting_length_s
        return window_start, window_end, duration_s

    # Default: kind == "event"
    window_start = start_ts_ms - int(pre_roll_s * 1000)
    window_end = end_ts_ms + int(hold_s * 1000)
    max_duration_ms = int(max_clip_min * 60 * 1000)

    if (window_end - window_start) > max_duration_ms:
        window_end = window_start + max_duration_ms

    duration_s = (window_end - window_start) / 1000.0
    return window_start, window_end, duration_s


def parse_segment_timestamp(filename_or_path: str, tz: Optional[Any] = timezone.utc) -> Optional[int]:
    """Parse segment timestamp YYYYMMDD_HHMMSS from filename to epoch ms."""
    name = Path(filename_or_path).stem
    target_tz = tz or timezone.utc
    try:
        dt = datetime.strptime(name[:15], "%Y%m%d_%H%M%S")
        dt = dt.replace(tzinfo=target_tz)
        return int(dt.timestamp() * 1000)
    except Exception:
        return None


_sidecar_lock = threading.Lock()


def run_ffmpeg(cmd: List[str]) -> bool:
    """Run one FFmpeg command. False when it fails or exceeds `clips.ffmpeg_timeout_s`; it is then killed."""
    try:
        res = subprocess.run(cmd, capture_output=True, timeout=float(config.clips.get("ffmpeg_timeout_s", 300)))
    except (subprocess.TimeoutExpired, OSError) as e:
        logger.error(f"FFmpeg did not finish: {type(e).__name__}")
        return False
    return res.returncode == 0


def update_sidecar(sidecar_path: Path, changes: dict[str, Any]) -> None:
    """Merge `changes` into a sidecar.

    The clip repair job and late plate results change the same file from different threads, so nobody may write back
    a copy read earlier.
    """
    with _sidecar_lock:
        with open(sidecar_path, "r", encoding="utf-8") as f:
            data = json.load(f)
        data.update(changes)
        tmp = sidecar_path.with_suffix(".tmp")
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=2)
        tmp.replace(sidecar_path)


def compute_sha256(filepath: Path) -> str:
    """Compute SHA-256 hash of a file."""
    h = hashlib.sha256()
    with open(filepath, "rb") as f:
        while chunk := f.read(65536):
            h.update(chunk)
    return h.hexdigest()


def get_video_duration_ffprobe(filepath: Path) -> float:
    """Get accurate duration of a video file using ffprobe."""
    cmd = [
        "ffprobe",
        "-v", "error",
        "-show_entries", "format=duration",
        "-of", "default=noprint_wrappers=1:nokey=1",
        str(filepath)
    ]
    try:
        res = subprocess.run(
            cmd, capture_output=True, text=True, check=True, timeout=float(config.clips.get("probe_timeout_s", 15))
        )
        return float(res.stdout.strip())
    except Exception:
        return 0.0


class Clipper:
    """Cuts, encodes, and sidecars event and sighting clips."""

    def __init__(
        self,
        clips_dir: str = "data/clips",
        continuous_dir: str = "data/continuous",
        clock: Optional[Clock] = None,
        segment_tz: Optional[Any] = timezone.utc,
        segment_gap_tolerance_ms: Optional[int] = None,
        retention: Optional[RetentionPolicy] = None
    ):
        self.retention = retention or load_storage_settings().retention
        self.clips_dir = Path(clips_dir)
        self.continuous_dir = Path(continuous_dir)
        self.clock = clock or Clock()
        self.segment_tz = segment_tz or timezone.utc
        self.segment_gap_tolerance_ms = (
            segment_gap_tolerance_ms
            if segment_gap_tolerance_ms is not None
            else int(config.clips.get("segment_gap_tolerance_ms", 2500))
        )

    def find_covering_segments(
        self,
        camera_id: str,
        window_start_ms: int,
        window_end_ms: int,
        segment_duration_s: float = 10.0,
        wait_timeout_s: float = 15.0
    ) -> List[Tuple[Path, int, int]]:
        """Find continuous segment files covering the window.
        
        Returns list of (segment_path, seg_start_ms, seg_end_ms).
        Waits up to wait_timeout_s for newly written segments to appear.
        Filters out 0-byte and still-being-written segments.
        """
        cam_dir = self.continuous_dir / camera_id
        deadline = time.time() + wait_timeout_s

        while True:
            if not cam_dir.exists():
                time.sleep(0.5)
                if time.time() > deadline:
                    break
                continue

            available_segments: List[Tuple[Path, int, int]] = []
            # Ignore zero-byte files (actively being created by FFmpeg)
            files = [f for f in sorted(cam_dir.glob("*.mkv")) if f.stat().st_size > 0]

            for i, f in enumerate(files):
                seg_start = parse_segment_timestamp(f.name, tz=self.segment_tz)
                if seg_start is None:
                    continue

                # Check if there is a next file to establish exact segment boundary
                if i + 1 < len(files):
                    next_start = parse_segment_timestamp(files[i + 1].name, tz=self.segment_tz)
                    if next_start is not None and next_start > seg_start and (next_start - seg_start) <= int((segment_duration_s + 5.0) * 1000):
                        seg_end = next_start
                    else:
                        seg_end = seg_start + int(segment_duration_s * 1000)
                else:
                    # Last completed file: use probed duration if possible
                    dur = get_video_duration_ffprobe(f)
                    if dur > 0:
                        seg_end = seg_start + int(dur * 1000)
                    else:
                        seg_end = seg_start + int(segment_duration_s * 1000)

                available_segments.append((f, seg_start, seg_end))

            # Filter overlapping segments
            overlapping = [
                (f, s_start, s_end)
                for f, s_start, s_end in available_segments
                if not (s_end < window_start_ms or s_start > window_end_ms)
            ]

            # Check if latest overlapping segment covers window_end_ms
            if overlapping:
                latest_seg_end = max(s_end for _, _, s_end in overlapping)
                if latest_seg_end >= window_end_ms:
                    return overlapping

            if time.time() >= deadline:
                # Return whatever partial segments we found
                return overlapping

            time.sleep(0.5)

        return []

    def cut_clip_from_file(
        self,
        source_video: Path,
        output_path: Path,
        start_offset_s: float,
        duration_s: float
    ) -> bool:
        """Cut and re-encode a clip directly from a video file (batch mode)."""
        output_path.parent.mkdir(parents=True, exist_ok=True)
        temp_output = output_path.with_name(f"{output_path.name}.tmp.{os.getpid()}.mp4")

        # Try h264_nvenc first, fallback to libx264
        codecs_to_try = [
            ["-c:v", "h264_nvenc", "-preset", "p4", "-cq", "24"],
            ["-c:v", "libx264", "-preset", "fast", "-crf", "23"]
        ]

        success = False
        for codec_args in codecs_to_try:
            cmd = [
                "ffmpeg",
                "-hide_banner",
                "-loglevel", "error",
                "-ss", f"{start_offset_s:.3f}",
                "-i", str(source_video),
                "-t", f"{duration_s:.3f}"
            ] + codec_args + [
                "-pix_fmt", "yuv420p",
                "-an",
                "-movflags", "+faststart",
                "-y",
                str(temp_output)
            ]

            if run_ffmpeg(cmd) and temp_output.exists() and temp_output.stat().st_size > 0:
                success = True
                break

        if success:
            os.replace(temp_output, output_path)
            return True
        else:
            if temp_output.exists():
                try:
                    temp_output.unlink()
                except Exception:
                    pass
            return False

    def cut_clip_from_segments(
        self,
        segments: List[Tuple[Path, int, int]],
        output_path: Path,
        window_start_ms: int,
        duration_s: float
    ) -> bool:
        """Concat and trim segments to create exact clip."""
        if not segments:
            return False

        output_path.parent.mkdir(parents=True, exist_ok=True)
        temp_output = output_path.with_name(f"{output_path.name}.tmp.{os.getpid()}.mp4")

        # Create concat list file
        concat_txt = output_path.with_name(f"{output_path.stem}.concat.txt")
        first_seg_start = segments[0][1]
        offset_s = max(0.0, (window_start_ms - first_seg_start) / 1000.0)

        with open(concat_txt, "w", encoding="utf-8") as f:
            for p, _, _ in segments:
                # Use forward slashes for ffmpeg concat list
                clean_path = str(p.resolve()).replace("\\", "/")
                f.write(f"file '{clean_path}'\n")

        codecs_to_try = [
            ["-c:v", "h264_nvenc", "-preset", "p4", "-cq", "24"],
            ["-c:v", "libx264", "-preset", "fast", "-crf", "23"]
        ]

        success = False
        for codec_args in codecs_to_try:
            cmd = [
                "ffmpeg",
                "-hide_banner",
                "-loglevel", "error",
                "-f", "concat",
                "-safe", "0",
                "-i", str(concat_txt),
                "-ss", f"{offset_s:.3f}",
                "-t", f"{duration_s:.3f}"
            ] + codec_args + [
                "-pix_fmt", "yuv420p",
                "-an",
                "-movflags", "+faststart",
                "-y",
                str(temp_output)
            ]

            if run_ffmpeg(cmd) and temp_output.exists() and temp_output.stat().st_size > 0:
                success = True
                break

        if concat_txt.exists():
            try:
                concat_txt.unlink()
            except Exception:
                pass

        if success:
            os.replace(temp_output, output_path)
            return True
        else:
            if temp_output.exists():
                try:
                    temp_output.unlink()
                except Exception:
                    pass
            return False

    def extract_key_frames(
        self,
        clip_path: Path,
        duration_s: Optional[float] = None,
        trigger_s: float | None = None
    ) -> List[str]:
        """Extract the first picture, the one at `trigger_s` (the middle if unknown) and the last one as JPEGs."""
        if not clip_path.exists():
            return []

        # Always probe the actual file duration to guarantee timestamps are valid
        actual_dur = get_video_duration_ffprobe(clip_path)
        if actual_dur <= 0:
            actual_dur = duration_s or 0.0
        if actual_dur <= 0:
            return []

        base_stem = clip_path.stem
        parent = clip_path.parent
        key_frames = []

        last = max(0.0, round(actual_dur - 0.1, 3))
        timestamps = [
            ("first", 0.0),
            ("anchor", round(actual_dur / 2.0 if trigger_s is None else min(max(0.0, trigger_s), last), 3)),
            ("last", last)
        ]

        for label, t in timestamps:
            img_name = f"{base_stem}_key_{label}.jpg"
            img_path = parent / img_name
            cmd = [
                "ffmpeg",
                "-hide_banner",
                "-loglevel", "error",
                "-ss", f"{t:.3f}",
                "-i", str(clip_path),
                "-vframes", "1",
                "-q:v", "2",
                "-y",
                str(img_path)
            ]
            if run_ffmpeg(cmd) and img_path.exists():
                key_frames.append(img_name)

        return key_frames

    def process_clip_request(
        self,
        req: ClipRequest,
        has_gap_fn: Optional[Any] = None,
        source_file: Optional[Path] = None,
        source_start_ms: Optional[int] = None,
        db_conn: Optional[Any] = None,
        wait_timeout_s: float = 15.0,
        defer: bool = False
    ) -> ClipResult:
        """Execute full clip cutting workflow.

        With `defer` only the sidecar and a 'pending' row are written; `repair_all_pending` cuts the clip once its end
        is recorded. Live cameras use this, because cutting takes a second or more and the rules would stand still.
        """
        clip_id = req.clip_id or str(ulid.ULID())
        now_ms = self.clock.now_ms()

        # Compute exact time window
        win_start, win_end, duration_s = compute_clip_window(
            kind=req.kind,
            start_ts_ms=req.start_ts_ms,
            end_ts_ms=req.end_ts_ms,
            pre_roll_s=req.pre_roll_s,
            hold_s=req.hold_s,
            max_clip_min=req.max_clip_min,
            anchor_ts_ms=req.anchor_ts_ms,
            sighting_length_s=req.sighting_length_s,
            sighting_pre_s=req.sighting_pre_s
        )

        # Date hierarchy path: data/clips/<yyyy>/<mm>/<dd>/<camera>/<id>.mp4
        dt = datetime.fromtimestamp(win_start / 1000.0, tz=timezone.utc)
        sub_dir = self.clips_dir / dt.strftime("%Y") / dt.strftime("%m") / dt.strftime("%d") / req.camera_id
        final_mp4 = sub_dir / f"{clip_id}.mp4"
        sidecar_json = sub_dir / f"{clip_id}.meta.json"

        # Check for recording gap
        has_gap = has_gap_fn(win_start, win_end) if has_gap_fn else False

        cut_success = False
        status_reason = ""
        status = "pending"
        trigger_ts = req.anchor_ts_ms or req.start_ts_ms
        video_start = win_start  # later than win_start when the beginning was not recorded

        # Determine effective retention class per docs/07 section 5
        if req.retention_class is not None:
            eff_retention_class = req.retention_class
        elif req.kind == "sighting":
            status_meta = req.metadata.get("status")
            ret_override = req.metadata.get("retention_class")
            if ret_override:
                eff_retention_class = ret_override
            elif status_meta == "needs_review":
                eff_retention_class = "sighting_needs_review"
            elif status_meta == "unregistered":
                eff_retention_class = "sighting_unregistered"
            elif status_meta == "verify":
                eff_retention_class = "sighting_verify"
            elif status_meta == "confirmed":
                eff_retention_class = "sighting_confirmed"
            else:
                eff_retention_class = "sighting_resolved"
        else:
            severity = req.metadata.get("severity")
            if severity in ("low", "medium", "critical"):
                eff_retention_class = f"event_{severity}"
            else:
                eff_retention_class = "event_medium"

        if defer:
            cut_success = False
            status = "pending"
            status_reason = "Waiting for the recording"
        elif source_file is not None and source_file.exists():
            # Batch mode: cut directly from file
            source_dur = get_video_duration_ffprobe(source_file)
            base_t = source_start_ms or req.start_ts_ms
            source_dur_ms = int(source_dur * 1000) if source_dur > 0 else 0

            # Clamp sidecar window to source file range [base_t, base_t + source_dur_ms]
            if source_dur_ms > 0:
                win_start = max(base_t, min(win_start, base_t + source_dur_ms))
                win_end = max(win_start, min(win_end, base_t + source_dur_ms))

            video_start = win_start
            offset_s = max(0.0, (win_start - base_t) / 1000.0)
            if source_dur > 0:
                offset_s = min(offset_s, source_dur)
                # Clamp nominal duration to remaining source length
                duration_s = max(0.0, min(duration_s, source_dur - offset_s))
            cut_success = self.cut_clip_from_file(source_file, final_mp4, offset_s, duration_s)
            status = "ready" if cut_success else "needs_repair"
            status_reason = "Full coverage (batch file)" if cut_success else "Batch cut failed"
        else:
            # Live mode: cut from continuous segments
            segments = self.find_covering_segments(req.camera_id, win_start, win_end, wait_timeout_s=wait_timeout_s)
            if not segments:
                cut_success = False
                status = "needs_repair"
                status_reason = f"No covering segments found for {req.camera_id} in window [{win_start}, {win_end}]"
                logger.warning(f"Clip {clip_id}: {status_reason}")
            else:
                segments.sort(key=lambda x: x[1])
                # Refine segment ends using probed duration where available
                refined_segments = []
                for p, s_start, s_end in segments:
                    dur = get_video_duration_ffprobe(p)
                    if dur > 0:
                        actual_end = s_start + int(dur * 1000)
                    else:
                        actual_end = s_end
                    refined_segments.append((p, s_start, max(s_end, actual_end)))
                segments = refined_segments

                first_seg_start = segments[0][1]
                video_start = max(win_start, first_seg_start)
                latest_seg_end = max(s_end for _, _, s_end in segments)

                # Gap tolerance allows for camera keyframe / GOP interval and timestamp quantization (from config)
                gap_tolerance_ms = self.segment_gap_tolerance_ms
                has_segment_gap = any(
                    (segments[i + 1][1] - segments[i][2]) > gap_tolerance_ms
                    for i in range(len(segments) - 1)
                )

                if latest_seg_end <= win_start or first_seg_start >= win_end:
                    cut_success = False
                    status = "needs_repair"
                    status_reason = f"Segments span [{first_seg_start}, {latest_seg_end}], which does not overlap requested window [{win_start}, {win_end}]"
                    logger.warning(f"Clip {clip_id}: {status_reason}")
                else:
                    is_partial = (first_seg_start > win_start or latest_seg_end < win_end or has_segment_gap or has_gap)
                    cut_success = self.cut_clip_from_segments(segments, final_mp4, win_start, duration_s)
                    if not cut_success:
                        status = "needs_repair"
                        status_reason = "FFmpeg cut failed from segments"
                        logger.error(f"Clip {clip_id}: {status_reason}")
                    elif is_partial:
                        status = "incomplete"
                        if has_segment_gap:
                            status_reason = f"Partial coverage (gap between segments): requested window [{win_start}, {win_end}]"
                        elif has_gap:
                            status_reason = f"Partial coverage (recorder gap recorded): requested window [{win_start}, {win_end}]"
                        else:
                            status_reason = f"Partial coverage: segments span [{first_seg_start}, {latest_seg_end}], requested window [{win_start}, {win_end}]"
                        logger.warning(f"Clip {clip_id}: {status_reason}")
                    else:
                        status = "ready"
                        status_reason = "Full coverage"

        if not cut_success:
            if status not in ("incomplete", "pending"):
                status = "needs_repair"
            sha256 = ""
            size_bytes = 0
            measured_dur_s = 0.0
            key_frames = []
        else:
            probe_dur = get_video_duration_ffprobe(final_mp4)
            measured_dur_s = probe_dur if probe_dur > 0 else duration_s
            sha256 = compute_sha256(final_mp4)
            size_bytes = final_mp4.stat().st_size
            key_frames = self.extract_key_frames(final_mp4, measured_dur_s, (trigger_ts - video_start) / 1000.0)

        # Sighting clips no longer exist as a feature, so only event classes have an expiry date.
        expires_at = expiry(eff_retention_class, now_ms, self.retention)

        # Write sidecar JSON
        sidecar_data = {
            "id": clip_id,
            "kind": req.kind,
            "camera_id": req.camera_id,
            "path": str(final_mp4),
            "sidecar_path": str(sidecar_json),
            "start_ts": win_start,
            "end_ts": win_end,
            "window_start_ts": win_start,
            "window_end_ts": win_end,
            "trigger_ts": trigger_ts,
            "duration_s": measured_dur_s,
            "size_bytes": size_bytes,
            "sha256": sha256,
            "status": status,
            "status_reason": status_reason,
            "key_frames": key_frames,
            "retention_class": eff_retention_class,
            "created_at": now_ms,
            "expires_at": expires_at,
            "metadata": req.metadata
        }

        sub_dir.mkdir(parents=True, exist_ok=True)
        with open(sidecar_json, "w", encoding="utf-8") as f:
            json.dump(sidecar_data, f, indent=2)

        # Update SQLite if db connection provided
        if db_conn is not None:
            try:
                db_conn.execute(
                    """
                    INSERT INTO clips (
                        id, kind, camera_id, path, sidecar_path, start_ts, end_ts,
                        duration_s, size_bytes, sha256, status, retention_class, created_at, expires_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(id) DO UPDATE SET
                        path=excluded.path,
                        sidecar_path=excluded.sidecar_path,
                        status=excluded.status,
                        sha256=excluded.sha256,
                        size_bytes=excluded.size_bytes,
                        duration_s=excluded.duration_s
                    """,
                    (
                        clip_id, req.kind, req.camera_id, str(final_mp4), str(sidecar_json),
                        win_start, win_end, measured_dur_s, size_bytes, sha256, status,
                        eff_retention_class, now_ms, expires_at
                    )
                )
                db_conn.commit()
            except Exception as e:
                logger.error(f"Failed to record clip in database: {e}")

        return ClipResult(
            clip_id=clip_id,
            kind=req.kind,
            camera_id=req.camera_id,
            path=str(final_mp4),
            sidecar_path=str(sidecar_json),
            start_ts=win_start,
            end_ts=win_end,
            duration_s=measured_dur_s,
            size_bytes=size_bytes,
            sha256=sha256,
            status=status,
            key_frames=key_frames,
            created_at=now_ms,
            status_reason=status_reason,
            window_start_ts=win_start,
            window_end_ts=win_end
        )

    def repair_clip(
        self,
        clip_id: str,
        db_conn: Optional[Any] = None,
        has_gap_fn: Optional[Any] = None
    ) -> Optional[ClipResult]:
        """Re-attempt cutting a clip that was marked 'needs_repair'."""
        clip_row = None
        if db_conn is not None:
            cursor = db_conn.execute("SELECT * FROM clips WHERE id = ?", (clip_id,))
            clip_row = cursor.fetchone()
            if not clip_row:
                logger.warning(f"Clip {clip_id} not found in database for repair")
                return None
            if clip_row["status"] not in ("pending", "needs_repair", "failed", "incomplete"):
                logger.info(f"Clip {clip_id} does not need repair (status={clip_row['status']})")
                return None

        # Look for sidecar JSON to get context
        sidecar_path = None
        if clip_row and clip_row["sidecar_path"]:
            sidecar_path = Path(clip_row["sidecar_path"])
        else:
            matches = list(self.clips_dir.glob(f"**/{clip_id}.meta.json"))
            if matches:
                sidecar_path = matches[0]

        if not sidecar_path or not sidecar_path.exists():
            logger.error(f"Cannot repair clip {clip_id}: sidecar {sidecar_path} not found")
            return None

        with open(sidecar_path, "r", encoding="utf-8") as f:
            sidecar_data = json.load(f)

        retry_limit = int(config.clips.get("retry_limit", 5))
        current_retries = sidecar_data.get("retry_count", 0)
        if clip_row and clip_row["status"] == "incomplete" and current_retries >= retry_limit:
            logger.info(f"Clip {clip_id} reached retry limit ({retry_limit})")
            return None

        camera_id = sidecar_data["camera_id"]
        start_ts = sidecar_data["start_ts"]
        end_ts = sidecar_data["end_ts"]
        # Full requested window duration
        nominal_duration_s = max(0.0, (end_ts - start_ts) / 1000.0)
        duration_s = nominal_duration_s if nominal_duration_s > 0 else sidecar_data.get("duration_s", 10.0)
        kind = sidecar_data.get("kind", "event")
        final_mp4 = Path(sidecar_data["path"])

        # Try to find covering segments now
        segments = self.find_covering_segments(camera_id, start_ts, end_ts, wait_timeout_s=2.0)
        if not segments:
            logger.info(f"Still no covering segments for clip {clip_id}")
            return None

        segments.sort(key=lambda x: x[1])
        # Refine segment ends using probed duration where available
        refined_segments = []
        for p, s_start, s_end in segments:
            dur = get_video_duration_ffprobe(p)
            if dur > 0:
                actual_end = s_start + int(dur * 1000)
            else:
                actual_end = s_end
            refined_segments.append((p, s_start, max(s_end, actual_end)))
        segments = refined_segments

        first_seg_start = segments[0][1]
        latest_seg_end = max(s_end for _, _, s_end in segments)
        has_segment_gap = any(
            (segments[i + 1][1] - segments[i][2]) > self.segment_gap_tolerance_ms
            for i in range(len(segments) - 1)
        )

        if latest_seg_end <= start_ts or first_seg_start >= end_ts:
            logger.info(f"Segments do not overlap clip {clip_id} window")
            return None

        is_partial = (first_seg_start > start_ts or latest_seg_end < end_ts or has_segment_gap or (has_gap_fn(start_ts, end_ts) if has_gap_fn else False))
        
        # If still incomplete and no additional segments appeared, avoid redundant re-encode
        if clip_row and clip_row["status"] == "incomplete" and is_partial:
            update_sidecar(sidecar_path, {"retry_count": current_retries + 1})
            return None

        cut_success = self.cut_clip_from_segments(segments, final_mp4, start_ts, duration_s)
        if not cut_success:
            logger.warning(f"Repair cut failed for clip {clip_id}")
            return None

        status = "incomplete" if is_partial else "ready"
        status_reason = f"Partial coverage: segments span [{first_seg_start}, {latest_seg_end}]" if is_partial else "Full coverage"
        probe_dur = get_video_duration_ffprobe(final_mp4)
        measured_dur_s = probe_dur if probe_dur > 0 else duration_s
        sha256 = compute_sha256(final_mp4)
        size_bytes = final_mp4.stat().st_size
        trigger_ts = sidecar_data.get("trigger_ts")  # missing in sidecars written before 2026-12-14
        trigger_s = (trigger_ts - max(start_ts, first_seg_start)) / 1000.0 if trigger_ts else None
        key_frames = self.extract_key_frames(final_mp4, measured_dur_s, trigger_s)

        # Update sidecar
        update_sidecar(sidecar_path, {
            "status": status, "status_reason": status_reason, "duration_s": measured_dur_s, "sha256": sha256,
            "size_bytes": size_bytes, "key_frames": key_frames, "retry_count": current_retries + 1,
        })

        # Update DB
        if db_conn is not None:
            db_conn.execute(
                """
                UPDATE clips
                SET status = ?, sha256 = ?, size_bytes = ?, duration_s = ?
                WHERE id = ?
                """,
                (status, sha256, size_bytes, measured_dur_s, clip_id)
            )
            db_conn.commit()

        return ClipResult(
            clip_id=clip_id,
            kind=kind,
            camera_id=camera_id,
            path=str(final_mp4),
            sidecar_path=str(sidecar_path),
            start_ts=start_ts,
            end_ts=end_ts,
            window_start_ts=start_ts,
            window_end_ts=end_ts,
            duration_s=measured_dur_s,
            size_bytes=size_bytes,
            sha256=sha256,
            status=status,
            status_reason=status_reason,
            key_frames=key_frames,
            created_at=sidecar_data.get("created_at", self.clock.now_ms())
        )

    def repair_all_pending(
        self,
        db_conn: Any,
        has_gap_fn: Optional[Any] = None,
        on_failed: Callable[[str], None] | None = None,
        stop: Callable[[], bool] | None = None
    ) -> List[ClipResult]:
        """Cut the 'pending' clips and try again those with status 'needs_repair' or 'incomplete', oldest first.

        `on_failed` is called once with the id of a clip that is given up; `stop` ends the round early.
        """
        rows = db_conn.execute(
            "SELECT id, status, end_ts, sidecar_path FROM clips "
            "WHERE status IN ('pending', 'needs_repair', 'incomplete') ORDER BY status = 'incomplete', created_at"
        ).fetchall()
        results = []
        for row in rows:
            if stop is not None and stop():
                break
            # The file that holds the end of the clip is complete one segment later. Trying before that would only
            # use up the retries and cut the same clip twice.
            if row["end_ts"] and self.clock.now_ms() < row["end_ts"] + SEGMENT_S * 1000:
                continue
            res = self.repair_clip(row["id"], db_conn=db_conn, has_gap_fn=has_gap_fn)
            if res:
                results.append(res)
            elif row["status"] != "incomplete" and self._give_up(row, db_conn) and on_failed is not None:
                on_failed(row["id"])
        return results

    def _give_up(self, row: Any, db_conn: Any) -> bool:
        """Count a failed repair. After `clips.retry_limit` attempts the clip is 'failed' and is not tried again."""
        sidecar = Path(row["sidecar_path"]) if row["sidecar_path"] else None
        if sidecar is not None and sidecar.exists():
            with open(sidecar, "r", encoding="utf-8") as f:
                attempts = json.load(f).get("retry_count", 0) + 1
            failed = attempts >= int(config.clips.get("retry_limit", 5))
            update_sidecar(sidecar, {"retry_count": attempts, **({"status": "failed"} if failed else {})})
            if not failed:
                return False
        db_conn.execute("UPDATE clips SET status = 'failed' WHERE id = ?", (row["id"],))
        db_conn.commit()
        return True

    def retry_incomplete_clips(
        self,
        db_conn: Any,
        has_gap_fn: Optional[Any] = None
    ) -> List[ClipResult]:
        """Find all clips with status 'incomplete' and retry cutting until full coverage."""
        cursor = db_conn.execute("SELECT id FROM clips WHERE status = 'incomplete'")
        rows = cursor.fetchall()
        results = []
        for row in rows:
            res = self.repair_clip(row["id"], db_conn=db_conn, has_gap_fn=has_gap_fn)
            if res and res.status == "ready":
                results.append(res)
        return results


