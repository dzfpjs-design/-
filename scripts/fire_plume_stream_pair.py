"""Pair two smoke detectors and an experimental image scorer on identical development JPEGs."""

from datetime import datetime, timedelta, timezone
import argparse
from pathlib import Path

from generic_agents import smoke_sequence as sequence
from scripts import fire_plume_external as clips
from scripts.fire_bench import PRIMARY, SECONDARY
from scripts.fire_interval_replay import LOCKS
from scripts.fire_refine_control import notify
from scripts.fire_refine_data import read, seal, require, checksum, code
from scripts.fire_wire_probe import source

REPORT = "1f9ea923ed6b44e52645a2a45f041d1e99cd8b47bfdb305b8f71a607f80e9eb9"


def scorer():
    from generic_agents.fire_compute import load_detector
    from generic_agents.smoke_detector import _decode

    model = load_detector("coreml")
    require((model.primary.digest, model.secondary.digest) == (PRIMARY, SECONDARY))
    cpu = None

    def score(raw):
        nonlocal cpu
        image = _decode(raw)
        p, box = model.primary(image)
        s, other = model.secondary(image)
        if abs(p - 0.5) <= 0.0001:
            cpu = cpu or load_detector("cpu")
            p, box = cpu.primary(image)
            s, other = cpu.secondary(image)
        return dict(primary=p, box=box, secondary=s, secondary_box=other)

    return score


def matching(rows, clock, key, folder, pin):
    records = read(folder, "result", pin)
    plan = read(folder, "plan", records["plan"])
    require(
        records["key"] == key
        and plan["primary"] == PRIMARY
        and plan["secondary"] == SECONDARY
    )
    require(plan["threshold"] == 0.5 and plan["provider"] == "coreml")
    baseline = records["rows"]
    require(
        [p["pts"] for p in baseline] == clock
        and all(p["frame"] == i for i, p in enumerate(baseline))
    )
    return [baseline[v["frame"]] for v in rows]


def pair(rows, baseline, replacements):
    require(len(rows) == len(baseline) > 0)
    require(
        [row["frame"] for row in replacements]
        == [
            r["frame"]
            for r, b in zip(rows, baseline, strict=True)
            if r["jpeg"] != b["jpeg"]
        ]
    )
    updates = iter(replacements)
    paired = []
    for r, b in zip(rows, baseline, strict=True):
        require(r["frame"] == b["frame"])
        p = b if b["jpeg"] == r["jpeg"] else next(updates)
        require((p["frame"], p["jpeg"]) == (r["frame"], r["jpeg"]))
        require(0 <= p["primary"] <= 1 and 0 <= p["secondary"] <= 1)
        paired.append((r, p))
    return paired


def refresh(clips_dir, folder, config, meta, missing):
    name = meta["sha256"]
    target = folder / (name + ".json")
    if not target.with_suffix(".done").exists():
        infer = scorer()
        refs = {p["frame"]: p for p in missing}
        scores = []
        for frame, t, raw, _ in clips.pictures(clips_dir, meta):
            if frame in refs:
                jpeg = checksum(raw)
                require(jpeg == refs[frame]["jpeg"] and t == refs[frame]["media"])
                scores.append(dict(frame=frame, jpeg=jpeg, **infer(raw)))
        require(len(scores) == len(missing))
        pin = seal(target, dict(policy=config, source=name, scores=scores))
        notify(target.with_suffix(".done"), pin)
    pin = target.with_suffix(".done").read_text()
    packet = read(folder, name, pin)
    require(packet["policy"] == config and packet["source"] == name)
    return packet["scores"], pin


def characterize(key, paired):
    # All times here are file-relative, never an ignition time or delivery time.
    times = {
        name: [] for name in ("primary", "second", "single", "matching", "repeated")
    }
    history = []
    last = -1.0
    for row, base in paired:
        t = row["media"]
        require(t > last and (history or t == 0))
        last = t
        frame = sequence.SmokeFrame(
            "archive",
            key,
            key,
            row["jpeg"],
            datetime(2000, 1, 1, tzinfo=timezone.utc) + timedelta(seconds=t),
            base["primary"],
            base["box"],
            base["secondary"],
            base["secondary_box"],
        )
        if frame.score >= 0.5:
            times["primary"].append(t)
        if frame.second_score >= 0.5:
            times["second"].append(t)
        candidate = clips.candidate(row)
        if candidate:
            times["single"].append(t)
            if (
                frame.box
                and sequence._WEAK_FLOOR <= frame.score < 0.5
                and sequence._aligned(frame.box, candidate)
            ):
                times["matching"].append(t)
                if sequence.assess_smoke(frame, history).needs_followup:
                    times["repeated"].append(t)
        history.append(frame)
    return {
        name: dict(count=len(hits), first=hits[0] if hits else None)
        for name, hits in times.items()
    }


def run(root, out):
    folder = out / "external"
    dest = out / "paired-clips"
    report = read(folder, "report", REPORT)
    pin = report["predictions"]
    plan = read(folder, "predictions", pin)["plan"]
    selected = read(folder, "policy", plan)
    require(
        selected["model"] == clips.MODEL
        and selected["limit"] == clips.LIMIT
        and selected["margin"] == clips.MARGIN
    )
    require(
        selected["code"] == code(*selected["code"])
        and selected["focus"] == checksum(Path(clips.focus.__file__).read_bytes())
    )
    saved = clips.restore_predictions(folder, plan, pin)
    archive = root / "网关逐帧复核"
    keys = {}
    for name, digest in LOCKS.items():
        for key, value in read(archive, Path(name).stem, digest).items():
            require(key not in keys)
            keys[key] = value
    names = sorted(k.split("/")[0] for k in keys if k.endswith("/source"))
    require(len(set(names)) == len(names) == 22)
    config = seal(
        dest / "policy.json",
        dict(
            reference=REPORT,
            pins=LOCKS,
            primary=PRIMARY,
            secondary=SECONDARY,
            scope="clip",
            sequence=checksum(Path(sequence.__file__).read_bytes()),
            scripts=code("fire_plume_stream_pair", "fire_wire_probe"),
            acceptance=False,
            field_evidence=False,
        ),
    )
    results = {}
    corrections = {}
    for name in names:
        meta, _, clock = source(root / "FIRESENSE", name)
        rows = saved[meta["sha256"]]
        require(
            [(v["frame"], v["media"]) for v in rows]
            == list(clips.cadence(clock, meta["time_base"]))
        )
        expected = report["firesense"][meta["file"]]
        require(dict(**clips.responses(rows), category=name[:3]) == expected)
        key = name + "/source"
        base = matching(rows, clock, meta["sha256"], archive / key, keys[key])
        missing = [r for r, b in zip(rows, base, strict=True) if r["jpeg"] != b["jpeg"]]
        updates = []
        if missing:
            updates, corrections[name] = refresh(
                root / "FIRESENSE", dest, config, meta, missing
            )
        paired = pair(rows, base, updates)
        results[name] = dict(
            samples=len(rows),
            rescored=len(updates),
            responses=characterize(meta["sha256"], paired),
        )
    return seal(
        dest / "result.json",
        dict(policy=config, results=results, corrections=corrections),
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path)
    parser.add_argument("out", type=Path)
    print(run(**vars(parser.parse_args())))
