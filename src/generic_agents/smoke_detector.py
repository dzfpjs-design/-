"""CPU smoke detection for an authorized stream in a dedicated vision worker.

The original primary score is always the only source of single-frame alarms.
Other scores and prior images may request review, never clear an alarm. The
caller must change scope_id with the release, object or authorization, and
view_id with the camera pose. Pass an empty view_id for a moving camera.
"""
from __future__ import annotations

from collections import OrderedDict, deque
from datetime import datetime, timezone
from hashlib import sha256
from io import BytesIO
import os
from pathlib import Path
from threading import Lock

from .smoke_sequence import Box, SmokeFrame, _aligned, _box, _unit
from .smoke_triage import triage_smoke


def _broad(box: Box | None) -> bool:
    # Large boxes alone cannot distinguish a smoke plume from a cloud bank.
    return bool(box and (box[2] - box[0]) * (box[3] - box[1]) >= .15)


def _secondary_candidate(frame: SmokeFrame, threshold: float) -> bool:
    return (frame.second_score is not None and frame.second_score >= max(.5, threshold)
            and frame.second_box is not None and not _broad(frame.second_box))


def _judge(frame: SmokeFrame, previous: tuple[SmokeFrame, ...], threshold: float) -> dict:
    """Only consume prior, registered, nonduplicate frames from comparable_views."""
    triage = triage_smoke(frame, previous, threshold=threshold)
    box, count, reason = frame.box, 1, triage.reason
    if triage.alarm:
        category = 'alert'
        if _broad(box):
            category = 'broad'
            reason = '疑似烟雾覆盖范围较大，云雾也可能造成干扰，请立即调看其他机位核实。'
    elif triage.needs_followup:
        category, count = 'persistent', 2
        if _broad(box):
            category = 'broad'
            reason = '大范围疑点仍在，可能受云雾干扰，请用其他机位复核。'
    elif _secondary_candidate(frame, threshold) and any(
        _secondary_candidate(prior, threshold)
        and _aligned(frame.second_box, prior.second_box, .40)
        and not _aligned(frame.second_box, prior.second_box, .90)
        for prior in previous
    ):
        # Auxiliary-only repeats can come from stationary scenery. Retain
        # their location for a new capture without opening a smoke review.
        category, box, count = 'weak', frame.second_box, 2
        reason = '连续画面在同一位置出现疑点，请放大补拍。'
    else:
        category = 'weak' if frame.score >= .2 or (frame.second_score or 0) >= .5 else 'insufficient'
    follow_up = triage.alarm or triage.needs_followup
    return {
        'smoke_probability': frame.score, 'secondary_score': frame.second_score,
        'box': list(frame.box) if frame.box else None,
        'secondary_box': list(frame.second_box) if frame.second_box else None,
        'follow_up_box': list(box) if follow_up and box else None,
        'alarm': triage.alarm, 'follow_up': follow_up, 'reason': reason,
        'category': category, 'support_count': count if follow_up or count > 1 else 0,
    }


def _observation(result: dict, image, *, frozen: bool = False, stale: bool = False) -> dict:
    """Request better observations separately from smoke alerts or smoke reviews."""
    import cv2

    # Exclude corner clocks and letterboxing. A textureless image can mean
    # obstruction, poor light or fog. Avoid guessing which one from pixels.
    grey = cv2.cvtColor(cv2.resize(image, (160, 90), interpolation=cv2.INTER_AREA),
                        cv2.COLOR_BGR2GRAY)[9:-9, 16:-16]
    issue, reason = None, ''
    if stale:
        issue, reason = 'stale', '请获取时间更新的画面。'
    elif frozen:
        issue, reason = 'frozen', '监控画面持续未变化，请检查视频连接并调看其他机位。'
    elif grey.std() < 4:
        issue, reason = 'low_detail', '画面细节不足，请调看其他机位。'
    elif result['secondary_score'] is None:
        issue, reason = 'auxiliary_unavailable', '辅助识别暂不可用，请人工复看画面。'
    elif result['category'] == 'weak' and result['support_count'] > 1:
        issue, reason = 'secondary_repeat', result['reason']
    elif (result['category'] == 'weak' and (
            (result['smoke_probability'] >= .2 and result['box'] and not _broad(result['box']))
            or (result['secondary_score'] >= .5 and result['secondary_box']
                and not _broad(result['secondary_box'])))):
        issue, reason = 'single_frame', '疑点尚未得到连续画面支持，请补拍同一位置。'
    result.update(needs_observation=bool(issue), observation_issue=issue, observation_reason=reason)
    if issue and not result['follow_up']:
        result['reason'] = reason
    return result


def _dimensions(data: bytes):
    from PIL import Image

    if not isinstance(data, bytes) or not 0 < len(data) <= 12 * 1024 * 1024:
        raise ValueError('Invalid smoke frame size')
    with Image.open(BytesIO(data), formats=('JPEG', 'PNG')) as image:
        w, h = image.size
        if (min(w, h) < 128 or max(w, h) > 8192 or w * h > 24_000_000
                or getattr(image, 'is_animated', False)):
            raise ValueError('Invalid smoke frame dimensions')
    return w, h


def _decode(data: bytes):
    import cv2
    import numpy as np

    w, h = _dimensions(data)
    pixels = cv2.imdecode(np.frombuffer(data, np.uint8),
                          cv2.IMREAD_COLOR | cv2.IMREAD_IGNORE_ORIENTATION)
    if pixels is None or pixels.shape[:2] != (h, w):
        raise ValueError('Unreadable smoke frame')
    return pixels


class _Detector:
    """Single-class, pre-NMS YOLO with a square, letterboxed input."""
    def __init__(self, path, size: int, digest: str | None):
        import onnxruntime as ort

        model_path = Path(path)
        if not model_path.is_file() or not 0 < model_path.stat().st_size <= 256 * 1024 * 1024:
            raise ValueError('Invalid smoke detector file')
        # Load the checked bytes, not a path that could change after verification.
        data = model_path.read_bytes()
        self.digest = sha256(data).hexdigest()
        if digest is not None and self.digest != digest.lower():
            raise ValueError('Smoke detector checksum mismatch')
        cfg = ort.SessionOptions()
        cfg.intra_op_num_threads = 3
        cfg.inter_op_num_threads = 1
        cfg.add_session_config_entry('session.intra_op.allow_spinning', '0')
        self.model = ort.InferenceSession(data, sess_options=cfg, providers=['CPUExecutionProvider'])
        inputs, outputs = self.model.get_inputs(), self.model.get_outputs()
        names = self.model.get_modelmeta().custom_metadata_map.get('names')
        if (names not in ("{0: 'smoke'}", '{"0": "smoke"}') or len(inputs) != 1
                or len(outputs) != 1 or inputs[0].type != 'tensor(float)'
                or len(inputs[0].shape) != 4 or any(
                    isinstance(dim, int) and dim != expected
                    for dim, expected in zip(inputs[0].shape, (1, 3, size, size)))):
            raise ValueError('Expected a single-class smoke detector')
        self.name, self.size = inputs[0].name, size

    def __call__(self, img, *, threshold=None, hints=None):
        import cv2
        import numpy as np

        h, w = img.shape[:2]
        scale = self.size / max(w, h)
        rw, rh = round(w * scale), round(h * scale)
        top, left = (self.size - rh) // 2, (self.size - rw) // 2
        if (h, w) == (self.size, self.size):
            canvas = img
        else:
            canvas = np.full((self.size, self.size, 3), 114, np.uint8)
            cv2.resize(img, (rw, rh), dst=canvas[top:top + rh, left:left + rw])
        # Convert BGR to planar RGB in one pass. Keep the original float32
        # division: multiplying by a rounded reciprocal can change scores.
        tensor = cv2.dnn.blobFromImage(canvas, swapRB=True)
        tensor /= 255
        values = self.model.run(None, {self.name: tensor})[0]
        if (values.ndim != 3 or values.shape[:2] != (1, 5) or not values.shape[2]
                or not np.isfinite(values[0, 4]).all()
                or values[0, 4].min() < 0 or values[0, 4].max() > 1):
            raise ValueError('Invalid smoke detector output')

        def coordinates(row):
            cx, cy, bw, bh = map(float,row)
            coords = ((cx - bw / 2 - left) / rw, (cy - bh / 2 - top) / rh,
                      (cx + bw / 2 - left) / rw, (cy + bh / 2 - top) / rh)
            return _box(tuple(min(1.,max(0.,v)) for v in coords)) if np.isfinite(coords).all() else None

        peak = values[0,:,values[0,4].argmax()]
        score, box = float(peak[4]), coordinates(peak[:4])
        if hints is not None and box and score >= threshold:
            # One model invocation, one original. The existing maximum alone
            # determines whether the observation can generate an alarm.
            from .smoke_regions import extra_boxes
            extra, near = extra_boxes(values,box,threshold,coordinates)
            if extra:
                hints['other_primary'] = extra
            if near:
                hints['_check_regions'] = True
        return score, box


class SmokeDetector:
    """Reuse once per worker. History contains features and scores, never images."""
    _features = None
    @classmethod
    def from_env(cls):
        return cls(os.environ['GA_SMOKE_PRIMARY_ONNX'], os.environ['GA_SMOKE_SECONDARY_ONNX'],
                   primary_sha256=os.getenv('GA_SMOKE_PRIMARY_SHA256'),
                   secondary_sha256=os.getenv('GA_SMOKE_SECONDARY_SHA256'))

    def __init__(self, primary_path, secondary_path, *, primary_sha256=None, secondary_sha256=None):
        self.primary = _Detector(primary_path, 1280, primary_sha256)
        self.secondary = _Detector(secondary_path, 1024, secondary_sha256)
        if self.primary.digest == self.secondary.digest:
            raise ValueError('Smoke detectors must be distinct')
        self._history = OrderedDict()
        self._lock = Lock()

    def _scores(self, image, *, threshold=None, hints=None):
        if hints is not None and type(self.primary) is _Detector:
            score, box = self.primary(image, threshold=threshold, hints=hints)
        else:
            score, box = self.primary(image)
        try:
            secondary, second_box = self.secondary(image)
        except Exception:
            # The caller can surface a degraded detector; a primary alert survives.
            secondary = second_box = None
        return score, box, secondary, second_box

    def analyze(self, image_bytes: bytes, *, captured_at: datetime, scope_id: str, source_id: str,
                view_id: str, threshold: float = .5) -> dict:
        with self._lock:
            observed = self._measure(image_bytes, captured_at, scope_id, source_id, view_id, threshold)
            return self._remember(observed, threshold)

    def _ordered_batch(self, frames, *, scope_id, source_id, view_id, threshold=.5):
        """Only parallelize measurements. Publish decisions in capture order under the same lock."""
        from concurrent.futures import ThreadPoolExecutor

        if self._features is not None or not 2 <= len(frames) <= 5:
            raise ValueError('Invalid CPU batch')

        def measure(pair):
            stamp, raw = pair
            return self._measure(raw, stamp, scope_id, source_id, view_id, threshold)

        with self._lock:
            # Limit total decoded pixels to five full-HD frames. Larger inputs keep their
            # original resolution and always run sequentially.
            if sum(w*h for w,h in (_dimensions(raw) for _,raw in frames)) > 5*1920*1080:
                return [self._remember(measure(item), threshold) for item in frames]
            with ThreadPoolExecutor(len(frames), thread_name_prefix='camera-cpu') as pool:
                measured = list(pool.map(measure, frames))
            return [self._remember(item, threshold) for item in measured]

    def _measure(self, image_bytes, captured_at, scope_id, source_id, view_id, threshold):
        from .smoke_fixed_view import landmarks

        if not _unit(threshold) or not threshold:
            raise ValueError('Invalid smoke threshold')
        image = _decode(image_bytes)
        pending = self._features.submit(landmarks, image) if self._features and view_id.strip() else None
        try:
            hints = {}
            score, box, secondary, second_box = self._scores(image,threshold=threshold,hints=hints)
        finally:
            if pending is not None and not pending.done():
                from concurrent.futures import wait
                wait([pending])
        frame = SmokeFrame(scope_id, source_id, view_id, sha256(image_bytes).hexdigest(),
                           captured_at, score, box, secondary, second_box)
        features = None
        if view_id.strip():
            features = pending.result() if pending is not None else landmarks(image)
        return image, frame, hints, features

    def _remember(self, measured, threshold):
        from .smoke_fixed_view import CameraView, comparable_views

        image, frame, hints, features = measured
        scope_id, source_id, view_id = frame.scope_id, frame.source_id, frame.view_id
        captured_at = frame.captured_at
        if not view_id.strip():
            return _observation(_judge(frame, (), threshold), image)
        key = (scope_id, source_id, view_id, threshold)
        history = self._history.setdefault(key, deque(maxlen=32))
        self._history.move_to_end(key)
        if len(self._history) > 32:
            self._history.popitem(last=False)
        current = CameraView(frame, **features, details=())
        # Only advance history in acquisition order. Stale frames retain
        # their own independent primary alarm but cannot add corroboration.
        now = captured_at.astimezone(timezone.utc)
        if history and now <= history[-1].observation.captured_at.astimezone(timezone.utc):
            return _observation(_judge(frame, (), threshold), image, stale=True)
        priors = comparable_views(current, history)
        frozen = False
        if len(history) >= 2 and history[-1].pixels_sha256 == current.pixels_sha256:
            for prior in reversed(history):
                age = (now - prior.observation.captured_at.astimezone(timezone.utc)).total_seconds()
                if age > 180 or prior.pixels_sha256 != current.pixels_sha256:
                    break
                if age >= 2 and prior is not history[-1]:
                    frozen = True
                    break
        history.append(current)
        result = _judge(frame, tuple(prior.observation for prior in priors), threshold)
        if not frozen and result['alarm']:
            result.update(hints)
        return _observation(result, image, frozen=frozen)
