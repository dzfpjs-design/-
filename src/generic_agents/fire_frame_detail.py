"""Same-exposure check in an isolated reader. No file, network endpoint or alert."""
from collections import deque
from hashlib import sha256
from io import BytesIO
import socket
from struct import Struct
import threading
import time

_KEY = Struct(">qI32s")
_SIZE = Struct(">I")
# Ordinals start at one. This optional request includes the entire original
# identity after the format selector. Old JPEG requests have no selector.
_RGB_REQUEST = _KEY.pack(0, 0, b"same-frame-rgb-v1")
PNG = b"\x89PNG\r\n\x1a\n"
MAX_BYTES = 1024*1024
AGE = 2.5


def _read(stream, n):
    data = bytearray()
    while len(data) < n:
        part = stream.recv(n-len(data))
        if not part:
            raise EOFError
        data.extend(part)
    return bytes(data)


def key(pts, ordinal, jpeg):
    return _KEY.pack(pts, ordinal, sha256(jpeg).digest())


class Originals:
    """Decoder-owned thumbnails only, at most eight scheduled exposures per lease."""

    def __init__(self, deadline):
        self.frames = deque(maxlen=8)
        self.deadline = deadline
        self.lock = threading.Lock()

    def put(self, stamp, identity, image):
        if image.width <= 1280 and image.height <= 720 and image.mode == "RGB":
            with self.lock:
                self.frames.append((stamp, identity, image))

    def reset(self):
        with self.lock:
            self.frames.clear()

    def get(self, identity, *, lossless=False):
        now = time.monotonic()
        with self.lock:
            found = next(((t, frame) for t, k, frame in self.frames if k == identity), None)
        if not found or not 0 <= now-found[0] <= AGE or now >= self.deadline:
            return b""
        raw = BytesIO()
        if lossless:
            # Serialize only the existing, orientation-corrected 720p preview.
            # The camera's metadata and the native-resolution image stay out.
            image = found[1].copy()
            image.info.clear()
            image.save(raw, format="PNG", compress_level=6)
        if not lossless or raw.tell() > MAX_BYTES:
            raw = BytesIO()
            found[1].save(raw, format="JPEG", quality=90, optimize=False)
        if raw.tell() > MAX_BYTES or time.monotonic() >= min(self.deadline, found[0]+AGE):
            return b""
        with self.lock:
            if not any(k == identity and t == found[0] and im is found[1] for t, k, im in self.frames):
                return b""
        return raw.getvalue()

    def serve(self, stream):
        with stream:
            try:
                while time.monotonic() < self.deadline:
                    stream.settimeout(max(.01, self.deadline-time.monotonic()))
                    request = _read(stream, _KEY.size)
                    lossless = request == _RGB_REQUEST
                    identity = _read(stream, _KEY.size) if lossless else request
                    data = self.get(identity, lossless=lossless)
                    stream.settimeout(.25)
                    stream.sendall((_RGB_REQUEST if lossless else b"")+identity+_SIZE.pack(len(data))+data)
            except (OSError, EOFError, ValueError):
                return


def start_child(descriptor, deadline):
    originals = Originals(deadline)
    stream = socket.socket(fileno=descriptor)
    threading.Thread(target=originals.serve, args=(stream,), daemon=True).start()
    return originals


def fetch(stream, identity, *, lossless=False):
    if len(identity) != _KEY.size or identity == _RGB_REQUEST:
        raise ValueError("Invalid exposure")
    request = (_RGB_REQUEST if lossless else b"") + identity
    stream.sendall(request)
    if _read(stream, len(request)) != request:
        raise ValueError("Exposure mismatch")
    size, = _SIZE.unpack(_read(stream, _SIZE.size))
    if size > MAX_BYTES:
        raise ValueError("Frame size exceeded")
    return _read(stream, size)


class Inspector:
    """One optional job, no pending jobs, never wait in the primary scoring path."""

    def __init__(self, deadline, counts, *, lossless=False):
        from concurrent.futures import ThreadPoolExecutor
        self.deadline, self.counts = deadline, counts
        self.lossless = lossless
        if lossless:
            counts.update(lossless=0, lossless_fallback=0)
        self.stream, self.child = socket.socketpair()
        self.stream.settimeout(.6)
        self.pool = ThreadPoolExecutor(1, thread_name_prefix="same-exposure")
        self.lock = threading.Lock()
        self.inflight = self.closed = False
        counts.update(requested=0, busy=0, expired=0, unavailable=0, examined=0,
                      supported=0, extra_bytes=0)

    def offer(self, batch, results, validate, evaluate, *, save=None):
        from .fire_video_quality import second_index
        if any(r.get("alarm") is not False or r.get("view_changed") or r.get("signal_missing")
               or r.get("comparison_failed") or r.get("observation_issue") in
               ("stale", "frozen", "low_detail", "auxiliary_unavailable") for r in results):
            return None
        rows = [dict(primary=r.get("smoke_probability"), box=r.get("box")) for r in results]
        index = second_index(rows)
        if index is None:
            return None
        stamp, jpeg = batch[index]
        identity = key(*batch.media[index], jpeg)
        with self.lock:
            if self.closed or time.monotonic() >= self.deadline:
                return None
            if self.inflight:
                self.counts["busy"] += 1
                return None
            self.inflight = True
            self.counts["requested"] += 1
        result = results[index]
        if save and (result.get('visibility') != 'detail' or result.get('category') != 'weak'
                     or result.get('observation_issue') not in (None, 'single_frame')
                     or result.get('learned') or result.get('adjacent')
                     or result.get('media_clock') != dict(pts_us=batch.media[index][0], ordinal=batch.media[index][1])):
            save = None
        return self.pool.submit(self._run, stamp, identity, rows[index], validate, evaluate,
                                save, tuple(batch.media[index]), jpeg)

    def _run(self, stamp, identity, row, validate, evaluate, save, media, jpeg):
        from .fire_video_quality import supported
        outcome, hit, size = "expired", False, 0
        try:
            validate()
            if self.closed or time.monotonic() >= self.deadline:
                return
            try:
                raw = (fetch(self.stream, identity, lossless=True) if self.lossless
                       else fetch(self.stream, identity))
            except (OSError, EOFError, ValueError):
                # A broken reply cannot share a stream with another transaction.
                self.stream.close()
                raise
            size = len(raw)
            if not raw or self.closed or time.monotonic() >= self.deadline:
                return
            if self.lossless:
                if not raw.startswith((PNG, b"\xff\xd8")):
                    raise ValueError("Unexpected detail format")
                with self.lock:
                    self.counts["lossless" if raw.startswith(PNG) else "lossless_fallback"] += 1
            validate()
            candidate = evaluate(stamp, raw)
            validate()
            if time.monotonic() < self.deadline:
                hit = supported(row, candidate)
                outcome = "examined"
                if hit and save and not self.closed:
                    if save(stamp, media, jpeg, row, raw, candidate):
                        with self.lock:
                            self.counts["reviewed_pairs"] = self.counts.get("reviewed_pairs", 0) + 1
        except Exception:
            outcome = "unavailable"
        finally:
            with self.lock:
                if not self.closed:
                    self.counts[outcome] += 1
                    self.counts["extra_bytes"] += size
                    self.counts["supported"] += int(hit)
                self.inflight = False

    def close(self):
        with self.lock:
            if self.closed:
                return
            self.closed = True
            if self.inflight:
                self.counts["expired"] += 1
        self.child.close()
        self.stream.close()
        self.pool.shutdown(wait=False, cancel_futures=True)
