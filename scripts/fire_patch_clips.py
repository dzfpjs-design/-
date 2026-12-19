"""Offline GWFP v4 clip decoding and fixed dual-model replay, independent of the challenger."""

import argparse
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from io import BytesIO
import json
from pathlib import Path

from scripts.fire_feature_maps import checked, digest, seal, store
from scripts.fire_patch_fog_source import (
    name,
    select_pairs,
    catalog,
    validate,
    CATALOG,
    FROZEN,
)
from scripts.fire_prior_cues import require

INDEX = "eb0cbdc8ef49219c2638996c682b4f564e4c6ae59e83c492f6febb69e069f9d3"
COUNT = 180


def clips(folder):
    checked(folder / "frozen.json", FROZEN)
    items = json.loads(checked(folder / "fog" / "index.json", INDEX))["items"]
    selected = select_pairs(catalog(checked(folder / "gwfp4-central.bin", CATALOG)))
    require(
        [entry["item"] for entry in items] == [v for pair in selected for v in pair]
    )
    require(len({r["video"] for r in items}) == len(items))
    return items


def decode(root, entry):
    import av
    from generic_agents.instance_live_video_runner import picture
    from PIL import Image

    item = entry["item"]
    path = root / name(item)
    raw = checked(path / "video.mp4", entry["video"])
    validate(raw, item)
    dest = path / "decoded.json"
    if dest.exists():
        return verify_decode(path, entry)
    rows = []
    with av.open(
        BytesIO(raw), mode="r", format="mp4", options={"protocol_whitelist": "pipe"}
    ) as container:
        (stream,) = container.streams.video
        require(stream.frames == COUNT and 0 < stream.width * stream.height <= 16000000)
        stream.thread_count = 2
        for i, frame in enumerate(container.decode(stream)):
            require(
                i < COUNT
                and frame.pts is not None
                and (not rows or frame.pts > rows[-1]["pts"])
            )
            image = picture(frame)
            with Image.open(BytesIO(image)) as decoded:
                size = list(decoded.size)
            sha = store(path / f"{i}.jpg", image)
            # A minute is a replay step; PTS belongs to the time-lapse, not the incident.
            rows.append(
                dict(
                    i=i,
                    stamp=60 * i,
                    group=name(item),
                    size=size,
                    watch=sha,
                    pts=frame.pts,
                )
            )
    require(len(rows) == COUNT)
    return seal(dest, dict(video=entry["video"], rows=rows))


def verify_decode(path, entry):
    raw = (path / "decoded.json").read_bytes()
    data = json.loads(raw)
    require(data["video"] == entry["video"] and len(data["rows"]) == COUNT)
    for i, row in enumerate(data["rows"]):
        require(
            row["i"] == i
            and row["group"] == name(entry["item"])
            and row["stamp"] == 60 * i
        )
        checked(path / f"{i}.jpg", row["watch"])
    return digest(raw)


def frames(folder, decoded_pin):
    root = folder / "fog"
    index = json.loads(checked(root / "decoded.json", decoded_pin))
    require(index["index"] == INDEX)
    for entry, checksum in zip(clips(folder), index["decoded"], strict=True):
        path = root / name(entry["item"])
        require(verify_decode(path, entry) == checksum)
        yield (
            entry,
            checksum,
            path,
            json.loads(checked(path / "decoded.json", checksum))["rows"],
        )


def baseline(folder, decoded_pin):
    from generic_agents.fire_compute import load_detector
    from generic_agents.fire_visibility import inspect_frames
    from generic_agents.fire_watch_focus import location, review_cue
    from scripts.fire_bench import PRIMARY, SECONDARY

    model = load_detector("coreml")
    require([model.primary.digest, model.secondary.digest] == [PRIMARY, SECONDARY])
    pins = []
    for entry, checksum, path, rows in frames(folder, decoded_pin):
        dest = path / "baseline.json"
        if dest.exists():
            existing = json.loads(dest.read_bytes())
            require(
                existing["decoded"] == checksum
                and existing["models"] == [PRIMARY, SECONDARY]
            )
            require(
                [r["watch"] for r in existing["scores"]] == [r["watch"] for r in rows]
            )
            pins.append(digest(dest.read_bytes()))
            continue
        scores = []
        model._history.clear()
        for row in rows:
            raw = checked(path / (str(row["i"]) + ".jpg"), row["watch"])
            when = datetime.fromtimestamp(row["stamp"], timezone.utc)
            pred = model.analyze(
                raw,
                captured_at=when,
                scope_id="archive",
                source_id=row["group"],
                view_id=row["group"],
                threshold=0.5,
            )
            (result,) = inspect_frames([pred], [(when, raw)])
            require(result["secondary_score"] is not None)
            good = (
                result["visibility"] == "detail"
                and not result.get("signal_missing")
                and not result.get("view_changed")
                and result.get("observation_issue")
                not in ("frozen", "stale", "low_detail")
            )
            cue = location(result, 0.5)
            if not cue and good and result["category"] == "weak":
                cue = review_cue(dict(result, threshold=0.5))
            scores.append(
                dict(
                    watch=row["watch"],
                    good=good,
                    alarm=result["alarm"],
                    follow=result["follow_up"],
                    weak=result["category"] == "weak",
                    cue=cue,
                    primary=result["smoke_probability"],
                    secondary=result["secondary_score"],
                )
            )
        pins.append(
            seal(
                dest, dict(decoded=checksum, models=[PRIMARY, SECONDARY], scores=scores)
            )
        )
        print("baseline", len(pins), path.name, flush=True)
    print(
        "baseline pin",
        seal(folder / "fog" / "baseline.json", dict(decoded=decoded_pin, files=pins)),
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("folder", type=Path)
    parser.add_argument("--baseline")
    args = parser.parse_args()
    if args.baseline:
        baseline(args.folder, args.baseline)
    else:
        root = args.folder / "fog"
        items = clips(args.folder)
        with ThreadPoolExecutor(5) as workers:
            pins = []
            for result in workers.map(lambda entry: decode(root, entry), items):
                pins.append(result)
                print("decode", len(pins), flush=True)
        print(
            "decoded pin", seal(root / "decoded.json", dict(index=INDEX, decoded=pins))
        )
