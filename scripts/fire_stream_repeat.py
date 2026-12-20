"""Check all decisions (excluding input run IDs with wall times) before retiming a fresh run."""

from pathlib import Path
import os
import sys

from scripts import fire_stream_view as view, fire_stream_latency as latency, fire_stream_dispatch as dispatch
from scripts.fire_blind_infer import check, digest, freeze

DECISIONS = {
    "camera": "d1e4a1bc9d9c66e577673eef98a3267ff261703919cceea537e731b77b1d11bf",
    "video": "24f4dde644f10b0d8f0494853b6f781eec54000434d208a6b3bd1ab0c146dccc",
    "weather": "c64bfe50b9bcba06ff8dacfe35898510a09b3661d467ad0c914fc92a0b7f87f9",
}


def compare(groups, name):
    # Each group and all links to the input run have already been checked by assess.load.
    content = {k: {f: v for f, v in row.items() if f != "plan"} for k, row in groups.items()}
    check(digest(content) == DECISIONS[name], "Frame order, decision or region changed: "+name)


def repeat(root, previous, french, station, target, *pins):
    runs = dict(zip(DECISIONS, pins, strict=True))
    for name, token in runs.items():
        compare(view.assess.load(target, name, token), name)
    # This CLI is single-run only. Bind the new checked input hashes for every downstream stage.
    demand = view.demand
    original = demand.FORECAST, view.VIDEO
    try:
        demand.FORECAST, view.VIDEO = runs["camera"], runs["video"]
        direct = demand.run(root, french, station, target)
        queued = latency.run(french, target, direct)
        parallel = dispatch.run(root, french, station, target, queued)
        summary = dispatch.results(target, parallel)
        page = view.build(root, previous, french, target)
        return freeze(target/"复测核对.json", dict(
            runs=runs, decisions=DECISIONS, direct=direct, queued=queued, parallel=parallel, timing=summary,
            page=page, **demand.source.FLAGS))
    finally:
        demand.FORECAST, view.VIDEO = original


if __name__ == "__main__":
    os.umask(0o077)
    print(repeat(*map(Path, sys.argv[1:6]), *sys.argv[6:]))
