"""Replay an annotated smoke miss up to the first overlay. No network or database."""
import argparse
from collections import Counter
from datetime import datetime, timedelta, timezone
from fractions import Fraction
from hashlib import sha256
import json
from pathlib import Path

from scripts.fire_alert_video import checked, save
from scripts.fire_repeat_evidence import END
from scripts.fire_wire_compare import offsets
from scripts.fire_wire_probe import source


def score(detector, photos, ticks, indices, first, key):
    from generic_agents.fire_inference_worker import _score
    from generic_agents.fire_media_clock import Capture, Timeline
    epoch = datetime(2020, 1, 1, tzinfo=timezone.utc)
    clock = Timeline()
    window = dict(segment=key, batch=0)
    context = dict(scope_id=key, source_id=key, view_id=key, threshold=.5, _segment=window)
    trace = []
    cuts = [0, *range(first, len(indices), 5), len(indices)]
    for left, right in zip(cuts, cuts[1:]):
        batch = Capture()
        for i in indices[left:right]:
            batch.append((epoch + timedelta(microseconds=ticks[i]), photos[i]))
            batch.media.append((ticks[i], i + 1))
        window["batch"] += 1
        clock.before(batch, window)
        results = _score(detector, batch, context)
        window["history"] = json.loads(json.dumps(results[-1].pop("_next_window")))
        clock.after(batch, results, window)
        for i, r in zip(indices[left:right], results, strict=True):
            if r.get("comparison_failed") or r["alarm"] != (r["smoke_probability"] >= .5):
                raise ValueError("Unexpected inference failure")
            matched = r.get("temporal_review")
            trace.append(dict(frame=i, batch=window["batch"], alarm=r["alarm"],
                              follow=r["follow_up"], match=matched,
                              issue=r.get("observation_issue"), visibility=r.get("visibility"),
                              changed=r.get("view_changed", False)))
    if any(clock.data[k] for k in ("missing", "gaps", "resets", "withheld")):
        raise ValueError("Broken media clock")
    return dict(first=first, trace=trace, counts={k: any(r[k] for r in trace)
                                                 for k in ("alarm", "follow", "match")})


def run(folder, dest):
    from scripts import fire_lens_detect
    from scripts.fire_interval_replay import LOCKS
    fire_lens_detect.init()
    entry, _, pts = source(folder.parent / "FIRESENSE", "pos05")
    scale = Fraction(entry["time_base"])
    clips = {}
    ticks = [round((t - pts[0]) * scale * 1_000_000) for t in pts]
    for kind in ("source", "relay"):
        key = "pos05/" + kind
        pin, = (v for lock, seal in LOCKS.items()
                for name, v in json.loads(checked(folder / lock, seal)).items() if name == key)
        data = json.loads(checked(folder / key / "result.json", pin))
        if (entry["sha256"] != data["key"] or [r["pts"] for r in data["rows"]] != pts
                or any(i != r["frame"] for i, r in enumerate(data["rows"]))):
            raise ValueError("Source mismatch")
        photos = [checked(folder / key / f"{i:06d}.jpg", row["jpeg"])
                  for i, row in enumerate(data["rows"][:END["pos05"]])]
        paths = [score(fire_lens_detect.pair, photos, ticks, seq, first, pin)
                 for seq in offsets(pts[:len(photos)], scale) for first in range(1, 6)]
        counts = Counter(runs=len(paths))
        for path in paths:
            counts.update(path["counts"])
        clips[kind] = dict(paths=paths, counts=counts, pin=pin)
        print(kind, counts)
    print(save(dest, dict(clips=clips, end=END, field_evidence=False, blind=False,
                          acceptance=False, simulated_arrival=True,
                          script=sha256(Path(__file__).read_bytes()).hexdigest())))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("archive", type=Path)
    parser.add_argument("target", type=Path)
    args = parser.parse_args()
    run(args.archive, args.target)
