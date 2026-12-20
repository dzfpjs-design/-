"""Offline inference. No reviewer accounts, labels, field database or notification sink."""

from collections import defaultdict, deque
from concurrent.futures import ProcessPoolExecutor
from dataclasses import dataclass
from datetime import datetime, timezone
from hashlib import sha256
from io import BytesIO
import json
from math import isfinite
from multiprocessing import get_context
from pathlib import Path
import re

from scripts.fire_blind_server import Frames, private_folder, publish
from scripts.fire_blind_time import difference

NEGATIVE = "d52baa6939f3f85c698ae001a00c361fa5d1a9fe8df2c6d1fd0033fe7a51745f"
PARTS = ("timeline", "fresh", "extra", "negative")
ARMS = ("smokeynet", "yolo11n", "temporal")


def check(condition, message="Invalid replay"):
    if not condition:
        raise ValueError(message)


def encode(value):
    return json.dumps(
        value, sort_keys=True, separators=(",", ":"), allow_nan=False
    ).encode()


def digest(value):
    return sha256(encode(value)).hexdigest()


def freeze(path, value):
    data = encode(value)
    try:
        publish(path, data)
    except FileExistsError:
        check(
            not path.is_symlink() and path.read_bytes() == data,
            "Frozen output differs: " + path.name,
        )
    return sha256(data).hexdigest()


@dataclass(frozen=True)
class Sequence:
    key: str
    epochs: tuple
    hashes: tuple
    folder: Path | None = None
    files: tuple = ()
    video: object = None

    def identity(self):
        check(
            re.fullmatch("[0-9a-f]{32}", self.key)
            and self.epochs
            and all(type(t) in (int, float) and isfinite(t) for t in self.epochs)
            and all(a < b for a, b in zip(self.epochs, self.epochs[1:])),
            "Invalid camera time",
        )
        check(all(re.fullmatch("[0-9a-f]{64}", h) for h in self.hashes))
        if self.video is None:
            check(
                self.folder and len(self.files) == len(self.epochs) == len(self.hashes)
            )
        else:
            check(
                getattr(self.video, "allow_model_access", True)
                and self.video.epochs == self.epochs
                and self.hashes == (self.video.digest,)
                and not self.files
            )
        return dict(id=self.key, epochs=list(self.epochs), sha256=list(self.hashes))

    def frames(self):
        if self.video is not None:
            check(getattr(self.video, "allow_model_access", True), "Review-only footage")
            decoder = Frames()
            try:
                for frame in range(len(self.epochs)):
                    yield decoder.get(self.video, frame)
            finally:
                decoder.close()
        else:
            from scripts.fire_bench import _read

            for name, h in zip(self.files, self.hashes, strict=True):
                yield _read(self.folder, dict(file=name, sha256=h))


def development(root):
    """Project the already opened sources onto byte references and camera clocks only."""
    from scripts import fire_crop_localization as loc

    result = []
    for part in PARTS:
        if part == "negative":
            folder = "样本库"
            raw = (root / folder / "negative.json").read_bytes()
            check(sha256(raw).hexdigest() == NEGATIVE)
            source = json.loads(raw)
            check(all(r["clock"] == "playback" for r in source))
        else:
            folder, name, _, _ = loc.SOURCES[part]
            source = loc.read(root, name)
        groups = defaultdict(list)
        for row in source:
            groups[row["group"]].append(row)
        for group, batch in groups.items():
            check(len({r["site"] for r in batch}) == 1)
            clock = "timestamp" if part == "negative" else "stamp"
            rows = sorted(batch, key=lambda r: r[clock])
            result.append(
                Sequence(
                    digest([part, group])[:32],
                    tuple(r[clock] for r in rows),
                    tuple(
                        r["sha256" if part == "negative" else "digest"] for r in rows
                    ),
                    (root / folder).resolve(),
                    tuple(r["file"] for r in rows),
                )
            )
    return result


def recipe(video):
    import cv2
    import numpy
    import onnxruntime
    import PIL
    from scripts import (
        fire_bench as bench,
        fire_sage as sage,
        fire_sage_onnx as weights,
    )

    versions = dict(
        cv2=cv2.__version__,
        numpy=numpy.__version__,
        ort=onnxruntime.__version__,
        pillow=PIL.__version__,
    )
    sources = bench._pin()["sources"]
    files = [Path(__file__), Path(sage.__file__), Path(weights.__file__),
             Path(__file__).with_name("fire_blind_time.py")]
    if video:
        import av

        versions.update(
            av=av.__version__,
            libav={k: list(v) for k, v in av.library_versions.items()},
        )
        files.append(Path(__file__).with_name("fire_blind_server.py"))
    sources.update({p.name: sha256(p.read_bytes()).hexdigest() for p in files})
    return dict(
        arms=list(ARMS),
        weights=[sage.PIN, bench.PRIMARY, bench.SECONDARY],
        sources=sources,
        thresholds=[sage.THRESHOLD, bench.THRESHOLD],
        versions=versions,
        provider="cpu",
    )


def init(model_root):
    import cv2
    from scripts import fire_bench as bench, fire_sage as sage

    global detector
    cv2.setNumThreads(1)
    settings = json.loads(
        (Path.home() / ".config/generic-agents/smoke-runtime.json").read_bytes()
    )
    detector = bench.SmokeDetector(
        settings["GA_SMOKE_PRIMARY_ONNX"],
        settings["GA_SMOKE_SECONDARY_ONNX"],
        primary_sha256=bench.PRIMARY,
        secondary_sha256=bench.SECONDARY,
    )
    sage.init(model_root / "SmokeyNet/smokeynet.onnx")


def prior(history, stamp, size, fingerprint):
    options = (
        v
        for v in history
        if 48 <= difference(stamp, v[0]) <= 72 and v[1] == size and v[2] != fingerprint
    )
    return min(options, key=lambda v: (abs(difference(difference(stamp, v[0]), 60)), v[0]), default=None)


def specialist(current, previous):
    import numpy as np
    from scripts import fire_sage as sage

    raw = sage.ENGINE.run(["output"], {"input": sage.pair(current, previous)})[0]
    check(
        raw.shape == (1, 45, 1) and np.isfinite(raw).all(), "Invalid SmokeyNet output"
    )
    scores = 1.0 / (1.0 + np.exp(-raw.reshape(45)))
    best = int(np.argmax(scores))
    hit = bool((scores > sage.THRESHOLD)[best])
    return dict(
        score=float(scores[best]), response=hit, box=sage.box(best) if hit else None
    )


def predict(sequence):
    import numpy as np
    from PIL import Image
    from scripts import fire_bench as bench, fire_sage as sage

    detector._history.clear()
    history = deque()
    output = []
    for stamp, data in zip(sequence.epochs, sequence.frames(), strict=True):
        fingerprint = sha256(data).hexdigest()
        result = detector.analyze(
            data,
            captured_at=datetime.fromtimestamp(stamp, timezone.utc),
            scope_id="archive",
            source_id=sequence.key,
            view_id=sequence.key,
            threshold=bench.THRESHOLD,
        )
        check(result["secondary_score"] is not None, "Missing secondary result")
        with Image.open(BytesIO(data)) as im:
            check(im.format == "JPEG" and im.width * im.height <= 16000000)
            size = im.size
            current = np.asarray(im.convert("RGB").resize(sage.SIZE))
        while history and difference(stamp, history[0][0]) > 72:
            history.popleft()
        previous = prior(history, stamp, size, fingerprint)
        smoke = None
        if previous is not None:
            smoke = specialist(current, previous[3])
            smoke.update(gap=difference(stamp, previous[0]), previous=previous[2])
        history.append((stamp, size, fingerprint, current))
        hit = result["smoke_probability"] >= bench.THRESHOLD
        output.append(
            dict(
                epoch=stamp,
                sha256=fingerprint,
                smokeynet=smoke,
                yolo11n=dict(
                    score=result["smoke_probability"],
                    response=hit,
                    box=result["box"] if hit else None,
                ),
                temporal=dict(
                    response=result["follow_up"],
                    box=result["follow_up_box"],
                    secondary=result["secondary_score"],
                    category=result["category"],
                    alarm=result["alarm"],
                    observation_issue=result.get("observation_issue"),
                ),
            )
        )
    return output


def cached(folder, sequence, run):
    path = folder / (sequence.key + ".json")
    flag = path.with_suffix(".sha256")
    if not flag.exists():
        return None
    check(not path.is_symlink() and not flag.is_symlink(), "Invalid result path")
    raw = path.read_bytes()
    check(encode(sha256(raw).hexdigest()) == flag.read_bytes(), "Damaged prediction")
    packet = json.loads(raw)
    rows = packet["rows"]
    check(
        packet["run"] == run
        and packet["id"] == sequence.key
        and [r["epoch"] for r in rows] == list(sequence.epochs)
        and all(set(ARMS) <= r.keys() for r in rows),
        "Mismatched sequence",
    )
    if sequence.video is None:
        check([r["sha256"] for r in rows] == list(sequence.hashes))
    return rows


def replay(folder, model_root, sequences, binding, workers):
    """One sealed packet per view. Publish the index only after every packet matches."""
    folder.mkdir(mode=0o700, exist_ok=True)
    private_folder(folder)
    seqs = sorted(sequences, key=lambda s: s.key)
    check(1 <= workers <= 8 and seqs and len({s.key for s in seqs}) == len(seqs))
    check(
        len({h for s in seqs for h in s.hashes}) == sum(len(s.hashes) for s in seqs),
        "Repeated source",
    )
    plan = dict(
        binding=binding,
        inputs=[s.identity() for s in seqs],
        recipe=recipe(any(s.video for s in seqs)),
        field_evidence=False,
        acceptance=False,
    )
    run = freeze(folder / "plan.json", plan)
    todo = [s for s in seqs if cached(folder, s, run) is None]
    if todo:
        check(not (folder / "index.json").exists(), "Incomplete frozen run")
        from concurrent.futures import as_completed

        with ProcessPoolExecutor(
            max_workers=workers,
            mp_context=get_context("spawn"),
            initializer=init,
            initargs=(model_root,),
        ) as pool:
            tasks = {
                pool.submit(predict, s): s
                for s in sorted(todo, key=lambda s: -len(s.epochs))
            }
            for i, job in enumerate(as_completed(tasks), 1):
                s = tasks[job]
                path = folder / (s.key + ".json")
                h = freeze(path, dict(id=s.key, run=run, rows=job.result()))
                freeze(path.with_suffix(".sha256"), h)
                print(f"Finished {len(seqs) - len(todo) + i}/{len(seqs)}", flush=True)
    packets = {s.key: cached(folder, s, run) for s in seqs}
    check(all(packets.values()))
    index = freeze(
        folder / "index.json",
        dict(run=run, views={k: digest(v) for k, v in packets.items()}),
    )
    return index, packets
