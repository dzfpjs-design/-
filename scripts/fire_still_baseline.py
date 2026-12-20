"""Re-establish the current no-history detector baseline for the opened French photos."""

import argparse
from datetime import datetime, timezone
from functools import lru_cache
from hashlib import sha256
import json
import os
from pathlib import Path
from concurrent.futures import ProcessPoolExecutor
from multiprocessing import get_context

from generic_agents import fire_compute, smoke_detector
from scripts import fire_canopy_stills as stills
from scripts.fire_archive_clips import read
from scripts.fire_blind_infer import check, freeze
from scripts.fire_blind_server import private_folder


@lru_cache(maxsize=1)
def current():
    detector = fire_compute.load_detector()
    check(
        (detector.primary.digest, detector.secondary.digest)
        == (stills.PRIMARY, stills.SECONDARY)
    )
    return detector


def compute(args):
    root, folder, plan, i, items = args
    path = folder / f"{i:04d}.json"
    if not path.exists():
        rows = {}
        for item in items:
            key = item["key"]
            raw = read(root / item["file"], key)
            data = current().analyze(
                raw,
                captured_at=datetime(2000, 1, 1, tzinfo=timezone.utc),
                scope_id="archive",
                source_id="independent",
                view_id="",
            )
            check(data["secondary_score"] is not None)
            rows[key] = data["follow_up_box"]
        freeze(path, dict(plan=plan, rows=rows))
    check(path.is_file() and not path.is_symlink())
    packet = json.loads(path.read_bytes())
    check(
        packet["plan"] == plan and sorted(packet["rows"]) == [x["key"] for x in items]
    )
    return packet["rows"]


def run(root, folder, workers):
    check(1 <= workers <= 4)
    folder.mkdir(mode=0o700, exist_ok=True)
    private_folder(folder)
    items = stills.records(root)
    pin = freeze(
        folder / "plan.json",
        dict(
            models=[stills.PRIMARY, stills.SECONDARY],
            sources=stills.SOURCES,
            history=False,
            field_evidence=False,
            code=[
                sha256(Path(f).read_bytes()).hexdigest()
                for f in (__file__, smoke_detector.__file__, fire_compute.__file__)
            ],
            ort=stills.net.ort.__version__,
            cv=stills.net.cv2.__version__,
        ),
    )
    tasks = [
        (root, folder, pin, i, items[i : i + 12]) for i in range(0, len(items), 12)
    ]
    rows = {}
    with ProcessPoolExecutor(
        max_workers=workers, mp_context=get_context("spawn")
    ) as workers_pool:
        for block in workers_pool.map(compute, tasks):
            check(not rows.keys() & block.keys())
            rows.update(block)
    check(len(rows) == 1230)
    return freeze(folder / "baseline.json", dict(plan=pin, rows=rows))


if __name__ == "__main__":
    os.umask(0o077)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path)
    parser.add_argument("folder", type=Path)
    parser.add_argument("--workers", type=int, default=2)
    print(run(**vars(parser.parse_args())))
