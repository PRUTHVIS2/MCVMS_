"""Awiros ANPR OCR worker process, run by a separate Python that has PaddlePaddle.

WHY: PaddlePaddle and PyTorch each bring their own CUDA and numpy requirements, so Paddle stays out of the backend
environment. `app.plates.ocr.AwirosEngine` starts this file and talks to it over pipes. It must not import `app`.
If it fails to start, run it by hand with `--model-dir` and read stderr.

Millions of the published weights are denormal floats (below about 1e-38). They do not affect the result, but CPUs
compute with them many times slower, so single reads took 3 to 90 s. They are set to zero here. If reads ever become
slow or time out again, check this first.

Protocol: one JSON object per line. First the worker writes {"ready": true}. Request {"id": n, "png": base64}, reply
{"id": n, "text": str, "confs": [float]} or {"id": n, "error": str}.
"""

import argparse
import base64
import copy
import ctypes
import importlib.util
import json
import os
import sys
from pathlib import Path
from typing import Any

# Windows C runtime constants for _controlfp: treat denormal floats as zero.
_DN_FLUSH, _MCW_DN = 0x01000000, 0x03000000


def drop_denormals(weights: dict[str, Any], paddle: Any) -> dict[str, Any]:
    """Return the weights with float32 values too small for normal precision set to zero."""
    import numpy as np

    out = {}
    for name, tensor in weights.items():
        values = np.array(tensor)
        if values.dtype == np.float32:
            values[np.abs(values) < np.finfo(np.float32).tiny] = 0.0
            tensor = paddle.to_tensor(values)
        out[name] = tensor
    return out


def flush_denormals() -> None:
    """Also treat denormals that arise while computing as zero (this thread, Windows only)."""
    if os.name == "nt":
        ctypes.CDLL("ucrtbase")._controlfp(_DN_FLUSH, _MCW_DN)


def main() -> None:
    """Load the model, then answer requests until stdin closes."""
    parser = argparse.ArgumentParser()
    parser.add_argument("--model-dir", required=True)
    root = Path(parser.parse_args().model_dir).resolve()

    # Paddle prints to stdout, which would corrupt the protocol: keep the real stdout, send the rest to stderr.
    channel = os.fdopen(os.dup(1), "w", encoding="utf-8")
    os.dup2(2, 1)

    sys.path.insert(0, str(root / "PaddleOCR"))
    spec = importlib.util.spec_from_file_location("awiros_test", root / "test.py")
    awiros = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(awiros)

    import cv2
    import numpy as np
    import paddle
    from ppocr.modeling.architectures import build_model

    paddle.set_device("gpu" if paddle.is_compiled_with_cuda() else "cpu")
    model = build_model(copy.deepcopy(awiros.MODEL_CONFIG)["Architecture"])
    missing, unexpected = model.set_state_dict(
        drop_denormals(awiros.load_safetensors_to_paddle(paddle, str(root / "model.safetensors")), paddle)
    )
    if missing or unexpected:
        raise RuntimeError(f"Weights do not fit the model: missing={missing[:3]} unexpected={unexpected[:3]}")
    model.eval()
    flush_denormals()
    # CTC classes: blank, the dictionary lines, then space.
    charset = ["", *(root / "en_dict.txt").read_text(encoding="utf-8").splitlines(), " "]

    channel.write(json.dumps({"ready": True, "device": paddle.get_device()}) + "\n")
    channel.flush()
    for line in sys.stdin:
        request = json.loads(line)
        try:
            raw = np.frombuffer(base64.b64decode(request["png"]), np.uint8)
            batch = awiros.preprocess(cv2.imdecode(raw, cv2.IMREAD_COLOR), awiros.IMAGE_SHAPE)[None]
            with paddle.no_grad():
                out = model(paddle.to_tensor(batch.astype("float32")))
            out = out["ctc"] if isinstance(out, dict) else out[0] if isinstance(out, (list, tuple)) else out
            probs = out.numpy()[0]
            ids = probs.argmax(-1)
            text, confs = "", []
            for t, i in enumerate(ids):
                if i != 0 and (t == 0 or i != ids[t - 1]):  # CTC: drop blanks and repeats
                    text += charset[i]
                    confs.append(float(probs[t, i]))
            reply = {"id": request["id"], "text": text, "confs": confs}
        except Exception as e:  # noqa: BLE001 - one bad image must not stop the worker; the caller logs the message
            reply = {"id": request["id"], "error": f"{type(e).__name__}: {e}"}
        channel.write(json.dumps(reply) + "\n")
        channel.flush()


if __name__ == "__main__":
    main()
