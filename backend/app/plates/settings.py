"""Typed plate configuration with documented defaults.

WHY: every plate threshold lives in `config/app.yaml` under `plate:`, and a typo there should fail loudly instead
of being ignored. If validation fails at start-up, the error names the bad key; remove it to get the default back.

The defaults were fixed BEFORE the Step 12 baseline was run and were not adjusted to its results.
"""

from pydantic import BaseModel, ConfigDict, Field

# State and union territory codes in use, including superseded ones still on the road (OR, UA) and TG next to TS.
_STATES = (
    "AN|AP|AR|AS|BR|CG|CH|DD|DL|DN|GA|GJ|HP|HR|JH|JK|KA|KL|LA|LD|MH|ML|MN|MP|MZ|NL|OD|OR|PB|PY|RJ|SK|TG|TN|TR|TS"
    "|UA|UK|UP|WB"
)


class PlateSettings(BaseModel):
    """Settings for the plate pipeline. Pixel values refer to the full-resolution frame."""

    model_config = ConfigDict(extra="forbid")

    # Live reading (Step 13)
    enabled: bool = Field(True, description="Turn live plate reading on or off.")
    queue_size: int = Field(32, ge=1, description="Vehicle crops waiting to be read; when full the oldest is dropped.")
    track_lost_s: float = Field(2.0, description="A vehicle unseen for this long is finished and its plate is final.")
    line_near_diag: float = Field(
        2.0, description="For line rules, read vehicles within this many box diagonals of the line."
    )
    finalize_wait_s: float = Field(3.0, description="Time given to outstanding reads when a camera stops.")
    engine_retry_s: float = Field(60.0, description="Wait before reloading after all OCR engines failed.")

    # Scheduling
    min_vehicle_px: int = Field(100, description="Skip vehicles whose box is lower than this.")
    vehicle_crop_pad_frac: float = Field(0.05, description="Padding around the vehicle box before plate detection.")
    min_attempt_interval_s: float = Field(0.2, description="Minimum time between two attempts on one track.")
    max_attempts_per_track: int = Field(30, description="Attempts per track, including low-quality ones.")

    # Plate detection
    detector_conf: float = Field(0.25, description="Minimum plate box confidence.")
    aspect_min: float = Field(1.0, description="Minimum plate width / height (two-line plates are near 1.5).")
    aspect_max: float = Field(7.0, description="Maximum plate width / height (one-line plates are near 4.5).")
    crop_pad_frac: float = Field(0.05, description="Padding around the plate box.")

    # Quality gate
    min_plate_w_px: int = Field(60, description="Narrower plates are counted as low_quality and not OCR'd.")
    min_sharpness: float = Field(30.0, description="Minimum variance of the Laplacian.")

    # Preprocessing
    preprocess: list[str] = Field(default_factory=list, description="Any of: contrast, sharpen, upscale2x.")
    polarity_normalise: bool = Field(True, description="Invert light-on-dark plates (green EV plates).")
    two_line_aspect: float = Field(2.5, description="Below this width / height a plate is treated as two-line.")

    # OCR
    ocr_engine: str = Field("easyocr", description="Primary engine: easyocr, easyocr_whole, easyocr_direct or awiros.")
    ocr_fallbacks: list[str] = Field(default_factory=list, description="Engines tried when the primary fails.")
    easyocr_dir: str = Field("data/models/easyocr", description="Local EasyOCR weights.")
    awiros_python: str = Field("data/envs/paddle/Scripts/python.exe", description="Interpreter with PaddlePaddle.")
    awiros_dir: str = Field("data/models/awiros_anpr_ocr", description="Local Awiros model folder.")
    awiros_threads: int = Field(4, ge=1, description="CPU threads of the Awiros process (Paddle's own default is 1).")
    ocr_start_timeout_s: float = Field(120.0, description="Time allowed for an external engine to load.")
    ocr_read_timeout_s: float = Field(10.0, description="Time allowed for one external read.")

    # Normalise and repair
    formats: list[str] = Field(
        default_factory=lambda: [
            rf"(?:{_STATES})[0-9]{{2}}[A-Z]{{1,3}}[0-9]{{1,4}}",
            r"[0-9]{2}BH[0-9]{4}[A-Z]{1,2}",
        ],
        description="Accepted plate layouts (full match): state series and Bharat series.",
    )
    confirm_formats: list[str] = Field(
        default_factory=lambda: [
            rf"(?:{_STATES})[0-9]{{2}}[A-Z]{{1,3}}[0-9]{{4}}",
            r"[0-9]{2}BH[0-9]{4}[A-Z]{1,2}",
        ],
        description="A voted plate that fits none of these is shown but flagged as not readable (Step 12 gate).",
    )
    repair_max: int = Field(2, description="Maximum confusable characters swapped in one read.")
    repair_penalty: float = Field(0.1, description="Each swap multiplies confidence by 1 - this.")

    # Voting
    vote_min_reads: int = Field(2, description="Reads needed for a final plate.")
    single_read_min_conf: float = Field(0.85, description="A lone read needs this confidence.")
    partial_min_conf: float = Field(0.6, description="Positions below this become * in a partial pattern.")
    partial_min_known: int = Field(4, description="Known characters needed to show a partial pattern.")

    # Best crop score
    sharpness_ref: float = Field(200.0, description="Sharpness at which the score stops rising.")
    target_plate_w_px: int = Field(120, description="Plate width at which the score stops rising.")

    # Baseline evaluation only (scripts/plate_baseline.py)
    match_window_s: float = Field(1.5, description="A track matches a labelled pass within this time.")
    match_min_move_frac: float = Field(0.5, description="Tracks moving less than this many box diagonals are parked.")
    report_width_bins: list[int] = Field(
        default_factory=lambda: [60, 90, 120, 160], description="Plate-width bin edges (distance proxy)."
    )


def load_plate_settings() -> PlateSettings:
    """Validate the `plate` section of app.yaml."""
    from app.config import config

    return PlateSettings.model_validate(config.plate)
