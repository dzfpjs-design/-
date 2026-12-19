"""Additional previously opened camera controls. No event labels, fit, or live routes."""

import argparse
from concurrent.futures import ThreadPoolExecutor
from io import BytesIO
import json
from pathlib import Path
import time

from scripts.fire_bench import _read, PRIMARY, SECONDARY
from scripts.fire_feature_maps import checked, seal, store
from scripts.fire_prior_cues import require

ARCHIVE = "e48c3379e7a454b32ac1cf3221358a72023069093b5f46b95f8fb66550841f55"
COUNTS = {
    "reserved": 1440,
    "near": 360,
    "coast": 360,
    "ihvy-n": 1440,
    "chino-n": 1440,
    "signal-n": 1440,
    "sedgwick-n": 1438,
}


def source(root):
    data = json.loads(checked(root / "辅助烟羽定位" / "frames.json", ARCHIVE))
    rows = data["rows"]
    require(len({r["key"] for r in rows}) == len(rows) == 12685)
    result = {}
    for key, n in COUNTS.items():
        seq = sorted((r for r in rows if r["part"] == key), key=lambda r: r["stamp"])
        require(
            len(seq) == n
            and len({r["group"] for r in seq}) == 1
            and len({r["stamp"] for r in seq}) == n
        )
        result[key] = [
            {k: r[k] for k in ("file", "key", "stamp", "group")} for r in seq
        ]
    return result


def encode(folder, root, entry):
    from scripts.fire_gateway_keyframes import keyframe
    from generic_agents.instance_live_video_runner import picture
    from PIL import Image

    raw = _read(root, dict(file=entry["file"], sha256=entry["key"]))
    with Image.open(BytesIO(raw)) as frame:
        decoded, packet = keyframe(frame.convert("RGB"))
    data = picture(decoded)
    with Image.open(BytesIO(data)) as image:
        size = list(image.size)
    digest = store(folder / (entry["key"] + ".jpg"), data)
    return dict(
        digest=entry["key"],
        watch=digest,
        group=entry["group"],
        stamp=entry["stamp"],
        size=size,
        packet=packet,
    )


def camera(root, dest):
    import av

    require(av.__version__ == "16.1.0")
    sources = source(root.resolve())
    parts = {}
    with ThreadPoolExecutor(6) as pool:
        for key, rows in sources.items():
            folder = dest / key
            index = []
            for start in range(0, len(rows), 60):
                file = folder / (str(start) + ".json")
                batch = rows[start : start + 60]
                if file.is_file():
                    decoded = json.loads(file.read_bytes())
                    for item, original in zip(decoded, batch, strict=True):
                        require(
                            item["digest"] == original["key"]
                            and item["stamp"] == original["stamp"]
                            and item["group"] == original["group"]
                        )
                        checked(folder / (item["digest"] + ".jpg"), item["watch"])
                else:
                    decoded = list(
                        pool.map(
                            lambda entry: encode(folder, root.resolve(), entry), batch
                        )
                    )
                seal(file, decoded)
                index.extend(decoded)
            require(len({r["watch"] for r in index}) == len(rows))
            parts[key] = seal(
                folder / "index.json", dict(archive=ARCHIVE, sequence=index)
            )
            notify(folder / "ready", parts[key])
            print(key, len(index), parts[key], flush=True)
    print(seal(dest / "inputs.json", dict(source=ARCHIVE, parts=parts)), flush=True)


def notify(file, digest):
    store(file, digest.encode("ascii"))


def sequence(folder, timeout=0):
    deadline = time.monotonic() + timeout
    while not (folder / "ready").exists() and time.monotonic() < deadline:
        time.sleep(2)
    pin = (folder / "ready").read_text()
    data = json.loads(checked(folder / "index.json", pin))
    require(data["archive"] == ARCHIVE)
    return data["sequence"], pin


def baseline(dest, timeout):
    from scripts.fire_camera_jpeg import detector, probe

    model = detector()
    manifest = {}
    for key, n in COUNTS.items():
        folder = dest / key
        rows, pin = sequence(folder, timeout)
        require(len(rows) == n)
        path = folder / "baseline.json"
        done = folder / "baseline.done"
        if done.exists():
            digest = done.read_text()
            record = json.loads(checked(path, digest))
            require(record["input"] == pin and len(record["values"]) == n)
        else:
            model._history.clear()
            values = []
            for i, r in enumerate(rows):
                data = checked(folder / (r["digest"] + ".jpg"), r["watch"])
                value = probe(model, r["group"], r["stamp"], data, 72)
                value.pop("elapsed_ns")
                values.append(value)
                if (i + 1) % 240 == 0:
                    print(key, i + 1, flush=True)
            digest = seal(
                path, dict(input=pin, models=[PRIMARY, SECONDARY], values=values)
            )
            notify(done, digest)
        manifest[key] = digest
    print(seal(dest / "base.json", manifest), flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("root", type=Path)
    parser.add_argument("out", type=Path)
    parser.add_argument("--baseline", action="store_true")
    parser.add_argument("--wait", type=int, default=0)
    args = parser.parse_args()
    if args.baseline:
        baseline(args.out, args.wait)
    else:
        camera(args.root, args.out)
