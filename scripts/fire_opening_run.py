"""Compare camera models on opened development sequences. Inputs carry no boxes or decisions."""

import argparse
from concurrent.futures import ProcessPoolExecutor, as_completed
from hashlib import sha256
import json
from multiprocessing import get_context
from pathlib import Path
from scripts import fire_blind_infer as archive, fire_projectx_clock as clock
from scripts import fire_sage_regions as regions
from scripts.fire_blind_infer import check, digest, freeze


def inputs(folder, kind):
    if kind == "projectx":
        return clock.load(folder)
    check(kind == "france")
    from scripts.fire_french_opening import sequences

    return sequences(folder)


def compare(folder, root, out, kind, workers):
    seqs = inputs(folder, kind)
    bound = dict(mode="development", source=kind, angle_reset=True)
    return seqs, archive.replay(out / "base", root, seqs, bound, workers)


def init(root):
    import cv2
    from scripts import fire_canopy as c

    global expert
    cv2.setNumThreads(1)
    expert = c.load(root / c.HOME / "权重", "raccoon")


def one(entry):
    from scripts import fire_canopy as c, fire_bench as bench

    image = bench._decode(
        bench._read(entry.folder, dict(file=entry.relative, sha256=entry.key))
    )
    h, w = image.shape[:2]
    proposals = c.detect(expert, image)
    top = proposals[0] if proposals else None
    scores = {}
    if entry.tile is not None:
        for mode in ("near", "wide"):
            rect = regions.crop(entry.tile, w, h, regions.SCALES[mode])
            x, y, u, v = rect
            boxes = c.detect(expert, image[y:v, x:u])
            scores[mode] = dict(raccoon=regions.select(boxes, rect, w, h, entry.tile))
    return dict(key=entry.key, top=top, scores=scores)


def batch(jobs):
    return [one(j) for j in jobs]


def extra(out, root, seqs, baseline, workers):
    from scripts import fire_canopy as c

    index, packets = baseline
    out = clock.prepare(out / "full")
    plan = dict(
        index=index,
        model=c.MODELS["raccoon"][2],
        same_frame=True,
        threshold=0.5,
        scales=regions.SCALES,
        source=[source_hash(m) for m in (c, regions)],
        runner=sha256(Path(__file__).read_bytes()).hexdigest(),
        field_evidence=False,
        acceptance=False,
    )
    pin = freeze(out / "plan.json", plan)
    jobs = []
    for s in sorted(seqs, key=lambda v: v.key):
        for name, h, row in zip(s.files, s.hashes, packets[s.key], strict=True):
            check(row["sha256"] == h)
            tile = (row["smokeynet"] or {}).get("box")
            jobs.append(regions.Input(s.folder, name, h, tile))
    groups = [jobs[i : i + 12] for i in range(0, len(jobs), 12)]
    missing = []
    for items in groups:
        path = out / (items[0].key + ".json")
        if not path.exists():
            missing.append(items)
    if missing:
        check(not (out / "index.json").exists(), "Missing a sealed packet")
        with ProcessPoolExecutor(
            max_workers=workers,
            initializer=init,
            initargs=(root,),
            mp_context=get_context("spawn"),
        ) as pool:
            tasks = {pool.submit(batch, items): items for items in missing}
            for i, future in enumerate(as_completed(tasks), 1):
                items = tasks[future]
                rows = future.result()
                freeze(
                    out / (items[0].key + ".json"),
                    dict(rows=rows, checksum=digest([pin, rows])),
                )
                if i % 5 == 0 or i == len(tasks):
                    print("Full view", i, len(tasks), flush=True)
    results = {}
    for group in groups:
        path = out / (group[0].key + ".json")
        check(not path.is_symlink())
        data = json.loads(path.read_bytes())
        rows = data["rows"]
        check(
            data["checksum"] == digest([pin, rows])
            and [r["key"] for r in rows] == [x.key for x in group]
        )
        results.update((r["key"], r) for r in rows)
    check(len(results) == len(jobs))
    freeze(out / "index.json", dict(run=pin, results=digest(results)))
    return results


def source_hash(module):
    return sha256(Path(module.__file__).read_bytes()).hexdigest()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path)
    parser.add_argument("kind", choices=["projectx", "france"])
    parser.add_argument("folder", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--workers", type=int, choices=range(1, 9), default=4)
    args = parser.parse_args()
    clock.prepare(args.output)
    seqs, baseline = compare(
        args.folder, args.root, args.output, args.kind, args.workers
    )
    print("Base", len(seqs), sum(len(s.epochs) for s in seqs), flush=True)
    extra(args.output, args.root, seqs, baseline, args.workers)
