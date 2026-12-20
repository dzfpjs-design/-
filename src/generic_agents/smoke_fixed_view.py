"""Offline fixed-camera evidence for smoke review. No device or dispatch actions.

The caller supplies authorized, decoded BGR frames and a local detector with
the same letterboxing as full-frame inference. Crop results can only request
review. They never replace a primary detection or raise its score.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import timezone
from hashlib import sha256
from typing import Callable, Iterable

import cv2
import numpy as np

from .smoke_sequence import Box, SmokeFrame, _aligned, _box, _unit
from .smoke_triage import SmokeTriage, triage_smoke


@dataclass(frozen=True, slots=True, eq=False)
class CameraView:
    observation: SmokeFrame
    shape: tuple[int, int]
    pixels_sha256: bytes
    points: np.ndarray
    descriptors: np.ndarray | None
    details: tuple[tuple[float, Box], ...]


def _crops(width, height):
    # Overlap across internal seams, including at odd image sizes.
    w, h = (width + 1) // 2, (3 * height + 4) // 5
    for x in (0, (width - w) // 2, width - w):
        for y in (0, height - h):
            yield x, y, w, h


def _scene_digest(image: np.ndarray, grey: np.ndarray) -> bytes:
    """Count a fixed view once when only its black recorder strip is refreshed.

    Compare the scene exactly. Require a full-width dark band, a distinct upper
    edge, separated bright glyphs and empty margins within that band. Keep the
    full image for ordinary captions, dark landscapes and uncertain boundaries.
    This key is never used as the evidence hash or as the detector input.
    """
    height, width = grey.shape
    if height >= 360 and width >= 480:
        footer = grey[-(height // 25):]
        dark = np.count_nonzero(footer < 40, axis=1) >= width * .70
        transitions = np.flatnonzero(~dark)
        if transitions.size:
            top = int(transitions[-1]) + 1
            band = footer[top:]
            if (10 <= len(band) <= height // 30 and
                    np.count_nonzero(footer[top - 1] >= 40) >= width * .65):
                ink = band > 170
                strokes = np.any(ink, axis=0)
                runs = np.count_nonzero(strokes[1:] & ~strokes[:-1])
                if (runs >= 8 and .01 <= ink.mean() <= .24
                        and not np.any(ink[0]) and ink[-1].mean() < .01):
                    # Include the JPEG block touching the strip in the margin.
                    # At least 96% of all rows must match byte for byte.
                    edge = height - len(band)
                    cut = max(height - len(footer), ((edge - 1) // 16) * 16 - 1)
                    stamp = sha256(f'footer/{width}/{height}/{edge}/{cut}/'.encode())
                    stamp.update(np.ascontiguousarray(image[:cut]))
                    # Preserve movement beside the caption right up to the band.
                    # Only blocks under the glyphs can carry their encoding bleed.
                    groups = np.flatnonzero(strokes) // 32
                    occupied = np.zeros((width + 31) // 32, dtype=bool)
                    occupied[groups] = True
                    keep = ~np.repeat(occupied, 32)[:width]
                    stamp.update(occupied.tobytes())
                    stamp.update(np.ascontiguousarray(image[cut:edge, keep]))
                    return stamp.digest()
    return sha256(np.ascontiguousarray(image)).digest()


def landmarks(image: np.ndarray):
    """Compute scene features without reading detector results or camera history."""
    if (not isinstance(image, np.ndarray) or image.dtype != np.uint8 or image.ndim != 3
            or image.shape[2] != 3 or min(image.shape[:2]) < 128
            or max(image.shape[:2]) > 8192 or image.size > 3 * 24_000_000):
        raise ValueError('Expected a bounded BGR image')
    height, width = image.shape[:2]
    grey = cv2.cvtColor(image, cv2.COLOR_BGR2GRAY)
    small = cv2.resize(grey, (640, 360), interpolation=cv2.INTER_AREA)
    # Exclude timestamp overlays at the edges. Compare background points
    # distributed across the scene, not just the two predicted plume boxes.
    keypoints, desc = cv2.ORB_create(nfeatures=500, fastThreshold=8).detectAndCompute(
        small[25:335, 30:610], None)
    points = np.asarray([p.pt for p in keypoints], dtype=np.float32).reshape(-1, 2)
    return dict(shape=(height, width), pixels_sha256=_scene_digest(image, grey),
                points=points, descriptors=desc)


def camera_view(observation: SmokeFrame, image: np.ndarray, *,
                detector: Callable[[np.ndarray], tuple[float, Box]] | None = None) -> CameraView:
    """Use validated pixels from the exact frame used for the signed observation."""
    features = landmarks(image)
    height, width = features['shape']
    detections = []
    if detector is not None:
        for x, y, w, h in _crops(width, height):
            score, box = detector(image[y:y+h, x:x+w].copy())
            if not _unit(score):
                raise ValueError('Invalid crop score')
            if score < 0.5:
                continue
            valid = _box(box)
            if valid is None:
                raise ValueError('Invalid crop coordinates')
            left, top, right, bottom = valid
            mapped = ((x + left*w)/width, (y + top*h)/height,
                      (x + right*w)/width, (y + bottom*h)/height)
            if (mapped[2] - mapped[0]) * (mapped[3] - mapped[1]) <= 0.06:
                detections.append((score, mapped))
    return CameraView(observation, **features, details=tuple(sorted(detections, reverse=True)))


def same_background(a: CameraView, b: CameraView) -> bool:
    if a.shape != b.shape or a.descriptors is None or b.descriptors is None:
        return False
    matcher = cv2.BFMatcher(cv2.NORM_HAMMING, crossCheck=True)
    strong = close = 0
    regions = set()
    for match in matcher.match(a.descriptors, b.descriptors):
        if match.distance > 40:
            continue
        strong += 1
        xy = a.points[match.queryIdx]
        diff = xy - b.points[match.trainIdx]
        if diff @ diff <= 25:
            close += 1
            regions.add((int(xy[0]) // 145, int(xy[1]) // 103))
    return close >= 16 and close >= 0.7 * strong and len(regions) >= 3


def comparable_views(current: CameraView, history: Iterable[CameraView]) -> tuple[CameraView, ...]:
    """Choose unique past frames only. Caller keeps a bounded, per-feed history."""
    frame = current.observation
    if not frame.view_id.strip():
        return ()
    eligible = []
    ids, times = set(), set()
    duplicate_ids, duplicate_times = set(), set()
    for prior in history:
        prev = prior.observation
        if ((prev.scope_id, prev.source_id, prev.view_id) !=
                (frame.scope_id, frame.source_id, frame.view_id)):
            continue
        age = (frame.captured_at.astimezone(timezone.utc) -
               prev.captured_at.astimezone(timezone.utc)).total_seconds()
        if age < 0 or age > 180:
            continue
        if prev.frame_id == frame.frame_id or prior.pixels_sha256 == current.pixels_sha256 or age == 0:
            return ()
        if prev.frame_id in ids:
            duplicate_ids.add(prev.frame_id)
        if age in times:
            duplicate_times.add(age)
        ids.add(prev.frame_id)
        times.add(age)
        if age >= 2:
            eligible.append((age, prior))
    return tuple(p for age, p in sorted(eligible, key=lambda item: item[0])
                 if age not in duplicate_times and p.observation.frame_id not in duplicate_ids
                 and same_background(current, p))


@dataclass(frozen=True, slots=True)
class DetailLead:
    evidence_ids: tuple[str, str]
    box: Box
    score: float


def detail_lead(current: CameraView, history: Iterable[CameraView]) -> DetailLead | None:
    """Require two different images, never two overlapping crops in the same frame."""
    if not current.details:
        return None
    return _detail(current, comparable_views(current, history))


def _detail(current, earlier):
    for score, box in current.details:
        for prior in earlier:
            if any(_aligned(box, other, 0.25) for _, other in prior.details):
                return DetailLead((prior.observation.frame_id, current.observation.frame_id), box, score)
    return None


@dataclass(frozen=True, slots=True)
class CameraAssessment:
    triage: SmokeTriage
    detail: DetailLead | None
    check_extent: bool
    instruction: str


def check_extent(frame: SmokeFrame) -> bool:
    """Exploratory review tag, not a classification of smoke or weather."""
    if frame.box is None:
        return False
    left, top, right, bottom = frame.box
    return (right - left) * (bottom - top) >= .25


def assess_view(current: CameraView, history: Iterable[CameraView] = (), *,
                threshold: float = .50) -> CameraAssessment:
    """Run after the independent immediate alert; never wait on crops to notify."""
    frame = current.observation
    earlier = comparable_views(current, history)
    triage = triage_smoke(frame, (v.observation for v in earlier), threshold=threshold)
    detail = _detail(current, earlier)
    broad = triage.alarm and check_extent(frame)
    instruction = triage.reason
    if broad:
        instruction = '疑似烟雾范围较大，请立即核实，并调取其他机位和气象观测。'
    elif not triage.alarm and not triage.needs_followup and detail:
        instruction = '连续画面的同一区域有小范围疑点，请放大核查。'
    return CameraAssessment(triage, detail, broad, instruction)
