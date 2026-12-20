"""Replay contiguous bursts with real local inference and bounded, optional follow-up."""

from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path
from threading import BoundedSemaphore
from time import perf_counter_ns, sleep
import json
import os
import sys

import cv2
import torch

from scripts import fire_stream_demand as demand
from scripts.fire_blind_infer import check, freeze, digest
from scripts.fire_blind_server import private_folder
from scripts.fire_archive_clips import read

replay = demand.replay
source = demand.source


class ReviewLane:
    """One active optional request, one waiting, no pressure on the primary worker."""

    def __init__(self, model, pool):
        self.model = model
        self.pool = pool
        self.slots = BoundedSemaphore(2)

    def perform(self, decision, raw):
        try:
            status, box = demand.on_demand(decision, raw, self.model)
            return status, box, perf_counter_ns()
        except Exception:
            # Preserve the original decision. Never convert model errors into a negative result.
            return "unavailable", None, perf_counter_ns()
        finally:
            self.slots.release()

    def offer(self, decision, raw):
        if decision["alarm"] or decision["follow_up"]:
            return "base", decision["follow_up_box"], perf_counter_ns()
        if not self.slots.acquire(blocking=False):
            return "busy", None, perf_counter_ns()
        if not self.pool:
            return self.perform(decision, raw)
        try:
            return self.pool.submit(self.perform, dict(decision), raw)
        except RuntimeError:
            self.slots.release()
            return "unavailable", None, perf_counter_ns()


def selection(groups, lag):
    # The latency file was written in the canonical index order, without group names.
    check(list(groups) == sorted(groups) and len(groups) == len(lag))
    return {name for name, item in zip(groups, lag, strict=True)
            if any(item["alarm_lag"]) or (item["original"] is not None and item["original"] < item["supplemented"])}


def burst(seq, raws, primary, lane, reference):
    primary._history.clear()
    jobs, rows = [], []

    def settle():
        for event, target, job in jobs:
            status, box, end = job if isinstance(job, tuple) else job.result()
            event.update(status=status, final=box, ready_ns=end-target)
        jobs.clear()

    prior = None
    for stamp, key, raw in zip(seq.epochs, seq.hashes, raws, strict=True):
        if prior is None or stamp-prior > 5:
            # Compress idle gaps only. Empty the review lane before changing the clock origin.
            settle()
            target = perf_counter_ns()
        else:
            target += round((stamp-prior)*1e9)
            wait = target-perf_counter_ns()
            if wait > 0:
                sleep(wait/1e9)
        started = perf_counter_ns()
        decision = primary.analyze(raw, captured_at=datetime.fromtimestamp(stamp, timezone.utc),
                                   scope_id="replay", source_id=seq.key, view_id=seq.key)
        main = perf_counter_ns()
        record = dict(key=key, alarm=decision["alarm"], base=decision["follow_up_box"],
                      wait_ns=started-target, primary_ns=main-target)
        rows.append(record)
        jobs.append((record, target, lane.offer(decision, raw)))
        prior = stamp
    settle()
    for event in rows:
        expected = reference[event["key"]]
        check(event["alarm"] == expected["alarm"] and event["base"] == expected["base"])
        check(event["ready_ns"] >= event["primary_ns"] >= event["wait_ns"] >= 0)
        event["same"] = (event["final"] == expected["final"] and event["status"] == expected["status"])
    return rows


def run(root, french, station, target, lag_pin):
    cv2.setNumThreads(1)
    torch.set_num_threads(1)
    private_folder(target)
    folder = target/"并行复测"
    folder.mkdir(mode=0o700, exist_ok=True)
    private_folder(folder)
    lag = replay.bound(target/"到达顺序.json", lag_pin)
    reference = {r["key"]: r for r in demand.results(target, lag["source"])}
    groups = demand.assess.load(target, "camera", demand.FORECAST)
    names = selection(groups, lag["details"])
    plan = freeze(folder/"plan.json", dict(lag=lag_pin, groups=sorted(names), max_gap=5,
                  code=replay.fingerprint(sys.modules[__name__]), **source.FLAGS))
    cfg = json.loads((Path.home()/".config/generic-agents/smoke-runtime.json").read_bytes())
    bench = replay.camera.bench
    primary = bench.SmokeDetector(cfg["GA_SMOKE_PRIMARY_ONNX"], cfg["GA_SMOKE_SECONDARY_ONNX"],
                                  primary_sha256=bench.PRIMARY, secondary_sha256=bench.SECONDARY)
    local = source.local.Local(station/"离线复核", source.BUNDLE, root/source.local.core.net.HOME/"权重",
                               root/"SmokeyNet/smokeynet.onnx")
    ids = {}
    with ThreadPoolExecutor(1) as pool:
        modes = {"serial": ReviewLane(local, None), "parallel": ReviewLane(local, pool)}
        for seq in source.opening.french.sequences(french/"法国"):
            if seq.key not in names:
                continue
            path = folder/(seq.key+".json")
            check(not path.is_symlink())
            if not path.exists():
                raws = list(seq.frames())
                order = list(modes)[::1 if len(ids) % 2 == 0 else -1]
                reports = {k: burst(seq, raws, primary, modes[k], reference) for k in order}
                freeze(path, dict(plan=plan, order=order, reports=reports, binding=digest([plan, reports])))
            checked = source.safe(path)
            check(checked["plan"] == plan and checked["binding"] == digest([plan, checked["reports"]]))
            for run in checked["reports"].values():
                check([r["key"] for r in run] == groups[seq.key]["order"])
            ids[seq.key] = digest(checked)
            print(len(ids), flush=True)
    check(names == ids.keys())
    return freeze(folder/"index.json", dict(plan=plan, ids=ids, **source.FLAGS))


def results(target, token):
    folder = target/"并行复测"
    index = replay.bound(folder/"index.json", token)
    plan = replay.bound(folder/"plan.json", index["plan"])
    check(plan["code"] == replay.fingerprint(sys.modules[__name__]) and plan["groups"] == sorted(index["ids"]))
    summaries = {}
    for tag in ("serial", "parallel"):
        rows = []
        for name, pin in index["ids"].items():
            data = json.loads(read(folder/(name+".json"), pin))
            check(data["plan"] == index["plan"])
            rows.extend(data["reports"][tag])
        alerts = [r for r in rows if r["alarm"]]
        summaries[tag] = dict(images=len(rows), alarms=len(alerts),
            waits_100ms=sum(r["wait_ns"] > 100_000_000 for r in alerts),
            alarm_start_max_ms=max(r["wait_ns"] for r in alerts)/1e6,
            alarm_ready_max_ms=max(r["primary_ns"] for r in alerts)/1e6,
            differences=sum(not r["same"] for r in rows), calls=sum(r["status"] == "called" for r in rows),
            busy=sum(r["status"] == "busy" for r in rows), errors=sum(r["status"] == "unavailable" for r in rows))
    return summaries


if __name__ == "__main__":
    os.umask(0o077)
    print(run(*map(Path, sys.argv[1:5]), sys.argv[5]))
