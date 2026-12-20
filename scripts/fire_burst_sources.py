"""Locked development videos only. Reuse component scores on the exact JPEG, never by index alone."""

from hashlib import sha256

from scripts.fire_blind_infer import check
from scripts.fire_projectx_clock import read

PAIRED = "0576becf820d13ff6aa0d106428fef2f3d3204693805486a3441168ce0e65a6e"
SITES = tuple(
    f"{prefix}{i:02}"
    for prefix, n in (("neg", 9), ("pos", 13))
    for i in range(1, n + 1)
)


def exposures(root, previous):
    """Reconstruct FIRESENSE's 250 ms sampling policy and its corrected detector bindings."""
    from scripts import fire_plume_stream_pair as old

    source = root / "连续视频"
    folder = previous / "external"
    dest = previous / "paired-clips"
    paired = read(dest / "result.json", PAIRED)
    policy = read(dest / "policy.json", paired["policy"])
    check(
        policy["acceptance"] is False
        and policy["field_evidence"] is False
        and policy["pins"] == old.LOCKS
        and policy["reference"] == old.REPORT
        and policy["primary"] == old.PRIMARY
        and policy["secondary"] == old.SECONDARY
        and set(paired["results"]) == set(SITES)
    )
    report = read(folder / "report.json", old.REPORT)
    pin = report["predictions"]
    plan = read(folder / "predictions.json", pin)["plan"]
    recipe = read(folder / "policy.json", plan)
    check(recipe["interval_ms"] == 250 and recipe["model"] == old.clips.MODEL)
    saved = old.clips.restore_predictions(folder, plan, pin)
    archive = source / "网关逐帧复核"
    keys = {}
    for name, pin in old.LOCKS.items():
        locks = read(archive / name, pin)
        check(not keys.keys() & locks.keys())
        keys.update(locks)
    seen = set()
    for name in SITES:
        meta, _, clock = old.source(source / "FIRESENSE", name)
        key = meta["sha256"]
        check(key not in seen)
        seen.add(key)
        rows = saved[key]
        check(
            [(r["frame"], r["media"]) for r in rows]
            == list(old.clips.cadence(clock, meta["time_base"]))
        )
        original = old.matching(
            rows, clock, key, archive / name / "source", keys[name + "/source"]
        )
        corrected = []
        if name in paired["corrections"]:
            fixes = read(dest / (key + ".json"), paired["corrections"][name])
            check(fixes["policy"] == paired["policy"] and fixes["source"] == key)
            corrected = fixes["scores"]
        pairs = old.pair(rows, original, corrected)
        check(
            paired["results"][name]
            == dict(
                samples=len(rows),
                rescored=len(corrected),
                responses=old.characterize(key, pairs),
            )
        )
        # Include neither experimental single-frame labels nor synthetic time.
        items = [
            dict(
                frame=r["frame"],
                media=r["media"],
                jpeg=r["jpeg"],
                primary=b["primary"],
                secondary=b["secondary"],
                box=b["box"],
                secondary_box=b["secondary_box"],
                alarm=b["primary"] >= 0.5,
            )
            for r, b in pairs
        ]
        yield name, meta, items


def frames(root, meta, items):
    from scripts.fire_plume_external import pictures

    images = pictures(root / "连续视频" / "FIRESENSE", meta)
    for (index, media, raw, _), row in zip(images, items, strict=True):
        check(
            (index, media, sha256(raw).hexdigest())
            == (row["frame"], row["media"], row["jpeg"]),
            "Different JPEG or clock",
        )
        yield row, raw


def ordered(rows):
    """GWFP has verified frame order here, no calibrated seconds."""
    for r in rows:
        check(r["path"].is_file() and not r["path"].is_symlink())
        raw = r["path"].read_bytes()
        check(sha256(raw).hexdigest() == r["jpeg"])
        yield {k: v for k, v in r.items() if k != "path"}, raw
