"""Causal, offline archive replay. No camera connection, new alarm or dispatch."""

import argparse
from hashlib import sha256
import json
from pathlib import Path
import time

import cv2
import onnxruntime as ort

from generic_agents import smoke_fixed_view as view, smoke_detector as detector
from generic_agents.smoke_sequence import _unit, _box
from scripts import fire_burst_sources as archive, fire_canopy as net
from scripts.fire_blind_infer import digest, freeze, check
from scripts.fire_opening_burden import weak


def target(row):
    check(_unit(row["primary"]) and _unit(row["secondary"]))
    check(type(row["alarm"]) is bool and row["alarm"] == (row["primary"] >= 0.5))
    return not row["alarm"] and weak(row["primary"], row["secondary"])


def validate(top):
    if top is not None:
        check(type(top) is list and len(top) == 2 and _unit(top[0]) and _box(top[1]))


def predict(cache, recipe, key, image, infer):
    path = cache / (key + ".json")
    if not path.exists():
        start = time.monotonic()
        detections = infer(image)
        top = detections[0] if detections else None
        validate(top)
        value = dict(
            recipe=recipe,
            key=key,
            top=top,
            ms=round((time.monotonic() - start) * 1000, 3),
        )
        freeze(path, dict(value=value, checksum=digest(value)))
    check(not path.is_symlink() and path.is_file())
    record = json.loads(path.read_bytes())
    value = record["value"]
    check(
        record["checksum"] == digest(value)
        and value["recipe"] == recipe
        and value["key"] == key
    )
    validate(value["top"])
    return value


def sequence(pairs, cache, recipe, infer):
    previous = None
    seen = set()
    for r, raw in pairs:
        key = r["jpeg"]
        check(sha256(raw).hexdigest() == key)
        img = detector._decode(raw)
        location = view.CameraView(observation=None, details=(), **view.landmarks(img))
        # A comparison failure splits the track, even on a frame with no candidates.
        stable = previous is not None and bool(view.same_background(location, previous))
        current = location.pixels_sha256
        candidate = predict(cache, recipe, key, img, infer) if target(r) else None
        yield dict(
            **r,
            stable=stable,
            scene=current.hex(),
            repeat=current in seen,
            expert=candidate["top"] if candidate else None,
            ms=candidate["ms"] if candidate else None,
        )
        previous = location
        seen.add(current)


def groups(root, previous, kind):
    if kind == "video":
        for name, meta, items in archive.exposures(root, previous):
            yield name, archive.frames(root, meta, items)
    else:
        from scripts import fire_burst_fog

        check(kind == "fog")
        for name, rows in sorted(fire_burst_fog.load(root).items()):
            yield name, archive.ordered(rows)


def run(root, previous, out, kind):
    folder = out / kind
    cache = folder / "expert"
    cache.mkdir(parents=True, exist_ok=True)

    def checksum(path):
        return sha256(Path(path).read_bytes()).hexdigest()

    modules = [archive, view, detector, net]
    if kind == "fog":
        from scripts import fire_burst_fog

        modules.append(fire_burst_fog)
    plan = dict(
        inputs=kind,
        policy=checksum(__file__),
        source={m.__name__: checksum(m.__file__) for m in modules},
        detector=net.MODELS["raccoon"],
        cv=cv2.__version__,
        runtime=ort.__version__,
        acceptance=False,
        field_evidence=False,
    )
    freeze(folder / "plan.json", plan)
    recipe = digest(plan)
    cv2.setNumThreads(1)

    def infer(img):
        return net.detect(net.load(root / net.HOME / "权重", "raccoon"), img)

    index = {}
    total = 0
    for name, pairs in groups(root, previous, kind):
        check(name.isalnum() and name not in index)
        rows = list(sequence(pairs, cache, recipe, infer))
        data = dict(recipe=recipe, name=name, rows=rows)
        freeze(folder / (name + ".json"), data)
        index[name] = digest(data)
        total += len(rows)
        print(name, len(rows), sum(target(r) for r in rows), flush=True)
    check((len(index), total) == ((22, 2865) if kind == "video" else (20, 3600)))
    freeze(folder / "index.json", dict(recipe=recipe, groups=index))
    print(kind, total, digest(dict(recipe=recipe, groups=index)))


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    for field in ("root", "prior", "out"):
        cli.add_argument(field, type=Path)
    cli.add_argument("kind", choices=("video", "fog"))
    args = cli.parse_args()
    run(args.root, args.prior, args.out, args.kind)
