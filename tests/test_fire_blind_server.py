"""Exercise the offline boundary with temporary media only."""

from hashlib import sha256
from http.client import HTTPConnection
from pathlib import Path
from tempfile import TemporaryDirectory
import importlib.util
import json
import os
import secrets
import threading
import unittest
from unittest.mock import patch

from scripts.fire_blind_archive import Archive, Clip
from scripts.fire_blind_server import (
    Frames,
    ReviewServer,
    credentials,
    provision,
    publish,
    reopen,
)
from scripts.fire_blind_store import Error


def fixture(path, count=21, *, dense=False):
    # Test-only, artificial intervals intentionally include gaps over 60 s.
    digest = sha256(path.read_bytes()).hexdigest()
    times = (
        list(range(count)) if dense else [i * 45 + 30 * (i // 3) for i in range(count)]
    )
    cid = sha256(b"unrelated-fixture").hexdigest()[:32]
    cases = [dict(id=cid, group="b" * 32, times=times)]
    seal = sha256(json.dumps([digest, cases]).encode()).hexdigest()
    clip = Clip(path, digest, tuple(1600000000 + t for t in times))
    return Archive(dict(seal=seal, cases=cases), {cid: clip})


class Endpoint(unittest.TestCase):
    def setUp(self):
        d = TemporaryDirectory()
        self.addCleanup(d.cleanup)
        self.root = Path(d.name)
        self.media = self.root / "private.mp4"
        self.media.write_bytes(b"not footage")
        self.archive = fixture(self.media)
        self.cid = next(iter(self.archive.clips))
        self.key = os.urandom(32)
        self.state = self.root / "records"
        self.store = provision(self.state, self.key, self.archive)
        self.keys = credentials(self.state)
        self.server = ReviewServer(self.archive, self.store, self.keys)
        self.addCleanup(self.server.server_close)
        thread = threading.Thread(
            target=self.server.serve_forever, args=(0.02,), daemon=True
        )
        thread.start()
        self.addCleanup(thread.join, 2)
        self.addCleanup(self.server.shutdown)
        self.case = "/api/cases/" + self.cid

    def request(self, url, status=200, cookie="", role=None, data=None, extra=None):
        headers = {"Cookie": cookie}
        if role:
            headers["X-Review-Role"] = role
        if data is not None:
            headers.update(
                {
                    "Content-Type": "application/json",
                    "Origin": "http://" + self.server.host,
                    "X-Review": "1",
                }
            )
        headers.update(extra or {})
        conn = HTTPConnection(self.server.host, timeout=4)
        try:
            conn.request(
                "POST" if data is not None else "GET",
                url,
                None if data is None else json.dumps(data),
                headers,
            )
            res = conn.getresponse()
            self.assertEqual(res.status, status)
            self.assertEqual(res.getheader("Cache-Control"), "no-store")
            self.assertIsNone(res.getheader("Access-Control-Allow-Origin"))
            body = res.read()
            self.assertNotIn(str(self.root).encode(), body)
            self.assertNotIn(self.keys["a"].encode(), body)
            return res, body
        finally:
            conn.close()

    def login(self, role, cookie=""):
        res, _ = self.request(
            "/api/login", cookie=cookie, data={"key": self.keys[role]}
        )
        value = res.getheader("Set-Cookie")
        self.assertIn("SameSite=Strict", value)
        self.assertIn("HttpOnly", value)
        return value.split(";")[0]

    def test_unsafe_credentials_fail_closed_before_listen(self):
        for bad in ("",self.keys["b"]):
            with self.assertRaises(ValueError):
                ReviewServer(self.archive,self.store,{**self.keys, "a":bad})
        key = self.state / "a.key"
        key.chmod(0o644)
        with self.assertRaises(ValueError):
            credentials(self.state)
        key.unlink()
        key.symlink_to(self.state / "b.key")
        with self.assertRaises(ValueError):
            credentials(self.state)

    def test_origin_session_logout_and_stale_tab(self):
        self.request("/api/queue", 401)
        self.request(self.case + "/frames/0", 401)
        self.request("/api/login", 401, data={"key": "不可用"})
        for bad in (
            {"Origin": "null"},
            {"Origin": "https://example.org"},
            {"Host": "example.org"},
            {"X-Review": "0"},
        ):
            self.request("/api/login", 403, data={"key": self.keys["a"]}, extra=bad)
        a = self.login("a")
        _, queue = self.request("/api/queue", cookie=a)
        self.assertEqual(json.loads(queue)["role"], "a")
        self.request(self.case, 401, a, "b")
        b = self.login("b", a)
        self.request(self.case, 401, a)
        self.request(self.case, 401, b, "a", {})
        self.request(self.case, 401, b, data={})
        self.request(self.case, 413, b, "b", {"note": "x" * 17000})
        self.request("/api/logout", 200, b, "b", {})
        self.request(self.case, 401, b)

    def test_dense_first_minute_persists_every_mark(self):
        archive = fixture(self.media, 61, dense=True)
        state = self.root / "dense"
        store = provision(state, self.key, archive)
        self.server.store = store
        self.server.archive = archive
        marks = [
            [
                0.0012345678901234 + i * 0.1,
                0.123456789012345,
                0.053456789012345 + i * 0.1,
                0.234567890123456,
            ]
            for i in range(8)
        ]
        followup = [dict(frame=i, verdict="smoke", boxes=marks) for i in range(1, 61)]
        body = dict(
            version=0,
            request_id=secrets.token_hex(16),
            submit=True,
            answer=dict(
                frame=60,
                verdict="smoke",
                first=0,
                last_clear=None,
                boxes=marks,
                note="",
                seen=list(range(61)),
                followup=followup,
            ),
        )
        self.assertGreater(len(json.dumps(body)), 16384)
        cookie = self.login("a")
        for i in range(61):
            store.delivered("a", self.cid, i)
        self.request(self.case, 200, cookie, "a", body)
        saved = reopen(state, archive).get("a", self.cid)
        self.assertEqual(saved["answer"]["followup"], followup)
        body["answer"]["note"] = "x" * 65000
        self.request(self.case, 413, cookie, "a", body)

    def test_high_frequency_first_minute_retains_every_frame_on_restart(self):
        archive = fixture(self.media, 121, dense=True)
        case = archive.manifest["cases"][0]
        case["times"] = [n/2 for n in range(121)]
        archive.clips[self.cid] = Clip(self.media, archive.clips[self.cid].digest,
                                       tuple(case["times"]))
        state = self.root / "fractional"
        self.server.archive = archive
        self.server.store = store = provision(state,self.key,archive)
        boxes = [[0.0023456789123456 + i/10, 0.1212121212121212,
                  0.0712345678912345 + i/10, 0.5555555555555555] for i in range(8)]
        followup = [dict(frame=i, verdict="smoke", boxes=boxes) for i in range(1,121)]
        body = dict(version=0, request_id=secrets.token_hex(16), submit=True,
                    answer=dict(frame=120, verdict="smoke", first=0, last_clear=None,
                                boxes=boxes, note="", seen=list(range(121)), followup=followup))
        self.assertGreater(len(json.dumps(body)),65536)
        cookie = self.login("a")
        for i in range(120):
            store.delivered("a", self.cid, i)
        self.request(self.case, 422, cookie, "a", body)
        store.delivered("a", self.cid, 120)
        self.request(self.case, 200, cookie, "a", body)
        self.assertEqual(reopen(state,archive).get("a", self.cid)["answer"], body["answer"])

    def test_media_errors_are_private_and_judge_cannot_read(self):
        a, j = self.login("a"), self.login("judge")
        _, case = self.request(self.case, 200, a)
        self.assertEqual(
            set(json.loads(case)), {"id", "state", "times", "answer", "version"}
        )
        self.request(self.case + "/frames/0", 404, j)
        self.request(self.case + "/frames/21", 404, a)
        self.request(self.case + "/frames/-1", 404, a)
        self.request(self.case + "/frames/0", 503, a)
        self.request("/api/export", 404, a)
        self.request("/api/cases/../../private.mp4", 404, a)
        self.request(self.case, 403, a, extra={"Sec-Fetch-Site": "cross-site"})
        with patch("scripts.fire_blind_server.time.monotonic", return_value=10**15):
            self.request(self.case, 401, a)

    def test_capture_backup_reopen_gap_and_no_field_use(self):
        def decide(role):
            packet = dict(
                version=0,
                request_id=secrets.token_hex(16),
                submit=True,
                answer=dict(
                    frame=5,
                    verdict="smoke",
                    first=3,
                    last_clear=2,
                    boxes=[[0, 0, 0.5, 0.5]],
                    note="",
                    seen=[0, 1, 2, 3, 4],
                    followup=[dict(frame=4, verdict="uncertain", boxes=[])],
                ),
            )
            cookie = self.login(role)
            self.request(self.case, 422, cookie, role, packet)
            with patch.object(self.server.frames[role], "get", return_value=b"test"):
                for n in range(5):
                    self.request(f"{self.case}/frames/{n}", 200, cookie)
            self.request(self.case, 200, cookie, role, packet)

        decide("a")
        case = self.archive.snapshot(self.store)["cases"][0]
        self.assertIsNone(case["first_visible_epoch"])
        decide("b")
        copy = self.root / "backup"
        provision(copy, self.key, self.archive, self.store)
        self.assertNotEqual(self.keys, credentials(copy))
        snap = self.archive.snapshot(reopen(copy, self.archive))
        self.assertEqual(snap, self.archive.snapshot(self.store))
        item = snap["cases"][0]
        self.assertFalse(item["field_evidence"] or snap["acceptance"])
        self.assertIsNone(snap["independent_fires"])
        self.assertEqual(item["first_visible_epoch"], 1600000165)
        self.assertEqual(item["gap_seconds"], 75)
        with self.assertRaises(FileExistsError):
            publish(copy / "mapping", b"new")
        (copy / "review.sqlite").unlink()
        with self.assertRaises(ValueError):
            reopen(copy, self.archive)
        self.assertFalse((copy / "review.sqlite").exists())


@unittest.skipUnless(
    all(importlib.util.find_spec(m) for m in ("av", "PIL", "numpy")), "media runtime"
)
class Media(unittest.TestCase):
    def test_random_frame_access_rewind_corruption_and_recovery(self):
        import av
        from PIL import Image
        import io
        import numpy as np

        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "video.mp4"
            with av.open(str(path), "w") as output:
                stream = output.add_stream("mpeg4", rate=5)
                stream.width = 80
                stream.height = 48
                stream.pix_fmt = "yuv420p"
                for i in range(21):
                    frame = av.VideoFrame.from_ndarray(
                        np.full((48, 80, 3), i * 10, dtype="uint8"), format="rgb24"
                    )
                    for packet in stream.encode(frame):
                        output.mux(packet)
                for packet in stream.encode():
                    output.mux(packet)
            clip = next(iter(fixture(path).clips.values()))
            frames = Frames()
            self.addCleanup(frames.close)
            for i in [6, 8, 0, *range(21), 2, 9, 4, 18]:
                image = Image.open(io.BytesIO(frames.get(clip, i)))
                self.assertAlmostEqual(image.getpixel((12, 16))[0], i * 10, delta=6)
            raw = path.read_bytes()
            path.write_bytes(raw[:-1] + bytes([raw[-1] ^ 1]))
            with self.assertRaises(Error):
                frames.get(clip, 18)
            path.write_bytes(raw)
            self.assertTrue(frames.get(clip, 18))
            frames.close()
            with self.assertRaises(Error):
                frames.get(Clip(path, clip.digest, clip.epochs[:-1]), 0)
