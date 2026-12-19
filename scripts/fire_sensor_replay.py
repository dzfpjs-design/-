"""Separate long-edge scaling from detector grid position with unchanged pixels and weights."""
import argparse
from datetime import datetime, timezone
import json
from pathlib import Path
from time import perf_counter

import numpy as np

from generic_agents.fire_compute import load_detector
from generic_agents.fire_inference_worker import _score
from generic_agents.fire_visibility import inspect_frames
from generic_agents.fire_watch_focus import location, review_cue
from scripts.fire_bench import PRIMARY, SECONDARY
from scripts.fire_sensor_size import inputs, digest, seal, checked, require, INDEX, PROFILES

PHOTOS = "7cb07b025af423a5ffea7a7051f6d87220fd329e92ac42ec470b558938c5a733"
SHIFTS = (-16, -8, -4, -2, 2, 4, 8, 16)


class Offset:
    """Change only the vertical position inside the existing constant border."""
    def __init__(self, session, delta):
        self.session, self.delta = session, delta

    def run(self, outputs, feed):
        (key, tensor), = feed.items()
        d = self.delta
        require(d in SHIFTS and tensor.ndim == 4 and tensor.shape[:2] == (1, 3))
        border = np.float32(114) / np.float32(255)
        require(np.all(tensor[:, :, :abs(d), :] == border)
                and np.all(tensor[:, :, -abs(d):, :] == border))
        prediction, = self.session.run(outputs, {key: np.roll(tensor, d, axis=2)})
        shifted = prediction.copy()
        shifted[:, 1] -= d
        return [shifted]


def inspect(detector, raw, delta, stamp):
    frames = [(datetime.fromtimestamp(stamp, timezone.utc), raw)]
    context = dict(scope_id="archive", source_id="paired", view_id="still", threshold=.5)
    heads = detector.primary, detector.secondary
    sessions = [head.model for head in heads]
    try:
        if delta:
            for head in heads:
                head.model = Offset(head.model, delta)
        start = perf_counter()
        result, = inspect_frames(_score(detector, frames, context), frames)
        elapsed = (perf_counter()-start)*1000
    finally:
        for head, session in zip(heads, sessions, strict=True):
            head.model = session
    require(result["secondary_score"] is not None)
    box = location(result, .5)
    if (not box and result["category"] == "weak" and result["visibility"] == "detail"
            and result.get("observation_issue") in (None, "single_frame") and not result.get("signal_missing")):
        box = review_cue(dict(result, threshold=.5))
    return dict(primary=result["smoke_probability"], secondary=result["secondary_score"],
                box=result["box"], other=result["secondary_box"], cue=box,
                alarm=result["alarm"], weak=result["category"] == "weak",
                visibility=result["visibility"], ms=round(elapsed, 4))


def batches(root, folder):
    _, _, rows, _ = inputs(root)
    index = json.loads(checked(folder / "index.json", PHOTOS))
    method = json.loads(checked(folder / "protocol.json", index["protocol"]))
    require(method["index"] == INDEX)
    for row, pin in zip(rows, index["files"], strict=True):
        base = folder / "photos" / row["key"]
        item = json.loads(checked(base / "record.json", pin))
        require(item["protocol"] == index["protocol"] and row["key"] == item["key"])
        yield row, item, base


def replay(root, folder):
    model = load_detector("coreml")
    require([model.primary.digest, model.secondary.digest] == [PRIMARY, SECONDARY])
    directory = folder / "scores"
    protocol = seal(directory / "method.json", dict(photos=PHOTOS, index=INDEX,
                    models=[PRIMARY, SECONDARY], shifts=SHIFTS, threshold=.5,
                    script=digest(Path(__file__).read_bytes())))
    results = []
    for row, item, base in batches(root, folder):
        out = directory / (row["key"]+".json")
        if not out.exists():
            scores = {}
            for name in PROFILES:
                original = checked(base / (name+".jpg"), item["images"][name]["sha"])
                normal = inspect(model, original, 0, 0)
                scores[name] = normal
                if name == "normal":
                    require(all(abs(normal[k]-row[name][k]) < 1e-4 for k in ("primary", "secondary")))
                    require(normal["alarm"] == row[name]["alarm"])
                if row["cohort"] == "marked" and 0 <= row["t"] <= 60:
                    scores[name]["phases"] = [inspect(model, original, d, 0) for d in SHIFTS]
            seal(out, dict(protocol=protocol, key=row["key"], scores=scores))
        data = out.read_bytes()
        result = json.loads(data)
        require(result["protocol"] == protocol and result["key"] == row["key"])
        results.append(digest(data))
        if len(results) % 100 == 0:
            print("predictions", len(results), flush=True)
    print("scores", seal(directory / "index.json", dict(protocol=protocol, scores=results)))


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("root", type=Path)
    cli.add_argument("folder", type=Path)
    args = cli.parse_args()
    replay(args.root.resolve(), args.folder)
