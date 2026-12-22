"""Local same-photograph matching. No identity model or remote service."""

from dataclasses import dataclass
from math import hypot

import cv2
import numpy as np
from PIL import Image


Box = tuple[int, int, int, int]


_COARSE = 12
_PYRAMID_EDGE = 512
_VERIFY_EDGE = 896


@dataclass(frozen=True)
class Match:
    score: float
    box: Box | None
    method: str


def _resize(image: np.ndarray, width: int, height: int) -> np.ndarray:
    mode = cv2.INTER_AREA if image.shape[1] > width else cv2.INTER_LINEAR
    return cv2.resize(image, (width, height), interpolation=mode)


def _limited(image: Image.Image, limit: int) -> np.ndarray:
    if max(image.size) > limit:
        factor = limit / max(image.size)
        size = tuple(max(1, round(d * factor)) for d in image.size)
        image = image.resize(size, Image.Resampling.BOX, reducing_gap=2.0)
    if image.mode != "RGB":
        image = image.convert("RGB")
    return np.asarray(image)


def suggest_crop(image: Image.Image) -> Box | None:
    """Suggest one editable crop. The locator is never run on search results."""
    rgb = _limited(image, 480)
    h, w = rgb.shape[:2]
    minimum = max(28, min(h, w) // 12)
    if min(h, w) < minimum:
        return None
    try:
        if hasattr(cv2, "CascadeClassifier") and hasattr(cv2, "data"):
            path = cv2.data.haarcascades + "haarcascade_frontalface_default.xml"
            detector = cv2.CascadeClassifier(path)
            if detector.empty():
                return None
            gray = cv2.cvtColor(rgb, cv2.COLOR_RGB2GRAY)
            faces = detector.detectMultiScale(
                cv2.equalizeHist(gray), 1.1, 5, minSize=(minimum, minimum)
            )
        else:

            from skimage import data
            from skimage.feature import Cascade

            detector = Cascade(data.lbp_frontal_face_cascade_filename())
            found = detector.detect_multi_scale(
                rgb, scale_factor=1.1, step_ratio=1.1,
                min_size=(minimum, minimum), max_size=(h, w)
            )
            faces = [(f["c"], f["r"], f["width"], f["height"]) for f in found]
    except (ImportError, OSError, ValueError, cv2.error):
        return None

    def prominence(rect):
        x, y, width, height = rect
        distance = hypot((x + width / 2) / w - 0.5, (y + height / 2) / h - 0.5)
        return width * height / (1 + 3 * distance)

    if not len(faces):
        return None
    x, y, width, height = map(int, max(faces, key=prominence))
    pad = round(0.10 * width)
    return (
        round(max(0, x - pad) * image.width / w),
        round(max(0, y - pad) * image.height / h),
        round(min(w, x + width + pad) * image.width / w),
        round(min(h, y + height + pad) * image.height / h),
    )


class _Features:
    """Smooth out JPEG artifacts, then separate overall layout from details."""

    def __init__(self, rgb: np.ndarray):
        self.rgb = cv2.GaussianBlur(_resize(rgb, 48, 48).astype(np.float32), (5, 5), 1)
        gray = cv2.cvtColor(self.rgb, cv2.COLOR_RGB2GRAY)
        self.layout = gray - gray.mean()
        self.detail = gray - cv2.GaussianBlur(gray, (13, 13), 2.5)
        self.variance = float(np.mean(self.layout ** 2))
        self.energy = float(np.mean(self.detail ** 2))

    def similarity(self, other: "_Features") -> float:

        def agreement(a, b, energy, noise):
            return (2 * float(np.mean(a * b)) + noise) / (energy + noise)

        shape = agreement(self.layout, other.layout, self.variance + other.variance, 16)
        detail = agreement(self.detail, other.detail, self.energy + other.energy, 4)
        delta = float(np.mean(np.abs(self.rgb - other.rgb)))
        color = 1 / (1 + (delta / 32) ** 2)

        structure_weight = 0.80 * self.variance / (self.variance + 50)
        details_weight = 0.40 * self.energy / (self.energy + 5)
        structure = (1 - details_weight) * shape + details_weight * detail
        similarity = (1 - structure_weight) * color + structure_weight * structure
        return 100 * min(1.0, max(0.0, similarity))


class _Template:
    def __init__(self, rgb: np.ndarray, center: bool = False):
        h, w = rgb.shape[:2]
        self.center = center
        self.ref = _Features(rgb)
        gray = cv2.cvtColor(rgb, cv2.COLOR_RGB2GRAY)
        ratio = max(h, w)
        self.gray = _resize(gray, max(5, round(_COARSE * w / ratio)),
                            max(5, round(_COARSE * h / ratio)))
        self.fine = _resize(gray, max(10, round(44 * w / ratio)), max(10, round(44 * h / ratio)))

    def _refine(self, gray: np.ndarray, box: Box) -> Box:
        """Correct for small offsets and scale differences between levels."""
        h, w = gray.shape
        x1, y1, x2, y2 = box
        bw, bh = x2 - x1, y2 - y1
        left, top = max(0, x1 - bw // 6), max(0, y1 - bh // 6)
        right, bottom = min(w, x2 + bw // 6), min(h, y2 + bh // 6)
        patch = gray[top:bottom, left:right]
        th, tw = self.fine.shape
        best = -1
        for scale in (0.94, 1, 1.06):
            pw = round((right - left) * tw / (bw * scale))
            ph = round((bottom - top) * th / (bh * scale))
            if pw < tw or ph < th:
                continue
            response = cv2.matchTemplate(_resize(patch, pw, ph), self.fine, cv2.TM_CCOEFF_NORMED)
            _, peak, _, (x, y) = cv2.minMaxLoc(response)
            if peak > best:
                dx, dy = (right - left) / pw, (bottom - top) / ph
                box = (left + round(x * dx), top + round(y * dy),
                       left + round((x + tw) * dx), top + round((y + th) * dy))
                best = peak
        return box

    def locate(self, levels: list[np.ndarray], rgb: np.ndarray,
               gray: np.ndarray, native: tuple[int, int]) -> Match:
        th, tw = self.gray.shape
        h, w = rgb.shape[:2]
        peaks = []
        for level in levels:
            lh, lw = level.shape
            if lh < th or lw < tw:
                break
            response = cv2.matchTemplate(level, self.gray, cv2.TM_CCOEFF_NORMED)
            _, peak, _, (x, y) = cv2.minMaxLoc(response)
            box = (round(x * w / lw), round(y * h / lh),
                   round((x + tw) * w / lw), round((y + th) * h / lh))
            peaks.append((peak, box))

        best = Match(0, None, "Full image")
        for _, box in sorted(peaks, reverse=True)[:3]:
            x1, y1, x2, y2 = self._refine(gray, box)
            score = self.ref.similarity(_Features(rgb[y1:y2, x1:x2]))

            if self.center:
                score *= 0.95
            if score > best.score:
                region = (round(x1 * native[0] / w), round(y1 * native[1] / h),
                          round(x2 * native[0] / w), round(y2 * native[1] / h))
                best = Match(score, region, "Center detail" if self.center else "Detail")
        return best


class Matcher:
    """Rank possible copies by visual resemblance. Scores are not probabilities."""

    def __init__(self, reference: Image.Image):
        rgb = _limited(reference, _VERIFY_EDGE)
        self.whole = _Template(rgb)
        self.templates = []
        if self.whole.ref.variance >= 25:
            self.templates.append(self.whole)
        h, w = rgb.shape[:2]
        if min(h, w) >= 48:

            x, y = round(w * 0.22), round(h * 0.22)
            center = _Template(rgb[y:h-y, x:w-x], center=True)
            if center.ref.variance >= 64:
                self.templates.append(center)

    def compare(self, candidate: Image.Image) -> Match:
        rgb = _limited(candidate, _VERIFY_EDGE)
        score = self.whole.ref.similarity(_Features(rgb))
        best = Match(score, None, "Full image")
        if score >= 98 or not self.templates:
            return best

        gray = cv2.cvtColor(rgb, cv2.COLOR_RGB2GRAY)
        h, w = gray.shape

        scale = min(1.0, _PYRAMID_EDGE / max(w, h))
        levels = []
        base = gray
        while round(max(w, h) * scale) >= _COARSE and round(min(w, h) * scale) >= 5:
            if round(w * scale) < base.shape[1] * 0.6:
                base = cv2.resize(base, None, fx=0.5, fy=0.5, interpolation=cv2.INTER_AREA)
            levels.append(cv2.resize(base, (round(w * scale), round(h * scale))))
            scale /= 1.17
        for template in self.templates:
            match = template.locate(levels, rgb, gray, candidate.size)
            if match.score > best.score:
                best = match
        return best
