"""Read previously opened camera diagnostics only, without inference or field access.

Continuous camera observations have unknown fire status. The French single images
are evaluated individually, never pooled into camera-days. Negative labels
are from the original source (including historical false alarms), not a new
field assessment. Missing video labels remain unknown.
"""

from collections import Counter
from hashlib import sha256
from pathlib import Path

from scripts.fire_onset import read, require, serialize, fingerprint

CONTROLS = "432f689fe37338b910d0178ff99704d5d5a9c429e226bd048d9ca2530fc82539"
WEAK = "e7e096fc455cb9e17a0c00b2b7ea097aa2fdf99ab129c01503d572b00602c157"
FRANCE = "d9e8a1555cc73fe37cdd5f610f4c0d23e3fa686c5e1b17696bea2439230d60a7"
COUNTS = dict(
    clear=1440,
    watch=1440,
    **{
        "ihvy-n": 1440,
        "chino-n": 1440,
        "sedgwick-n": 1438,
        "signal-n": 1440,
        "near": 360,
        "coast": 360,
        "reserved": 1440,
    },
)


def photo(root, name, key):
    file = root / name
    require(
        not Path(name).is_absolute()
        and file.resolve() == file
        and file.is_relative_to(root)
        and file.is_file()
        and 0 < file.stat().st_size <= 20 * 1024**2,
        "Bad archived frame",
    )
    require(sha256(file.read_bytes()).hexdigest() == key, "Wrong source bytes")
    return file


def blocks(folder, pin):
    index = read(folder / "index.json", pin)
    plan = read(folder / "plan.json", index["plan"])
    rows = []
    for i, expected in enumerate(index["blocks"]):
        packet = read(folder / f"{i:04d}.json", expected)
        require(packet["plan"] == index["plan"], "Mixed detector outputs")
        rows.extend(packet["rows"])
    return plan, rows


def expert(boxes):
    last = 1.0
    for p, (x, y, u, v) in boxes:
        require(
            0.001 <= p <= last and 0 <= x < u <= 1 and 0 <= y < v <= 1,
            "Invalid proposal",
        )
        last = p
    return boxes[0][1] if boxes and boxes[0][0] >= 0.5 else None


def camera_row(old, forecast, weak, path):
    key = old["key"]
    require(forecast["key"] == key, "Reordered detector frame")
    p, s = old["score"], old["aux"]
    require(0 <= p <= 1 and s is not None and 0 <= s <= 1, "Missing component")
    require(
        old["alarm"] == (p >= 0.5) and (not old["alarm"] or old["base"]),
        "Changed decision",
    )
    # An existing alarm is always tied to its primary box. A review location
    # must not be used as a stand-in for a missing component location.
    main = old["base"] if old["alarm"] else None
    aux = old.get("aux_box")
    if key in weak:
        require(
            not old["base"] and 0.2 <= p < 0.5 and 0.2 <= s < 0.5, "Wrong weak frame"
        )
        main, aux = weak[key]
    if not old["base"] and s >= 0.5:
        require(old["restored"] == s and aux, "Unverified auxiliary location")
    return dict(
        key=key,
        part=old["part"],
        stamp=old["stamp"],
        group=old["group"],
        primary=float(p),
        secondary=float(s),
        pbox=main,
        sbox=aux,
        base=old["base"],
        alarm=bool(old["alarm"]),
        expert=expert(forecast["boxes"]),
        truth=None,
        path=path,
    )


def cameras(root):
    from scripts import fire_canopy as net, fire_auxiliary_score as archive

    pins = read(root / net.HOME / "background-quokka-raccoon.json", CONTROLS)["inputs"][
        "raccoon"
    ]
    folder = root / archive.archive.HOME
    weak = read(folder / "weak_boxes.json", WEAK)
    require(weak["source"] == archive.FRAMES, "Different weak archive")
    # Only the aggregate and existing control outputs are needed. Do not open
    # the separate event timeline or the source files for the historical day.
    source = read(folder / "frames.json", archive.FRAMES)
    plan = read(folder / "plan.json", source["plan"])
    require(
        plan["net"] == archive.archive.timing.SECONDARY and plan["threshold"] == 0.5,
        "Wrong auxiliary model",
    )
    all_rows = [r for r in source["rows"] if r["part"] in COUNTS]
    require(Counter(row["part"] for row in all_rows) == COUNTS, "Wrong control sample")
    for part, n in COUNTS.items():
        plan, forecasts = blocks(root / net.HOME / "raccoon" / part, pins[part])
        require(
            plan["model"] == list(net.MODELS["raccoon"])
            and plan["part"] == part
            and plan["size"] == n
            and len(forecasts) == n,
            "Wrong expert or camera",
        )
        selected = [r for r in all_rows if r["part"] == part]
        require(
            len({r["group"] for r in selected}) == 1
            and all(a["stamp"] < b["stamp"] for a, b in zip(selected, selected[1:])),
            "Changed camera time",
        )
        for old, new in zip(selected, forecasts, strict=True):
            # Only the already published diagnostic records are used for this day.
            path = None if part == "reserved" else photo(root, old["file"], old["key"])
            yield camera_row(old, new, weak["rows"], path)


def french(root):
    from scripts import fire_canopy_france as f

    src = f.photos
    plan, rows = blocks(root / src.net.HOME / src.FOLDER, FRANCE)
    records = src.records(root)
    require(
        plan["protocol"] == "independent"
        and plan["source"] == fingerprint(serialize(records))
        and plan["original"] == [src.PRIMARY, src.SECONDARY]
        and plan["labels"] == src.TARGETS
        and plan["sources"] == src.SOURCES
        and plan["models"]["raccoon"] == list(src.net.MODELS["raccoon"]),
        "Different single-image sample",
    )
    details = {}
    for name, pin in src.SOURCES.items():
        for item in read(root / (name + ".json"), pin):
            key = item.get("sha256", item.get("digest"))
            details[key] = (item["group"], item.get("timestamp", item.get("stamp")))
    labels = {k: (part, truth) for k, part, truth in f.references(root)}
    require(len(labels) == len(details) == len(rows) == 1230, "Missing image label")
    require(
        Counter((truth is None, bool(truth)) for _, truth in labels.values())
        == Counter({(False, False): 712, (False, True): 506, (True, False): 12}),
        "Changed truth counts",
    )
    for row, item in zip(rows, records, strict=True):
        key = item["key"]
        require(row["key"] == key, "Reordered label")
        group, stamp = details[key]
        part, truth = labels[key]
        require(
            bool(group) and stamp is not None and not (part == "video" and truth == []),
            "Invalid photo",
        )
        f.predictions(row)
        p, main = row["primary"]
        s, aux = row["secondary"]
        yield dict(
            key=key,
            part="fr-" + part,
            group=group,
            stamp=stamp,
            primary=float(p),
            secondary=float(s),
            pbox=main,
            sbox=aux,
            base=row["base"],
            alarm=p >= 0.5,
            expert=expert(row["candidates"]["raccoon"]),
            truth=truth,
            path=photo(root, item["file"], key),
        )


def load(root):
    root = Path(root).resolve(strict=True)
    result = [*cameras(root), *french(root)]
    require(
        len(result) == len({r["key"] for r in result}) == 12028,
        "Mixed or repeated control image",
    )
    return result
