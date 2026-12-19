"""Private offline inspection, separate from the business workbench."""

import argparse
import json
import os
from datetime import datetime, timezone
from io import BytesIO
from pathlib import Path

import numpy as np
from PIL import Image, ImageFilter
from pyproj import Transformer

from scripts.fire_occurrence import INPUTS
from scripts.fire_occurrence_source import LABELS, digest, verified_json


def load(root, entry, shape):
    path = root / entry["file"]
    if not path.resolve().is_relative_to(root.resolve()):
        raise ValueError("Bad asset path")
    blob = path.read_bytes()
    if digest(blob) != entry["sha256"]:
        raise ValueError("Scene bytes changed")
    data = np.load(BytesIO(blob), allow_pickle=False)
    if data.shape != shape:
        raise ValueError("Misaligned scene")
    return data


def plot(scene, point):
    if not point:
        return None
    project = Transformer.from_crs(4326, scene["epsg"], always_xy=True)
    x, y = project.transform(point["lon"], point["lat"])
    left, _, _, top = scene["bounds"]
    return [round((x - left) / 20, 1), round((top - y) / 20, 1)]


def render(root, scene, label, case, out):
    from generic_agents.fire_fusion import _distance

    key = case["key"]
    # As in the existing perimeter inspection, show the same two spectral bands.
    for i, frame in enumerate(load(root, scene, (2, 512, 512, 3))):
        a, b = np.moveaxis(frame[..., :2].astype(np.float32), -1, 0)
        colors = np.clip(np.stack([0.3 * b + 0.3 * a, a, b], axis=2) * 0.06375, 0, 255).astype(np.uint8)
        Image.fromarray(colors).save(out / f"{key}-{i}.webp", quality=90)
    mask = Image.fromarray((load(root, label, (512, 512)) == 1).astype(np.uint8) * 255)
    edge = Image.fromarray(
        np.asarray(mask.filter(ImageFilter.MaxFilter(3)))
        - np.asarray(mask.filter(ImageFilter.MinFilter(3)))
    )
    overlay = Image.new("RGBA", mask.size, (151, 255, 156, 0))
    overlay.putalpha(edge)
    overlay.save(out / f"{key}.png")
    events = []
    for p in case["prior"] + case["points"]:
        loc = plot(scene, p)
        if not all(0 <= v <= 512 for v in loc):
            raise ValueError("Hotspot outside scene")
        dist = _distance(case["initial"], p["lat"], p["lon"]) if case["initial"] else None
        events.append(
            dict(
                xy=loc,
                t=p["t"],
                radius=round(np.hypot(p["scan"], p["track"]) * 500, 1),
                distance=None if dist is None else round(dist),
                platform={"N": "Suomi NPP"}.get(p["satellite"], p["satellite"]),
                light="日间" if p["daylight"] == "D" else "夜间",
            )
        )
    return dict(
        key=key,
        name=case["name"],
        ref=case["identifier"],
        start=case["start"],
        end=case["end"],
        cutoff=case["cutoff"],
        parent=bool(case["parent"]),
        prior=bool(case["prior"]),
        active=bool(case["points"]),
        dates=[f["utc"][:10] for f in scene["frames"]],
        heat=events,
        initial=plot(scene, case["initial"]),
        mapped=plot(scene, case["mapped"]),
        gap=case["initial_gap"],
        currentGap=case["mapped_gap"],
        advisory=case["advisory"],
        early=case["onset_supported"],
        priorAdvisory=case["prior_advisory"],
    )


def write(research, root, pin):
    result = verified_json(root / "observations.json", pin)
    folder = root / "evidence"
    folder.mkdir(mode=0o700, exist_ok=True)
    perimeter = research / "火场边界"
    inputs = {s["key"]: s for s in verified_json(perimeter / "inputs.json", INPUTS)}
    labels = {s["key"]: s for s in verified_json(perimeter / "labels.json", LABELS) if s["usable"]}
    cases = [render(perimeter, inputs[c["key"]], labels[c["key"]], c, folder) for c in result["events"]]
    if len(cases) != len(labels) or {c["key"] for c in cases} != set(labels):
        raise ValueError("Incomplete review")
    cases.sort(key=lambda c: (c["parent"], not c["early"], not bool(c["heat"]), -c["start"]))
    pair = result["views"]["pair"]
    for view in pair["views"].values():
        frame = research / "远景烟羽解码训练-1218/data/timeline" / (view["digest"] + ".watch.jpg")
        data = frame.read_bytes()
        if digest(data) != view["watch"]:
            raise ValueError("Camera frame changed")
        (folder / (view["watch"] + ".jpg")).write_bytes(data)
        view["time"] = datetime.fromtimestamp(view["alarm"], timezone.utc).strftime("%H:%M:%S")
    raw = json.dumps(dict(cases=cases, pair=pair), allow_nan=False, separators=(",", ":")).replace(
        "<", r"\u003c"
    )
    html = Path(__file__).with_suffix(".html").read_text().replace("/*DATA*/null", raw)
    output = root / "火情与观测核对.html"
    temp = output.with_suffix(".part")
    temp.write_text(html)
    temp.replace(output)
    print(len(cases), digest(output.read_bytes()))


if __name__ == "__main__":
    os.umask(0o077)
    parser = argparse.ArgumentParser()
    parser.add_argument("research", type=Path)
    parser.add_argument("root", type=Path)
    parser.add_argument("pin")
    write(**vars(parser.parse_args()))
