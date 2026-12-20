"""Replay an advancing status strip from a pinned development capture, with real model weights."""

from datetime import datetime, timezone
from hashlib import sha256
from io import BytesIO
import argparse
import json
from pathlib import Path
from scripts import fire_projectx_clock as clock
from scripts.fire_blind_infer import check, freeze


def prepare(folder, out):
    import numpy as np

    clock.prepare(out)
    items = clock.records(folder)
    first = clock.cached_video(folder, items[0])
    grid = clock.Grid(next(clock.stream(first))[2])
    sample = items[1]
    body = []
    packet = []
    for n, frame, strip in clock.stream(clock.cached_video(folder, sample)):
        if n < 288:
            continue
        if n > 296:
            break
        image = frame.to_image()
        body.append(sha256(np.array(image)[:1054].tobytes()).hexdigest())
        observation = grid.read(strip)
        if observation:
            buf = BytesIO()
            image.save(buf, format="JPEG", quality=95)
            pin = clock.save(out / f"{n}.jpg", buf.getvalue())
            packet.append([n, observation[0], pin])
    check(len(set(body[1:-1])) == 1 and len(set(body)) == 3)
    check([v[0] for v in packet] == [288, 289, 290, 291, 292, 294, 295, 296])
    check(len(set(v[2] for v in packet)) == len(packet))
    freeze(out / "source.json", dict(source=sample["raw"], packet=packet, body=body))


def score(out):
    from generic_agents.fire_inference_worker import _score
    from scripts import fire_blind_infer as runner, fire_bench as bench

    path = out / "source.json"
    source = json.loads(path.read_bytes())
    cfg = json.loads(
        (Path.home() / ".config/generic-agents/smoke-runtime.json").read_bytes()
    )
    model = bench.SmokeDetector(
        cfg["GA_SMOKE_PRIMARY_ONNX"],
        cfg["GA_SMOKE_SECONDARY_ONNX"],
        primary_sha256=bench.PRIMARY,
        secondary_sha256=bench.SECONDARY,
    )
    data = []
    for n, stamp, h in source["packet"]:
        image = (out / f"{int(n)}.jpg").read_bytes()
        check(sha256(image).hexdigest() == h)
        data.append((datetime.fromisoformat(stamp).replace(tzinfo=timezone.utc), image))
    # The UTC marker is a fixed offset for within-clip deltas only.
    context = dict(
        scope_id="offline", source_id="archive", view_id="strip", threshold=0.5
    )
    packet = _score(model, data, dict(**context, _check_pairs=True))
    rows = [
        dict(
            n=x[0],
            primary=row["smoke_probability"],
            alarm=row["alarm"],
            issue=row["observation_issue"],
            pair=row.get("pair_aligned"),
        )
        for x, row in zip(source["packet"], packet, strict=True)
    ]
    check(all(row["alarm"] == (row["primary"] >= 0.5) for row in rows))
    freeze(
        out / "worker.json",
        dict(
            source=sha256(path.read_bytes()).hexdigest(),
            results=rows,
            detector=runner.recipe(False),
            acceptance=False,
            field_evidence=False,
        ),
    )
    print(
        "Primary alerts",
        sum(r["alarm"] for r in rows),
        "stalled",
        [r["n"] for r in rows if r["issue"] == "frozen"],
    )
    check([r["n"] for r in rows if r["issue"] == "frozen"] == [291, 292, 294, 295])
    check(rows[2]["pair"] is False and rows[4]["pair"] is False)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    parser.add_argument("--prepare", type=Path)
    args = parser.parse_args()
    if args.prepare:
        prepare(args.prepare, args.output)
    else:
        score(args.output)
