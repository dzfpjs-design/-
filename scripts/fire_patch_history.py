"""Causal, camera-local residuals for small smoke targets in recorded video."""
from dataclasses import dataclass

import cv2
import numpy as np

from scripts.fire_native_windows import displacement, prepare

SIZE = (960, 640)
AGES = (60, 180, 300, 420, 540)
SLOP = 53


@dataclass(frozen=True)
class Frame:
    stamp: int
    image_id: str
    camera: str
    gray: np.ndarray


def decode(raw, row):
    original = cv2.imdecode(np.frombuffer(raw, np.uint8), cv2.IMREAD_COLOR | cv2.IMREAD_IGNORE_ORIENTATION)
    if original is None or list(original.shape[1::-1]) != row["size"]:
        raise ValueError("Invalid frame")
    return Frame(row["stamp"], row["watch"], row["group"], cv2.cvtColor(original, cv2.COLOR_BGR2GRAY))


def prior(current, history):
    """No reuse of a frame at several ages. Do not bridge a long observation gap."""
    seen = {current.image_id}
    refs = []
    last = current.stamp
    for item in reversed(history):
        if item.camera != current.camera or item.stamp >= last:
            raise ValueError("Invalid camera history")
        if last - item.stamp > 150 or item.gray.shape != current.gray.shape:
            break
        last = item.stamp
        if item.image_id not in seen:
            refs.append(item)
            seen.add(item.image_id)
    selected = []
    for age in AGES:
        options = [x for x in refs if abs(current.stamp - x.stamp - age) <= SLOP]
        if options:
            selected.append(min(options, key=lambda x: (abs(current.stamp - x.stamp - age), x.stamp)))
    return selected


def residual(current, aligned):
    """Measure a new local change relative to historical variability, without future pixels."""
    if len(aligned) < 3 or current.shape != SIZE[::-1] or any(x.shape != current.shape for x in aligned):
        raise ValueError("Invalid reference stack")
    # Trim the temporal extremes. No current-frame values enter the reference.
    stack = np.stack(aligned, axis=0).astype(np.float32)
    centre = (stack.sum(0) - stack.min(0) - stack.max(0)) / (len(stack) - 2)
    deviation = np.abs(stack - centre)
    noise = (deviation.sum(0) - deviation.max(0)) / (len(stack) - 1)
    noise = cv2.blur(noise, (5, 5))
    delta = current.astype(np.float32) - centre
    # Compensate gradual illumination changes; keep bounded signed, local deviations.
    smooth = cv2.resize(cv2.resize(delta, (12, 8), interpolation=cv2.INTER_AREA), SIZE,
                        interpolation=cv2.INTER_CUBIC)
    detail = cv2.absdiff(centre, cv2.blur(centre, (3, 3)))
    scale = 2.5 + noise + .45 * cv2.blur(detail, (5, 5))
    response = np.clip(np.arcsinh((delta - smooth) / scale) * 32 + 128, 0, 255)
    return np.stack([response, current, centre, noise], axis=2).round().astype(np.uint8)


def maps(current, history):
    refs = prior(current, history)
    if len(refs) < 3:
        return "history", [], None
    image = cv2.resize(current.gray, SIZE, interpolation=cv2.INTER_AREA)
    landmarks = prepare(current.gray)
    aligned, clocks = [], []
    for ref in refs:
        shift = displacement(current.gray, ref.gray, landmarks)
        if shift is None:
            continue
        dx, dy = shift * np.asarray(SIZE) / current.gray.shape[::-1]
        old = cv2.resize(ref.gray, SIZE, interpolation=cv2.INTER_AREA)
        aligned.append(cv2.warpAffine(old, np.float32([[1, 0, dx], [0, 1, dy]]), SIZE,
                                      dst=image.copy(), borderMode=cv2.BORDER_TRANSPARENT))
        clocks.append(ref.stamp)
    if len(aligned) < 3 or current.stamp - clocks[0] > 150:
        return "alignment", clocks, None
    return "ready", clocks, residual(image, aligned)
