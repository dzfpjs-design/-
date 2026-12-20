"""Clock sensitivity using measured single-worker service times on fixed development frames."""

from math import isfinite
import json
import os
from pathlib import Path
import sys

from scripts import fire_stream_demand as demand
from scripts.fire_blind_infer import check, freeze

assess = demand.assess
replay = demand.replay


def timeline(rows, stamps, with_review):
    """An ordered worker starts empty. Same main-model service times in both arms."""
    available = 0
    out = []
    check(bool(stamps) and all(a < b for a, b in zip(stamps, stamps[1:])))
    for sample, stamp in zip(rows, stamps, strict=True):
        main, total = sample["base_ns"], sample["total_ns"]
        check(type(main) is int and type(total) is int and 0 < main <= total)
        check(isfinite(stamp) and not isinstance(stamp, bool))
        review = with_review and sample["status"] == "called"
        check(not sample["alarm"] or (sample["base"] and not review))
        arrived = round((stamp-stamps[0])*1e9)
        start = max(available, arrived)
        available = start + (total if review else main)
        out.append(dict(wait_ns=start-arrived, elapsed_ns=available-arrived,
                        box=sample["final"] if review else sample["base"]))
    return out


def delay(first, ref, origin):
    return next((x["elapsed_ns"]+round((stamp-origin)*1e9) for x, (stamp, marks) in zip(first, ref, strict=True)
                 if x["box"] and any(assess.policy._aligned(x["box"], b, .5) for b in marks)), None)


def run(french, target, token):
    rows = demand.results(target, token)
    check(all(r["same"] and r["status"] != "unavailable" for r in rows))
    data = {r["key"]: r for r in rows}
    groups = assess.load(target, "camera", demand.FORECAST)
    truth = assess.dates.french.labels(french/"法国")
    check(len(data) == len(rows))
    results = []
    for key, g in groups.items():
        refs = truth[key]["frames"]
        stream = [data[k] for k in g["order"]]
        stamps = g["stamps"]
        check(stamps == sorted(refs) and g["order"] == [refs[t][2] for t in stamps])
        marks = [(t, refs[t][1]) for t in stamps]
        origin = min(t for t, b in marks if b)
        before, after = [timeline(stream, stamps, mode) for mode in (False, True)]
        first, supplemented = [delay(out, marks, origin) for out in (before, after)]
        results.append(dict(original=first, supplemented=supplemented,
                            queued=sum(x["wait_ns"] > 0 for x in after),
                            alarm_lag=[y["elapsed_ns"]-x["elapsed_ns"]
                                       for r, x, y in zip(stream, before, after, strict=True) if r["alarm"]],
                            max_wait=max(x["wait_ns"] for x in after),
                            max_total=max(x["elapsed_ns"] for x in after)))
    def hits(k):
        return sum(r[k] is not None and r[k] <= 60_000_000_000 for r in results)
    lag = [n for r in results for n in r["alarm_lag"]]
    check(all(t >= 0 for t in lag))
    check(len(results) == 92 and all(r["original"] is None or r["supplemented"] is not None for r in results))
    common = [r["original"]-r["supplemented"] for r in results if r["original"] is not None]
    counts = dict(original=hits("original"), supplemented=hits("supplemented"),
                  earlier=sum(s > 0 for s in common), later=sum(s < 0 for s in common),
                  queued=sum(r["queued"] for r in results), alarms=len(lag),
                  alarms_delayed=sum(n > 0 for n in lag), max_alarm_lag_ms=max(lag)/1e6,
                  max_total_ms=max(r["max_total"] for r in results)/1e6)
    print(json.dumps(counts, sort_keys=True))
    return freeze(target/"到达顺序.json", dict(source=token, summary=counts, details=results,
                  code=replay.fingerprint(sys.modules[__name__]), **replay.source.FLAGS))


if __name__ == "__main__":
    os.umask(0o077)
    print(run(Path(sys.argv[1]), Path(sys.argv[2]), sys.argv[3]))
