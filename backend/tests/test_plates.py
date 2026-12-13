"""Step 12: plate normalisation, voting, preprocessing, engines and the baseline on a tiny synthetic set."""

import csv
import json
import sys
from itertools import pairwise
from pathlib import Path

import cv2
import numpy as np
import pytest
from pydantic import ValidationError

from app.core.types import Detection
from app.plates import baseline
from app.plates.batch import VehicleTrack, collect_tracks
from app.plates.detect import PlateBox, best_box, repo_path
from app.plates.metrics import PassResult, char_accuracy, levenshtein, mcnemar_exact, summarise, wilson
from app.plates.normalise import NormalisedRead, normalise_read
from app.plates.ocr import AwirosEngine, OcrChain, OcrError, create_engine, reading_order
from app.plates.preprocess import normalise_polarity, preprocess, sharpness, split_lines
from app.plates.settings import PlateSettings, load_plate_settings
from app.plates.voting import crop_score, vote
from app.tools.plate_probe import qualifying_share, width_histogram

CFG = PlateSettings()


def norm(text: str, conf: float = 0.9) -> NormalisedRead:
    return normalise_read(text, [conf] * len(text), CFG.formats, CFG.repair_max)


# --- settings ---------------------------------------------------------------------------------------------------

def test_settings_from_config_and_unknown_key():
    assert isinstance(load_plate_settings(), PlateSettings)
    with pytest.raises(ValidationError):
        PlateSettings(min_plate_width=60)


# --- normalise and repair ---------------------------------------------------------------------------------------

@pytest.mark.parametrize(("raw", "text", "repairs"), [
    ("KA05AB1234", "KA05AB1234", 0),
    ("ka 05-ab 1234", "KA05AB1234", 0),
    ("KA05A81234", "KA05AB1234", 1),
    ("KAO5AB1234", "KA05AB1234", 1),
    ("KAOSAB1234", "KA05AB1234", 2),
    ("KA05AB12I4", "KA05AB1214", 1),
    ("KA05AB1Z34", "KA05AB1234", 1),
    ("KA05AB123G", "KA05AB1236", 1),
    ("KA11D1442", "KA11D1442", 0),
    ("KA05M1", "KA05M1", 0),
    ("22BH1234AA", "22BH1234AA", 0),
    ("228H1234AA", "22BH1234AA", 1),
    ("22BH1234A", "22BH1234A", 0),
    # A surplus digit can be "repaired" into a series letter: a known risk of the I/1 swap in docs/05 s3.
    ("KA05AB12345", "KA05ABI2345", 1),
])
def test_normalise_valid(raw, text, repairs):
    read = norm(raw)
    assert (read.text, read.valid, read.repairs) == (text, True, repairs)
    assert len(read.confs) == len(text)


@pytest.mark.parametrize("raw", ["", "SCHOOL", "KA05AB34567", "KAOSA8I234", "XX05AB1234", "05AB1234"])
def test_normalise_invalid_is_left_unchanged(raw):
    read = norm(raw)
    assert (read.text, read.valid, read.repairs) == (raw, False, 0)


def test_normalise_keeps_confidences_aligned():
    read = normalise_read("KA-05 M1", [.1, .2, 0, .3, .4, 0, .5, .6], CFG.formats, CFG.repair_max)
    assert read.confs == (.1, .2, .3, .4, .5, .6)
    with pytest.raises(ValueError):
        normalise_read("KA", [0.5], CFG.formats, CFG.repair_max)


# --- voting -----------------------------------------------------------------------------------------------------

def test_vote_majority_outvotes_one_wrong_character():
    reads = [norm("KA05AB1234"), norm("KA05AB1234"), norm("KA05AB1284")]
    result = vote(reads, CFG)
    assert (result.plate, result.reason, result.n_reads) == ("KA05AB1234", "ok", 3)
    assert vote(reads[::-1], CFG) == result


def test_vote_is_weighted_by_confidence():
    assert vote([norm("KA05AB1234", 0.95), norm("KA05AB1284", 0.3), norm("KA05AB1284", 0.3)], CFG).plate == "KA05AB1234"


def test_vote_picks_length_with_most_weight():
    reads = [norm("KA05AB123"), norm("KA05AB1234"), norm("KA05AB1234")]
    result = vote(reads, CFG)
    assert (result.plate, result.n_reads) == ("KA05AB1234", 2)


def test_vote_single_read_rule():
    assert vote([norm("KA05AB1234", 0.85)], CFG).plate == "KA05AB1234"
    weak = vote([norm("KA05AB1234", 0.84)], CFG)
    assert (weak.plate, weak.reason, weak.partial) == (None, "too_few_reads", "KA05AB1234")
    # The repair penalty pushes a confident but repaired lone read below the limit.
    assert vote([norm("KA05A81234", 0.9)], CFG).plate is None


def test_vote_partial_pattern():
    confs = [0.9] * 4 + [0.2] * 2 + [0.9] * 4
    read = normalise_read("KA05XY3476", confs, CFG.formats, CFG.repair_max)
    assert vote([read], CFG).partial == "KA05**3476"
    assert vote([norm("KA05AB1234", 0.3)], CFG).partial is None


def test_vote_withholds_text_that_is_not_a_plate():
    result = vote([norm("SCHOOL"), norm("SCHOOL")], CFG)
    assert (result.plate, result.reason) == (None, "invalid_format")


def test_vote_without_reads():
    assert vote([], CFG).reason == vote([norm("")], CFG).reason == "no_reads"


def test_crop_score_prefers_sharp_wide_confident():
    best = crop_score(0.9, CFG.sharpness_ref, CFG.target_plate_w_px, CFG)
    assert best == pytest.approx(0.9)
    assert crop_score(0.9, CFG.sharpness_ref * 5, CFG.target_plate_w_px * 5, CFG) == pytest.approx(best)
    assert crop_score(0.9, CFG.sharpness_ref / 2, CFG.target_plate_w_px / 2, CFG) == pytest.approx(best / 4)


# --- preprocessing and detection --------------------------------------------------------------------------------

def plate_image(text: str = "KA05AB1234") -> np.ndarray:
    image = np.full((50, 220, 3), 255, np.uint8)
    cv2.putText(image, text, (8, 35), cv2.FONT_HERSHEY_SIMPLEX, 1.0, (0, 0, 0), 2)
    return image


def test_polarity_inverts_green_plates_only():
    assert np.array_equal(normalise_polarity(plate_image()), plate_image())
    green = np.where(plate_image() == 0, 255, np.array([90, 140, 20])).astype(np.uint8)
    assert np.array_equal(normalise_polarity(green), 255 - green)
    yellow = np.where(plate_image() == 0, 0, np.array([40, 190, 220])).astype(np.uint8)
    assert np.array_equal(normalise_polarity(yellow), yellow)
    # A tilted light plate on a dark car: its box is mostly bodywork, but the plate itself is already dark on light.
    matrix = cv2.getRotationMatrix2D((110, 60), 15, 1.0)
    matrix[:, 2] += (10, 35)
    tilted = cv2.warpAffine(plate_image(), matrix, (240, 130), borderValue=(30, 25, 25))
    assert np.array_equal(normalise_polarity(tilted), tilted)
    flat = np.zeros((20, 40, 3), np.uint8)
    assert np.array_equal(normalise_polarity(flat), flat)


def test_preprocess_steps():
    assert preprocess(plate_image(), ["contrast", "sharpen", "upscale2x"], True).shape == (100, 440, 3)
    with pytest.raises(ValueError):
        preprocess(plate_image(), ["blur"], True)


def test_split_lines_and_sharpness():
    assert len(split_lines(np.zeros((50, 220, 3)), CFG.two_line_aspect)) == 1
    top, bottom = split_lines(np.zeros((61, 100, 3)), CFG.two_line_aspect)
    assert (top.shape[0], bottom.shape[0]) == (30, 31)
    blurred = cv2.GaussianBlur(plate_image(), (0, 0), 4)
    assert sharpness(plate_image()) > sharpness(blurred)
    assert sharpness(np.array([])) == 0.0


def test_best_box_applies_limits():
    good, tall = PlateBox((0, 0, 100, 25), 0.5), PlateBox((0, 0, 10, 50), 0.9)
    assert best_box([tall, good, PlateBox((0, 0, 90, 25), 0.4)], CFG) == good
    assert best_box([tall, PlateBox((0, 0, 100, 25), 0.1)], CFG) is None


# --- engines ----------------------------------------------------------------------------------------------------

class FakeEngine:
    name = "fake"
    device = "cpu"

    def __init__(self, text: str = "", fail: bool = False) -> None:
        self.text, self.fail, self.calls, self.closed = text, fail, 0, False

    def read(self, image):
        self.calls += 1
        if self.fail:
            raise OcrError("broken")
        return self.text, [0.9] * len(self.text)

    def close(self):
        self.closed = True


def test_chain_skips_a_failed_engine_and_logs_once(caplog):
    bad, good = FakeEngine(fail=True), FakeEngine("KA05AB1234")
    chain = OcrChain([bad, good])
    for _ in range(3):
        assert chain.read(plate_image())[0] == "KA05AB1234"
    assert (bad.calls, bad.closed, len(caplog.records)) == (1, True, 1)
    assert "KA05AB1234" not in caplog.text
    with pytest.raises(OcrError):
        OcrChain([FakeEngine(fail=True)]).read(plate_image())


def test_reading_order_handles_rows_and_tilt():
    def piece(text, x, y):
        return [(x, y), (x + 40, y), (x + 40, y + 20), (x, y + 20)], text, 0.9

    two_rows = [piece("9681", 30, 30), piece("HJ", 50, 2), piece("KA02", 0, 4)]
    assert [p[1] for p in reading_order(two_rows)] == ["KA02", "HJ", "9681"]
    tilted = [piece("5834", 60, 0), piece("KA41ME", 0, 8)]
    assert [p[1] for p in reading_order(tilted)] == ["KA41ME", "5834"]


def test_unknown_or_missing_engine():
    with pytest.raises(OcrError):
        create_engine("tesseract", CFG)
    with pytest.raises(OcrError):
        AwirosEngine(CFG.model_copy(update={"awiros_dir": "data/does_not_exist"}))


def test_external_engine_that_never_answers_times_out(tmp_path, monkeypatch):
    (tmp_path / "model.safetensors").touch()
    monkeypatch.setattr("app.plates.ocr.WORKER", tmp_path / "worker.py")
    (tmp_path / "worker.py").write_text("import time; time.sleep(60)")
    settings = CFG.model_copy(
        update={"awiros_python": sys.executable, "awiros_dir": str(tmp_path), "ocr_start_timeout_s": 0.5}
    )
    with pytest.raises(OcrError, match="did not answer"):
        AwirosEngine(settings)


@pytest.mark.gpu
def test_easyocr_reads_a_clean_plate():
    if not (repo_path(CFG.easyocr_dir) / "english_g2.pth").is_file():
        pytest.skip("EasyOCR weights not in data/models/easyocr")
    engine = create_engine("easyocr", CFG)
    text, confs = engine.read(plate_image())
    assert len(text) == len(confs) > 0


@pytest.mark.integration
def test_awiros_matches_the_authors_published_sample():
    sample = repo_path(CFG.awiros_dir) / "samples/10_20_68f0b5ea88aefc002f543e60_awi_1.jpg"
    if not sample.is_file() or not repo_path(CFG.awiros_python).is_file():
        pytest.skip("Awiros model or its Paddle environment is not installed")
    engine = create_engine("awiros", CFG)
    try:
        text, confs = engine.read(cv2.imread(str(sample)))
    finally:
        engine.close()
    assert text == "HR35M2576"  # from sample_results.json in the model repository
    assert len(confs) == len(text)


# --- metrics ----------------------------------------------------------------------------------------------------

def test_metrics():
    assert (levenshtein("KA05", "KA05"), levenshtein("KA05", "KA5"), levenshtein("", "AB")) == (0, 1, 2)
    assert char_accuracy("KA05AB1234", "KA05AB1284") == pytest.approx(0.9)
    s = summarise([PassResult("A", "A"), PassResult("AB", "AC"), PassResult("A", None), PassResult(None, "X")])
    assert (s["passes"], s["exact"], s["wrong"], s["unreadable"]) == (3, 1, 1, 1)
    assert s["exact_rate"] + s["wrong_rate"] + s["unreadable_rate"] == pytest.approx(1)
    assert (s["char_accuracy"], s["precision"]) == (pytest.approx(0.75), 0.5)
    assert summarise([])["exact_rate"] is None
    low, high = wilson(5, 10)
    assert (low, high) == (pytest.approx(0.2366, abs=1e-3), pytest.approx(0.7634, abs=1e-3))
    assert mcnemar_exact(0, 0) == 1.0
    assert mcnemar_exact(0, 6) == pytest.approx(2 / 64)


# --- batch pipeline and report ----------------------------------------------------------------------------------

def make_track(track_id: int, cls: str, boxes: list[tuple]) -> VehicleTrack:
    track = VehicleTrack(track_id, path=[(float(i), b) for i, b in enumerate(boxes)])
    track.classes[cls] = len(boxes)
    return track


def test_match_track_uses_time_kind_and_movement():
    parked = make_track(1, "car", [(0, 0, 500, 500)] * 5)
    car = make_track(2, "truck", [(i * 200, 0, i * 200 + 300, 200) for i in range(5)])
    far = make_track(3, "car", [(i * 50, 0, i * 50 + 30, 20) for i in range(5)])
    bike = make_track(4, "two_wheeler", [(i * 100, 0, i * 100 + 80, 100) for i in range(5)])
    tracks = [parked, car, far, bike]
    assert baseline.match_track(tracks, 2.2, "car", CFG) is car
    assert baseline.match_track(tracks, 2.2, "two_wheeler", CFG) is bike
    assert baseline.match_track(tracks, 20.0, "car", CFG) is None
    assert baseline.match_track([parked], 2.0, "car", CFG) is None


def test_width_bins():
    edges = [60, 90, 120]
    assert [baseline.width_bin(w, edges) for w in (None, 59, 60, 119.9, 120)] == [
        "no plate found", "<60 px", "60-89 px", "90-119 px", ">=120 px"
    ]
    assert width_histogram([10, 60, 89.5, 300], edges) == [("<60", 1), ("60-89", 2), ("90-119", 0), (">=120", 1)]


VEHICLE_COLOUR = (200, 80, 80)


class ColourBoxDetector:
    """Finds the drawn vehicle by its colour."""

    def detect(self, frame):
        mask = cv2.inRange(frame, np.array([170, 50, 50]), np.array([230, 110, 110]))
        x, y, w, h = cv2.boundingRect(mask)
        return [Detection("car", 0.9, (float(x), float(y), float(x + w), float(y + h)))] if w > 50 else []


class WhitePlateFinder:
    """Finds the drawn white plate."""

    def detect(self, crop):
        x, y, w, h = cv2.boundingRect(cv2.inRange(crop, np.array([235] * 3), np.array([255] * 3)))
        return PlateBox((x, y, x + w, y + h), 0.9) if w > 20 else None


def write_clip(path: Path, plate: np.ndarray | None) -> None:
    writer = cv2.VideoWriter(str(path), cv2.VideoWriter_fourcc(*"mp4v"), 25, (960, 540))
    assert writer.isOpened()
    for i in range(50):
        frame = np.full((540, 960, 3), 60, np.uint8)
        x = 20 + i * 10
        frame[150:450, x:x + 360] = VEHICLE_COLOUR
        if plate is not None:
            h, w = plate.shape[:2]
            frame[350:350 + h, x + 60:x + 60 + w] = plate
        writer.write(frame)
    writer.release()


def test_baseline_on_tiny_synthetic_set(tmp_path):
    write_clip(tmp_path / "good.mp4", plate_image())
    write_clip(tmp_path / "small.mp4", cv2.resize(plate_image(), (44, 12)))
    write_clip(tmp_path / "bare.mp4", None)
    fields = ["clip", "camera", "pass_no", "approx_time_s", "true_plate", "plate_readable", "category", "view", "light"]
    with open(tmp_path / "truth.csv", "w", newline="", encoding="utf-8") as f:
        out = csv.writer(f)
        out.writerow(fields)
        out.writerow(["good.mp4", "camA", 1, 1.0, "KA05AB1234", "yes", "car", "front", "day"])
        out.writerow(["small.mp4", "camA", 2, 1.0, "KA05AB1234", "yes", "car", "front", "night"])
        out.writerow(["bare.mp4", "camA", 3, 1.0, "KA05AB1234", "yes", "car", "front", "day"])
        out.writerow(["good.mp4", "camA", 4, 1.0, "", "no", "two_wheeler", "front", "day"])
        out.writerow(["good.mp4", "camA", 5, 1.0, "", "no", "car", "front", "day"])

    passes = baseline.load_passes(tmp_path / "truth.csv")
    work = tmp_path / "work"
    baseline.collect(passes, lambda n: tmp_path / n, ColourBoxDetector(), WhitePlateFinder(), CFG, work)
    reloaded, settings = baseline.load_manifest(work)
    assert (reloaded, settings) == (passes, CFG.model_dump())

    right, wrong = FakeEngine("KA05AB1234"), FakeEngine("KA05AB1284")
    right.name, wrong.name = "right", "wrong"
    rows = {e.name: baseline.evaluate(reloaded, e, CFG, work) for e in (right, wrong)}
    assert [r["reason"] for r in rows["right"]] == ["ok", "low_quality", "no_plate_box", "no_track", "ok"]

    report = baseline.analyse(reloaded, rows, CFG)
    a, b = report["engines"]["right"], report["engines"]["wrong"]
    assert [a["overall"][k] for k in ("passes", "exact", "wrong", "unreadable")] == [3, 1, 0, 2]
    assert [b["overall"][k] for k in ("passes", "exact", "wrong", "unreadable")] == [3, 0, 1, 2]
    assert a["breakdowns"]["light"]["night"]["unreadable"] == 1
    assert a["human_unreadable"] == {"passes": 2, "plate_shown": 1}
    assert report["comparisons"][0]["only_a_exact"] == 1

    report = {"date": "2026-01-01", "command": "test", "devices": {"right": "cpu", "wrong": "cpu"}, **report}
    baseline.write_report(report, tmp_path / "out")
    assert {p.name for p in (tmp_path / "out").iterdir()} == {"baseline.json", "report.md", "outcomes.png"}
    # The report folder is committed to git, so no plate text may reach it.
    for name in ("baseline.json", "report.md"):
        assert "KA05AB12" not in (tmp_path / "out" / name).read_text(encoding="utf-8")
    assert json.loads((tmp_path / "out/baseline.json").read_text(encoding="utf-8"))["readable_passes"] == 3


def test_attempts_respect_interval_and_limit(tmp_path):
    write_clip(tmp_path / "good.mp4", plate_image())
    settings = CFG.model_copy(update={"max_attempts_per_track": 3})
    tracks = collect_tracks(str(tmp_path / "good.mp4"), ColourBoxDetector(), WhitePlateFinder(), settings)
    assert len(tracks) == 1
    times = [a.t_s for a in tracks[0].attempts]
    assert len(times) == 3
    assert all(b - a >= settings.min_attempt_interval_s for a, b in pairwise(times))
    assert qualifying_share(tracks) == 1.0
    assert qualifying_share([]) is None
