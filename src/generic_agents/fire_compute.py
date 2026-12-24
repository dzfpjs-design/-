"""Optional local acceleration of the already pinned fixed-view models.

The reference CPU implementation remains the default. The static output
contract and both byte digests must survive backend selection.
"""
from hashlib import sha256
from pathlib import Path
import os

from .smoke_detector import SmokeDetector


class _CoreMLDetector(SmokeDetector):
    """Two independent sessions on one decoded image. Never overlap captures."""

    def _scores(self, image, *, threshold=None, hints=None):
        pending = self._features.submit(self.secondary, image)
        try:
            score, box = self.primary(image, threshold=threshold, hints=hints)
        finally:
            # Drain the other session even when the primary fails. A CPU
            # recovery or a new camera must not race this image.
            try:
                secondary, second_box = pending.result()
            except Exception:
                secondary = second_box = None
        return score, box, secondary, second_box


def _session(detector, path):
    import onnxruntime as ort
    if 'CoreMLExecutionProvider' not in ort.get_available_providers():
        raise RuntimeError('Local Core ML execution unavailable')
    path = Path(path)
    if not 0 < path.stat().st_size <= 256 * 1024**2:
        raise ValueError('Unexpected smoke detector size')
    data = path.read_bytes()
    if sha256(data).hexdigest() != detector.digest:
        raise ValueError('Smoke detector changed')
    cfg = ort.SessionOptions()
    cfg.intra_op_num_threads = 2
    cfg.inter_op_num_threads = 1
    cfg.add_session_config_entry('session.intra_op.allow_spinning', '0')
    expected = [1, 3, detector.size, detector.size]
    # The auxiliary ONNX uses symbolic batch and spatial axes. Actual inputs
    # are letterboxed to one fixed square. Unbounded axes defeat acceleration.
    for dim, size in zip(detector.model.get_inputs()[0].shape, expected, strict=True):
        if isinstance(dim, str):
            cfg.add_free_dimension_override_by_name(dim, size)
    provider = 'CoreMLExecutionProvider'
    model = ort.InferenceSession(data, sess_options=cfg, providers=[
        (provider, {'ModelFormat':'MLProgram','MLComputeUnits':'ALL','RequireStaticInputShapes':'0'}),
        'CPUExecutionProvider'])
    if (provider not in model.get_providers() or model.get_inputs()[0].shape != expected
            or model.get_inputs()[0].name != detector.name):
        raise ValueError('Unexpected local smoke runtime')
    # On errors the caller explicitly retries the complete batch on the CPU.
    model.disable_fallback()
    return model


def load_detector(provider='cpu'):
    import cv2
    if provider not in ('cpu','coreml','cpu_parallel'):
        raise ValueError('Unknown local inference backend')
    cv2.setNumThreads(1)
    detector = (_CoreMLDetector if provider == 'coreml' else SmokeDetector).from_env()
    if provider == 'cpu_parallel':
        detector._parallel_cpu = True
    if provider == 'coreml':
        detector.primary.model = _session(detector.primary, os.environ['GA_SMOKE_PRIMARY_ONNX'])
        detector.secondary.model = _session(detector.secondary, os.environ['GA_SMOKE_SECONDARY_ONNX'])
        from concurrent.futures import ThreadPoolExecutor
        detector._features = ThreadPoolExecutor(max_workers=2, thread_name_prefix='camera-frame')
    return detector
