"""An opt-in local second opinion for existing camera hints. No alarm authority.

Constructed by a trusted reader, never from a workspace request. Independent of
the primary inference pool. The child accepts a bounded single image per call,
with no database configuration, device credentials or cross-image state.
"""
from __future__ import annotations

from hashlib import sha256
import json
import os
from pathlib import Path
import stat
import subprocess
import sys
import threading
import time

PINS = ("a57792ebf357366d93c1ab01f9e9054c306ed2fad6cddf8df5fc2bd2df9005bf",
        "a79cedbe557230f2e16af2a3506cd524dcb6afd2a8fdd9c1c5b9173b5d8c94e6")
WEIGHT = "613db7510865c48b3c1a9a4f6f2307a2822810490b121e5bb103ea8f1bf1f10b"
REVISION = sha256(("rapid-8.1-rgb-square-top1-0.50-v1:"+WEIGHT).encode()).hexdigest()
LIMIT = 8*1024*1024
DEADLINE = 10.


def _signature(path):
    s = path.lstat()
    if not stat.S_ISREG(s.st_mode) or not 0 < s.st_size <= 64*1024*1024:
        raise ValueError("Unexpected local model")
    return s.st_dev, s.st_ino, s.st_size, s.st_mtime_ns, s.st_ctime_ns


def _model(path):
    import cv2
    import onnxruntime as ort

    cv2.setNumThreads(1)
    _signature(path)
    with path.open("rb") as f:
        data = f.read(64*1024*1024+1)
    if sha256(data).hexdigest() != WEIGHT:
        raise ValueError("Unexpected smoke model revision")
    cfg = ort.SessionOptions()
    cfg.intra_op_num_threads = cfg.inter_op_num_threads = 1
    cfg.add_session_config_entry("session.intra_op.allow_spinning", "0")
    model = ort.InferenceSession(data, sess_options=cfg, providers=["CPUExecutionProvider"])
    x, = model.get_inputs()
    y, = model.get_outputs()
    tags = model.get_modelmeta().custom_metadata_map
    if (x.name != 'images' or x.type != 'tensor(float)' or x.shape[1] != 3 or y.shape[1] != 5
            or tags.get('names') != "{0: 'item'}" or tags.get('task') != 'detect'
            or tags.get('imgsz') != '[1024, 1024]'):
        raise ValueError("Unexpected camera detector")
    return model


def _top(output):
    """Highest valid detection. Preserve the order of equal-score proposals."""
    import numpy as np

    if (output.ndim != 3 or output.shape[:2] != (1,5) or not output.shape[2]
            or not np.isfinite(output).all() or np.any((output[0,4]<0) | (output[0,4]>1))):
        raise ValueError("Invalid detection")
    ids = np.flatnonzero(output[0,4] >= .5)
    for i in ids[np.argsort(-output[0,4,ids], kind="stable")]:
        x,y,w,h,p = map(float,output[0,:,i])
        a,b,c,d = max(0,x-w/2),max(0,y-h/2),min(1024,x+w/2),min(1024,y+h/2)
        if a < c and b < d:
            return p,[a/1024,b/1024,c/1024,d/1024]
    return None,None


def _detect(model, raw):
    import cv2
    import numpy as np
    from generic_agents.smoke_detector import _decode

    rgb = cv2.resize(_decode(raw), (1024,1024), interpolation=cv2.INTER_LINEAR)[:,:,::-1]
    batch = np.ascontiguousarray(rgb.transpose(2,0,1)[None], dtype=np.float32)
    batch /= 255
    return _top(model.run(None, {'images':batch})[0])


def _serve(path):
    model = _model(path)
    source, recipient = sys.stdin.buffer, sys.stdout.buffer
    while True:
        head = source.read(4)
        if not head:
            return
        n = int.from_bytes(head,"big")
        if len(head) != 4 or not 0 < n <= LIMIT:
            raise ValueError("Unexpected input size")
        raw = source.read(n)
        if len(raw) != n:
            raise EOFError()
        score, box = _detect(model, raw)
        item = dict(image=sha256(raw).hexdigest(), revision=REVISION, score=score, box=box)
        blob = json.dumps(item, allow_nan=False, separators=(",",":")).encode()
        del raw
        recipient.write(len(blob).to_bytes(4,"big")+blob)
        recipient.flush()


def _verify(data, fingerprint):
    from .smoke_sequence import _box, _unit

    if (not isinstance(data,dict) or set(data) != {"revision","image","score","box"}
            or data["revision"] != REVISION or data["image"] != fingerprint):
        raise ValueError("Different camera review")
    box, score = data["box"],data["score"]
    if box is None and score is None:
        return None
    if not _unit(score) or score < .5 or _box(box) is None:
        raise ValueError("Invalid camera region")
    return box


class RapidReview:
    """One serialized local session. Any failure discards the child, not the hint."""

    def __init__(self, python, weight):
        self._python, self._weight = Path(python), Path(weight)
        if not self._python.is_absolute() or not self._weight.is_absolute():
            raise ValueError("Use absolute operator paths")
        self._worker = self._signature = None
        self._lock = threading.Lock()
        self._closed = False
        self._workspace = None
        self._counts = dict(started=0, requested=0, located=0, empty=0, failed=0, elapsed_ms=0)

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()

    def lane(self, workspace, *, node=None):
        from .fire_parallel_review import ReviewLane
        with self._lock:
            if self._closed or not workspace or self._workspace not in (None,workspace):
                raise ValueError("Invalid local review scope")
            self._workspace = workspace
        return ReviewLane(workspace,PINS,REVISION,self,node=node)

    def snapshot(self):
        with self._lock:
            return dict(self._counts)

    def _discard(self):
        proc, self._worker = self._worker, None
        if proc is not None:
            if proc.poll() is None:
                proc.kill()
            proc.stdin.close()
            proc.stdout.close()
            proc.wait(timeout=2)

    def close(self):
        with self._lock:
            self._closed = True
            self._discard()

    def _process(self):
        identity = _signature(self._weight)
        if self._worker is not None and (self._worker.poll() is not None or identity != self._signature):
            self._discard()
        if self._worker is None:
            self._worker = subprocess.Popen(
                [str(self._python),"-I","-B","-u",str(Path(__file__).resolve()),str(self._weight)],
                stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                close_fds=True, bufsize=0, env={"PATH":os.defpath,"LANG":"C.UTF-8",
                    "OPENBLAS_NUM_THREADS":"1","OMP_NUM_THREADS":"1","VECLIB_MAXIMUM_THREADS":"1"})
            self._counts["started"] += 1
            for pipe in (self._worker.stdin,self._worker.stdout):
                os.set_blocking(pipe.fileno(), False)
            self._signature = identity
        return self._worker

    def __call__(self, raw):
        from .fire_inference_worker import _transfer
        if not isinstance(raw,bytes) or not 0 < len(raw) <= LIMIT:
            raise ValueError("Invalid camera image")
        with self._lock:
            if self._closed:
                raise RuntimeError("Closed review")
            self._counts["requested"] += 1
            start = time.monotonic()
            try:
                deadline = start+DEADLINE
                proc = self._process()
                _transfer(proc.stdin,deadline,len(raw).to_bytes(4,"big")+raw,writing=True)
                header = bytearray(4)
                _transfer(proc.stdout,deadline,header)
                n = int.from_bytes(header,"big")
                if not 0 < n <= 1024:
                    raise ValueError("Invalid review length")
                reply = bytearray(n)
                _transfer(proc.stdout,deadline,reply)
                box = _verify(json.loads(reply),sha256(raw).hexdigest())
                if self._signature != _signature(self._weight):
                    raise ValueError("Model changed during review")
                self._counts["located" if box else "empty"] += 1
                return box
            except BaseException:
                self._counts["failed"] += 1
                self._discard()
                raise
            finally:
                self._counts["elapsed_ms"] += round((time.monotonic()-start)*1000)


if __name__ == "__main__":
    if not sys.flags.isolated or len(sys.argv)!=2:
        raise SystemExit(2)
    sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
    _serve(Path(sys.argv[1]))
