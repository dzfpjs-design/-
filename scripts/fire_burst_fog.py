"""Rejoin the exposed GWFP v4 controls to their original model input bytes.

Group suffixes pair two different days at the same named camera orientation.
Use frame order only. PTS is the compressed movie clock, and the old 60*i
field is a replay convention. Neither measures wall time or camera-days.
"""

from pathlib import Path

from generic_agents.smoke_sequence import _box, _unit
from scripts import fire_extra_fog as archive
from scripts.fire_feature_maps import checked
from scripts.fire_fresh_source import require

SCORES = "e1907c4b68f803b912dfb601c7c0d111d964d6a626d5eaddef813f140811192e"


def _file(root, file):
    require(
        file.resolve() == file and file.is_relative_to(root) and file.is_file(),
        "Expected a regular archived input",
    )
    return file


def _sample(path, frame, base, score, i):
    require(
        frame["group"] == score["stream"] == path.name
        and i == frame["i"] == score["i"]
        and frame["pts"] == score["pts"]
        and frame["stamp"] == score["stamp"] == i * 60
        and frame["watch"] == base["watch"] == score["watch"],
        "Changed frame order, stream or digest",
    )
    require(
        all(_unit(score[k]) and score[k] == base[k] for k in ("primary", "secondary"))
        and all(
            type(score[k]) is bool and score[k] is base[k]
            for k in ("alarm", "follow", "weak")
        )
        and score["alarm"] == (score["primary"] >= 0.5)
        and (not score["alarm"] or score["follow"]),
        "Original detection changed",
    )
    # The second pinned record also checks lower-only visibility. It may narrow
    # the set of detailed images, but may not replace the original detections.
    require(
        type(score["good"]) is bool
        and (not score["good"] or base["good"])
        and score["cue"] == base["cue"],
        "Visibility or cue changed",
    )
    require(
        all(score[k] is None or _box(score[k]) for k in ("box", "other", "cue")),
        "Invalid detection area",
    )
    require(
        score["existing"]
        is bool(score["alarm"] or score["follow"] or score["weak"] or score["cue"]),
        "Review workload changed",
    )
    photo = _file(path, path / f"{i}.jpg")
    checked(photo, frame["watch"])
    return dict(
        frame=i,
        jpeg=frame["watch"],
        path=photo,
        box=score["box"],
        secondary_box=score["other"],
        **{
            k: score[k]
            for k in (
                "alarm",
                "follow",
                "primary",
                "secondary",
                "existing",
                "weak",
                "cue",
                "good",
            )
        },
    )


def load(root: Path) -> dict[str, list[dict]]:
    """Return 10 fog/clear pairs. Neither control class is a frame-level truth label."""
    root = Path(root).resolve(strict=True)
    source = root / "早期烟羽白化-1218" / "fog"
    scores = root / "独立首烟时序-1219" / "fog_v2"

    def read(path, pin):
        return archive.read(_file(root, path), pin)

    entries = read(source / "index.json", archive.clips.INDEX)["items"]
    baseline = read(source / "baseline.json", archive.BASELINE)
    decoded = read(source / "decoded.json", baseline["decoded"])
    files = read(scores / "result.json", SCORES)["files"]
    require(
        decoded["index"] == archive.clips.INDEX and len(entries) == 20,
        "Wrong GWFP selection",
    )
    seen = set()
    result = {}
    for j, (entry, base_pin, decode_pin) in enumerate(
        zip(entries, baseline["files"], decoded["decoded"], strict=True)
    ):
        item = entry["item"]
        paired = entries[j - 1]["item"] if j % 2 else None
        kind = "control" if paired else "fog"
        require(
            item["kind"] == kind
            and (
                not paired
                or (paired["camera"] == item["camera"] and paired["day"] != item["day"])
            ),
            "Changed control pair",
        )
        key = archive.clips.name(item)
        require(key in files and key not in seen, "Unapproved or repeated clip")
        seen.add(key)
        path = source / key
        base = read(path / "baseline.json", base_pin)
        images = read(path / "decoded.json", decode_pin)
        box = read(scores / "scores" / (key + ".json"), files[key])
        require(
            base["decoded"] == decode_pin
            and base["models"] == archive.MODELS
            and images["video"] == entry["video"] == box["video"]
            and box["kind"] == kind,
            "Inconsistent source, category or detector",
        )
        frames = images["rows"]
        require(
            len(frames) == 180
            and all(a["pts"] < b["pts"] for a, b in zip(frames, frames[1:])),
            "Missing frames or reversed media order",
        )
        triplets = zip(frames, base["scores"], box["rows"], strict=True)
        name = ("clear" if paired else "fog") + f"{j // 2 + 1:02d}"
        result[name] = [
            _sample(path, f, b, s, i) for i, (f, b, s) in enumerate(triplets)
        ]
    require(seen == set(files), "Unexpected scores")
    return result
