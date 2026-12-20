"""Time 295 five-photo jobs against pinned inputs and outputs. No live streams or orders."""

import argparse
from collections import deque
from concurrent.futures import ThreadPoolExecutor
from itertools import zip_longest
from pathlib import Path
from threading import Barrier, local
from time import monotonic

import cv2
import numpy as np
import torch

from scripts import fire_plume_quality_assess as assess
from scripts.fire_camera_jpeg import detector, probe, PRIMARY, SECONDARY
from scripts.fire_refine_data import read, checked, require, seal, code

frozen = assess.frozen
INDEX = "1493fe7bfacfb97c81ae024982b5baaa8c4c5682daa3c365c5d56ec6a8383ad4"
WORKERS = 4
SLOTS = 295


def groups(rows, meta):
    """Non-overlapping current frames, from one view at a time, with real history."""
    batches = []
    for indices in frozen.data.site.batches(rows):
        current = []
        for i in indices:
            if current:
                gap = rows[i]["stamp"] - rows[current[-1]]["stamp"]
                require(gap > 0)
                if gap > 150 or rows[i]["size"] != rows[current[-1]]["size"]:
                    current = []
            if not meta[i][2]:
                current = []
                continue
            current.append(i)
            if len(current) == 5:
                batches.append(current)
                current = []
    return batches


def plan(pools, slots=SLOTS):
    # Interleave sources, spreading the sample over each recording.
    quota = {k: 0 for k in pools}
    for layer in zip_longest(*pools.values()):
        for k, v in zip(pools, layer, strict=True):
            if v is not None and sum(quota.values()) < slots:
                quota[k] += 1
        if sum(quota.values()) == slots:
            break
    require(sum(quota.values()) == slots)
    selected = [
        [(name, seq[i]) for i in np.linspace(0, len(seq) - 1, quota[name], dtype=int)]
        for name, seq in pools.items()
    ]
    return [job for layer in zip_longest(*selected) for job in layer if job is not None]


def prepare(args, early):
    out = args[-1]
    index = read(out / "replay", "index", INDEX)
    require(
        read(out / "replay", "protocol", index["policy"]) == frozen.policy(assess.MODEL)
    )
    archive = args[4]
    summary = read(archive / "controls", "report", assess.replay.CONTROL)
    base = read(archive / "controls", "base", summary["base"])
    sources, pools = {}, {}
    for name in ("timeline", *frozen.data.COUNTS):
        folder, suffix, rows, meta, scores = frozen.data.split(*args[:-1], name)
        refs = frozen.data.sources(rows, meta, scores)
        if name == "timeline":
            current = frozen.data.fit.report.original(early / "compression", name, rows)
        else:
            original = read(folder, "baseline", base[name])
            require(original["models"] == [PRIMARY, SECONDARY])
            current = original["values"]
        saved = [v for _, v in frozen.predictions(args, name, index)]
        require(len(rows) == len(saved) == len(current))
        pools[name] = groups(rows, meta)
        sources[name] = (folder, suffix, rows, refs, meta, None, current, saved)
    jobs = plan(pools)
    images = [sources[name][2][i]["watch"] for name, indices in jobs for i in indices]
    require(len(images) == len(set(images)) == 5 * SLOTS)
    return jobs, sources


def summary(results):
    require(len(results) == SLOTS and {d["slot"] for d in results} == set(range(SLOTS)))
    by_name = {}
    for record in results:
        key = record["source"]
        by_name[key] = by_name.get(key, 0) + 1
    stats = {}
    for k in (
        "primary_wait",
        "primary_run",
        "primary_done",
        "prepare_wait",
        "prepare_run",
        "inference",
        "candidate_done",
        "finished",
    ):
        values = [r[k] for r in results]
        require(min(values) >= 0 and np.isfinite(values).all())
        stats[k] = dict(
            zip(
                ("median", "p95", "last"),
                np.percentile(values, [50, 95, 100]).tolist(),
                strict=True,
            )
        )
    return dict(
        seconds=stats,
        sources=by_name,
        completed_within_minute=sum(r["finished"] <= 60 for r in results),
        primary_differences=sum(r["primary_differences"] for r in results),
        candidate_differences=sum(r["candidate_differences"] for r in results),
        max_deviation=max(r["max_deviation"] for r in results),
        live=False,
        delivery_measured=False,
        slots=SLOTS,
        photos=5 * SLOTS,
    )


def run(args, early, folder):
    require(not folder.exists())
    jobs, sources = prepare(args, early)
    net, cuts = frozen.train.restore(args[-1], assess.MODEL)
    net.to("mps")
    policy = seal(
        folder / "plan.json",
        dict(
            scripts=code("fire_plume_quality_burst", "fire_camera_jpeg"),
            model=assess.MODEL,
            inputs=INDEX,
            primary=PRIMARY,
            secondary=SECONDARY,
            jobs=jobs,
            provider="coreml",
            workers=WORKERS,
        ),
    )
    local_state = local()
    barrier = Barrier(WORKERS, timeout=90)

    def initialize():
        local_state.net = detector()
        barrier.wait()

    def primary(k, name, indices):
        begin = monotonic()
        folder, suffix, rows, _, _, _, reference, _ = sources[name]
        model = local_state.net
        model._history.clear()
        values = []
        for i in indices:
            r = rows[i]
            payload = checked(folder / (r["digest"] + suffix), r["watch"])
            require(reference[i]["sha"] == r["watch"])
            values.append(probe(model, str(k), r["stamp"], payload, 72))
        end = monotonic()
        return begin, end, values

    def prepare_slot(name, indices):
        begin = monotonic()
        batch = [frozen.source.restore(*sources[name][:6], i) for i in indices]
        require(all(v is not None for v in batch))
        return begin, monotonic(), batch

    with ThreadPoolExecutor(WORKERS) as pair, ThreadPoolExecutor(6) as features:
        launches = [pair.submit(initialize) for _ in range(WORKERS)]
        for f in launches:
            f.result()
        # Sessions are resident. Include first GPU execution and scheduling.
        begin = monotonic()
        native = [pair.submit(primary, k, *job) for k, job in enumerate(jobs)]
        pending = deque(features.submit(prepare_slot, *job) for job in jobs[:8])
        records = []
        for k, (name, indices) in enumerate(jobs):
            start, done, batch = pending.popleft().result()
            if k + 8 < len(jobs):
                pending.append(features.submit(prepare_slot, *jobs[k + 8]))
            left = monotonic()
            results = list(frozen.detector.forecast(net, batch, [True] * 5, "mps"))
            right = monotonic()
            records.append(
                (
                    dict(
                        slot=k,
                        source=name,
                        prepare_wait=start - begin,
                        prepare_run=done - start,
                        inference=right - left,
                        candidate_done=right - begin,
                    ),
                    results,
                )
            )
            if (k + 1) % 25 == 0:
                seal(
                    folder / f"progress-{k + 1}.json",
                    dict(
                        policy=policy,
                        computed=k + 1,
                        primary_done=sum(
                            f.done() and f.exception() is None for f in native
                        ),
                    ),
                )
                print("computed", k + 1, round(right - begin, 2), flush=True)
        completed = []
        for (record, results), f, (name, ids) in zip(
            records, native, jobs, strict=True
        ):
            first, last, values = f.result()
            historical, saved = sources[name][-2:]
            deviation = 0.0
            changed = disagree = 0
            for i, pred, obs in zip(ids, results, values, strict=True):
                prev = historical[i]
                changed += int(
                    any(
                        prev[key] != obs[key]
                        for key in ("alarm", "good", "follow", "weak")
                    )
                )
                for key in ("primary", "secondary"):
                    deviation = max(deviation, abs(prev[key] - obs[key]))
                for head in assess.HEADS:
                    point = pred[head][0]
                    expected = saved[i]["predictions"][head][0]
                    threshold = cuts[head]["temporal"]["limit"]
                    disagree += int(
                        assess.eligible(point["score"], threshold)
                        != assess.eligible(expected["score"], threshold)
                    )
                    deviation = max(
                        deviation,
                        abs(expected["score"] - point["score"]),
                        max(
                            abs(a - b)
                            for a, b in zip(expected["box"], point["box"], strict=True)
                        ),
                    )
            record.update(
                primary_wait=first - begin,
                primary_run=last - first,
                primary_done=last - begin,
                finished=max(last - begin, record["candidate_done"]),
                max_deviation=deviation,
                primary_differences=changed,
                candidate_differences=disagree,
            )
            completed.append(record)
    stats = summary(completed)
    print(
        "burst",
        seal(
            folder / "result.json",
            dict(policy=policy, summary=stats, results=completed),
        ),
        flush=True,
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    frozen.data.paths(parser)
    parser.add_argument("early", type=Path)
    parser.add_argument("folder", type=Path)
    options = vars(parser.parse_args())
    early = options.pop("early")
    folder = options.pop("folder")
    cv2.setNumThreads(1)
    torch.set_num_threads(3)
    run(tuple(options.values()), early, folder)
