"""One FLAME 2 prescribed burn (Chen et al., 10.21227/swyw-6j78, CC BY 4.0).

Offline workload only. The published flags mean fire in either channel and
smoke covering >=50% of the RGB frame. Pairs have no trusted georeference,
radiometric temperature, subsecond synchronization or pixel registration.
"""
import argparse
from collections import Counter
import json
from pathlib import Path

import cv2
import numpy as np

from generic_agents.fire_compute import load_detector
from generic_agents.smoke_detector import _decode
from scripts.fire_bench import PRIMARY, SECONDARY
from scripts.fire_feature_maps import checked, digest, seal
from scripts.fire_flame_pairs import CHANNELS, DIRECTORY, MARKS, samples
from scripts.fire_prior_cues import require
from scripts.fire_sensor_replay import inspect

PAIRS = "85965b9d7f864c7902f21e9bb03f7408fd8304ccd06bfa90f0f80e718fda6128"
LABELS = {"NN": 132, "YN": 72, "YY": 76}
SIDE = 254
WINDOW = 31
CONTRAST = 60
MIN_AREA = 4
MAX_AREA = SIDE * SIDE // 20


def bright_regions(bgr):
    """Count small, locally bright regions in a display palette. No flame decision."""
    require(bgr.shape == (SIDE, SIDE, 3) and bgr.dtype == np.uint8)
    gray = cv2.cvtColor(bgr, cv2.COLOR_BGR2GRAY).astype(np.float32)
    mean = cv2.blur(gray, (WINDOW, WINDOW), borderType=cv2.BORDER_REFLECT_101)
    mask = (gray - mean > CONTRAST).astype(np.uint8)
    _, _, stats, _ = cv2.connectedComponentsWithStats(mask, connectivity=8)
    areas = stats[1:, cv2.CC_STAT_AREA]
    return int(np.count_nonzero((MIN_AREA <= areas) & (areas <= MAX_AREA)))


def archive(root):
    pins = json.loads(checked(root / "pairs.json", PAIRS))
    plan = json.loads(checked(root / "plan.json", pins["protocol"]))
    windows = samples(checked(root / "labels.txt", MARKS))
    require(plan["directory"] == DIRECTORY and plan["labels"] == MARKS)
    require(plan["windows"] == {str(k): v for k, v in windows.items()})
    require(pins["groups"].keys() == plan["windows"].keys())
    require(Counter(code for codes in windows.values() for code in codes) == LABELS)
    for start, codes in windows.items():
        group = pins["groups"][str(start)]
        require(set(group) == set(CHANNELS) and all(len(group[c]) == len(codes) for c in CHANNELS))
        batch = []
        for offset, label in enumerate(codes):
            frame = start + offset
            hashes = [group[c][offset] for c in CHANNELS]
            rgb, thermal = [checked(root / c / f"{frame}.jpg", pin)
                            for c, pin in zip(CHANNELS, hashes, strict=True)]
            view, palette = _decode(rgb), _decode(thermal)
            require(view.shape == palette.shape == (SIDE, SIDE, 3))
            pixels = [digest(p.tobytes()) for p in (view, palette)]
            require(pixels[0] != pixels[1])
            batch.append((dict(frame=frame, label=label, jpeg=hashes, pixels=pixels,
                               bright=bright_regions(palette)), rgb))
        yield str(start), batch


def counts(rows):
    """Alarm, weak and bright_only are disjoint by construction."""
    alarms = weak = bright = bright_only = cue = secondary = 0
    for item in rows:
        result = item["rgb"]
        p, s = result["primary"], result["secondary"]
        require(0 <= p <= 1 and 0 <= s <= 1)
        require(result["alarm"] is (p >= .5))
        require(result["weak"] is (p < .5 and (p >= .2 or s >= .5)))
        alarms += result["alarm"]
        weak += result["weak"]
        secondary += s >= .5
        cue += bool(result["cue"])
        if item["bright"] > 0:
            bright += 1
            bright_only += not (result["alarm"] or result["weak"])
    return dict(frames=len(rows), alarm=alarms, weak=weak, secondary=secondary, cue=cue,
                bright=bright, bright_only=bright_only, review_union=alarms + weak + bright_only)


def summarize(rows):
    require(Counter(row["label"] for row in rows) == LABELS)
    require(len({row["frame"] for row in rows}) == len(rows))
    duplicates = {}
    for key in ("jpeg", "pixels"):
        rgb, thermal = [set(row[key][i] for row in rows) for i in range(2)]
        duplicates[key] = dict(RGB=len(rows) - len(rgb), Thermal=len(rows) - len(thermal),
                               pairs=len(rows) - len({tuple(row[key]) for row in rows}),
                               cross=len(rgb & thermal))
    latency = [r["rgb"]["ms"] for r in rows]
    return dict(burns=1, windows=35, side=SIDE, duplicates=duplicates, total=counts(rows),
                labels={k: counts([r for r in rows if r["label"] == k]) for k in LABELS},
                rgb_ms_p50_p95=np.percentile(latency, (50, 95)).round(3).tolist())


def protocol():
    return dict(source=PAIRS, models=[PRIMARY, SECONDARY], backend="coreml", threshold=.5,
                window=WINDOW, contrast=CONTRAST, area=[MIN_AREA, MAX_AREA],
                script=digest(Path(__file__).read_bytes()),
                inference=digest(Path(__file__).with_name("fire_sensor_replay.py").read_bytes()))


def rows_for(batch, block, method):
    require(block["method"] == method)
    for (item, _), record in zip(batch, block["items"], strict=True):
        require(item == record["source"])
        yield dict(**item, rgb=record["rgb"])


def replay(root, output):
    detector = load_detector("coreml")
    require([detector.primary.digest, detector.secondary.digest] == [PRIMARY, SECONDARY])
    method = seal(output / "method.json", protocol())
    pins, rows = {}, []
    for anchor, batch in archive(root):
        path = output / f"{anchor}.json"
        if not path.exists():
            # Each archive image has empty history. Zero is a placeholder, never a capture time.
            items = [dict(source=src, rgb=inspect(detector, rgb, 0, 0)) for src, rgb in batch]
            seal(path, dict(method=method, items=items))
        data = path.read_bytes()
        rows.extend(rows_for(batch, json.loads(data), method))
        pins[anchor] = digest(data)
        print("pairs", len(rows), flush=True)
    return seal(output / "index.json", dict(method=method, blocks=pins, report=summarize(rows)))


def verify(root, output, pin):
    index = json.loads(checked(output / "index.json", pin))
    require(json.loads(checked(output / "method.json", index["method"])) == protocol())
    rows = []
    for anchor, batch in archive(root):
        raw = checked(output / f"{anchor}.json", index["blocks"][anchor])
        rows.extend(rows_for(batch, json.loads(raw), index["method"]))
    report = summarize(rows)
    require(len(index["blocks"]) == report["windows"] and report == index["report"])
    return report


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--verify", help="Recheck sealed index SHA-256 without invoking either model.")
    args = parser.parse_args()
    if args.verify:
        print(json.dumps(verify(args.root, args.output, args.verify), sort_keys=True))
    else:
        print("index", replay(args.root, args.output))
