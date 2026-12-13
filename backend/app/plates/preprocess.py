"""Image preparation between plate detection and OCR (docs/05 s3 points 3 and 4).

WHY: OCR engines expect dark text on a light background in one line; green EV plates and two-line motorcycle plates
break that. If a step hurts accuracy, remove it from `plate.preprocess` or set `plate.polarity_normalise: false`.
"""

import cv2
import numpy as np

_CENTRE_DIVISOR = 5  # trim 1/5 of each side so most of the plate frame and bodywork is left out
# Green in OpenCV HSV (hue 0-179): from yellow-green to teal, with enough saturation not to be grey or white.
_GREEN_LOW, _GREEN_HIGH = (35, 60, 30), (100, 255, 255)
_GREEN_MIN_SHARE = 0.4  # white characters cover part of the plate, so green never fills it


def _grey(image: np.ndarray) -> np.ndarray:
    return cv2.cvtColor(image, cv2.COLOR_BGR2GRAY) if image.ndim == 3 else image


def sharpness(image: np.ndarray) -> float:
    """Variance of the Laplacian; higher is sharper. Depends on image size, so compare like with like."""
    if image.size == 0:
        return 0.0
    return float(cv2.Laplacian(_grey(image), cv2.CV_64F).var())


def normalise_polarity(image: np.ndarray) -> np.ndarray:
    """Invert the image when the plate is a green EV plate, the common light-on-dark kind in India.

    White and yellow plates are dark on light. Brightness alone cannot tell the kinds apart: bodywork around a tilted
    plate and dense characters both make a normal plate look dark. Black rental plates are not recognised.
    """
    h, w = image.shape[:2]
    dy, dx = h // _CENTRE_DIVISOR, w // _CENTRE_DIVISOR
    centre = image[dy:h - dy, dx:w - dx]
    if image.ndim != 3 or centre.size == 0:
        return image
    green = cv2.inRange(cv2.cvtColor(centre, cv2.COLOR_BGR2HSV), np.array(_GREEN_LOW), np.array(_GREEN_HIGH))
    return cv2.bitwise_not(image) if (green > 0).mean() >= _GREEN_MIN_SHARE else image


def _contrast(image: np.ndarray) -> np.ndarray:
    lab = cv2.cvtColor(image, cv2.COLOR_BGR2LAB)
    lab[:, :, 0] = cv2.createCLAHE(clipLimit=2.0, tileGridSize=(4, 4)).apply(lab[:, :, 0])
    return cv2.cvtColor(lab, cv2.COLOR_LAB2BGR)


def _sharpen(image: np.ndarray) -> np.ndarray:
    return cv2.addWeighted(image, 1.5, cv2.GaussianBlur(image, (0, 0), 1.0), -0.5, 0)


def _upscale2x(image: np.ndarray) -> np.ndarray:
    return cv2.resize(image, None, fx=2, fy=2, interpolation=cv2.INTER_CUBIC)


_STEPS = {"contrast": _contrast, "sharpen": _sharpen, "upscale2x": _upscale2x}


def preprocess(image: np.ndarray, steps: list[str], polarity: bool) -> np.ndarray:
    """Apply polarity normalisation and then the named steps in order."""
    unknown = [s for s in steps if s not in _STEPS]
    if unknown:
        raise ValueError(f"Unknown plate.preprocess steps: {unknown}; known: {sorted(_STEPS)}")
    out = normalise_polarity(image) if polarity else image
    for step in steps:
        out = _STEPS[step](out)
    return out


def split_lines(image: np.ndarray, two_line_aspect: float) -> list[np.ndarray]:
    """Return [top, bottom] for a two-line plate, otherwise the image alone."""
    h, w = image.shape[:2]
    if h < 2 or w / h >= two_line_aspect:
        return [image]
    return [image[: h // 2], image[h // 2:]]
