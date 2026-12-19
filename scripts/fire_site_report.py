"""Compare local plume candidates against the same watch images, with abstentions."""

import argparse
import json
from pathlib import Path

from generic_agents.fire_watch_focus import compact
from scripts.fire_bench import PRIMARY, SECONDARY
from scripts.fire_camera_interval import overlap
from scripts.fire_camera_jpeg_score import RESULT
from scripts.fire_native_coverage import burden
from scripts.fire_site_external import INPUT, unique
from scripts.fire_site_fit import ARMS, checked, earliest, require, seal, source
from scripts.fire_site_replay import DECODE, datasets, extra

TRUTH = "c175c260ab63fafda277af198b80547ae9665054bf3bbdb45c4eeed52f146b9a"
CURRENT = "9098579c573ba9756a7650d321b6235304cb3822ef194e1702da321cd2a4a867"


OPTIONS = (*ARMS, "agreement")


def original(dest, name, rows):
    index = json.loads(checked(dest / "index.json", RESULT))
    scores = [None] * len(rows)
    for file, pin in index["parts"][name].items():
        block = json.loads(checked(dest / name / file, pin))
        require(block["policy"] == index["policy"])
        for row in block["items"]:
            i = row["index"]
            require(0 <= i < len(rows) and scores[i] is None and rows[i]["digest"] == row["digest"])
            scores[i] = row["scores"]["72"]
    require(all(scores))
    return scores


# Suppress only marginal *additional review* scores. This guard is never
# applied to live alarms, the main detector, or existing operator cues.
MARGIN = 1e-5


def eligible(score, cutoff):
    require(0.0 <= score <= 1.0 and 0.0 <= cutoff <= 1.0)
    return score > cutoff + MARGIN


def decide(base, preds, limits):
    free = base["good"] and not any(base[k] for k in ("alarm", "cue", "follow"))
    row = dict(current=base["cue"], alarm=base["alarm"], follow=base["follow"], weak=base["weak"])
    for arm, cut in limits.items():
        pred = preds[arm]
        ready = pred["state"] == "ok"
        candidate = compact(pred["box"]) if ready and eligible(pred["score"], cut) else None
        added = candidate if free else None
        row[arm] = dict(
            ready=ready, extra=added, total=base["cue"] or added, peak=pred.get("box"), accepted=candidate
        )
    # Evaluate agreement as an additional review request only. Never modify
    # the current alert, follow-up or existing operator cue.
    first, second = row["history"], row["rank"]

    def agree(key):
        a, b = first[key], second[key]
        return a if a and b and overlap(a, b) >= 0.5 else None

    row["agreement"] = dict(
        ready=first["ready"] and second["ready"],
        peak=agree("peak"),
        accepted=agree("accepted"),
        extra=agree("extra"),
        total=base["cue"] or agree("extra"),
    )
    return row


def match(box, refs):
    return any(overlap(box, other) >= 0.5 for other in refs)


def tally(rows):
    def hits(access):
        marked = [r for r in rows if access(r)]
        good = [r for r in marked if match(access(r), r["boxes"])]
        return dict(cues=len(marked), correct=len(good), groups=len({r["group"] for r in good}))

    out = dict(
        n=len(rows),
        groups=len({r["group"] for r in rows}),
        current=hits(lambda r: r["current"]),
        alarms=sum(r["alarm"] for r in rows),
        located_alarms=hits(lambda r: r["current"] if r["alarm"] else None),
    )
    for arm in OPTIONS:
        measures = {}
        for key in ("peak", "accepted", "extra", "total"):
            measures[key] = hits(lambda r, k=key, a=arm: r[a][k])
        out[arm] = dict(available=sum(r[arm]["ready"] for r in rows), **measures)
    return out


def burden_report(rows):
    return dict(
        n=len(rows),
        current=burden([r for r in rows if r["current"]]),
        alarms=sum(r["alarm"] for r in rows),
        **{
            arm: dict(
                available=sum(r[arm]["ready"] for r in rows), **burden([r for r in rows if r[arm]["extra"]])
            )
            for arm in OPTIONS
        },
    )


def summary(records, sets, additional):
    answer = {}
    for name, data in records.items():
        if name == "days":
            answer[name] = burden_report(data)
        elif name == "additional":
            refs = additional
            for r, item in zip(data, refs, strict=True):
                require(
                    (item["group"], item["elapsed_s"], item["digest"])
                    == (r["group"], r["stamp"], r["digest"])
                )
                r["boxes"] = item["boxes"]
            positives = [r for r in data if r["boxes"]]
            answer[name] = dict(
                marked=tally(positives),
                empty=burden_report([r for r in data if not r["boxes"]]),
                groups={
                    g: tally([r for r in positives if r["group"] == g])
                    for g in sorted({r["group"] for r in data})
                },
            )
        else:
            marks = sets[name]
            zero = earliest(marks)
            positive, previous = [], []
            for r, item in zip(data, marks, strict=True):
                require(all(r[k] == item[k] for k in ("group", "stamp", "digest")))
                if item["box"] and (name != "timeline" or item["box_status"] == "annotated"):
                    positive.append(
                        dict(r, boxes=[item["box"]], t=item["t"], delay=item["stamp"] - zero[item["event"]])
                    )
                if not item["box"] and item["stamp"] <= zero[item["event"]] - 300:
                    previous.append(r)
            # Distinguish additional review cues from alerts. Include every earlier
            # observation in the same camera sequence for this stricter check.
            clean = {}
            for arm in OPTIONS:
                alerted = {
                    r["group"]
                    for r, item in zip(data, marks, strict=True)
                    if item["t"] < 0 and (r["alarm"] or r[arm]["total"] or r["follow"])
                }
                clean[arm] = {
                    str(t): len(
                        {
                            r["group"]
                            for r in positive
                            if 0 <= r["t"] <= t
                            and match(r[arm]["extra"], r["boxes"])
                            and r["group"] not in alerted
                        }
                    )
                    for t in (59, 60)
                }
            answer[name] = dict(
                marked=tally(positive),
                earlier=burden_report(previous),
                clean=clean,
                early=tally([r for r in positive if 0 <= r["t"] < 60]),
                inclusive=tally([r for r in positive if 0 <= r["t"] <= 60]),
                first_view=tally([r for r in positive if 0 <= r["delay"] < 60]),
            )
    return answer


def assemble(root, encoded, dest, previous, pin, current, cpu=None):
    folder = dest / "forecast"
    frozen = json.loads(checked(folder / "index.json", pin))
    require(set(frozen["results"]) == {"valid", "timeline", "days", "additional"})
    if cpu:
        folder = dest / "cpu"
        replay = json.loads(checked(folder / "report.json", cpu))
        require(replay["forecast"] == pin and replay["margin"] == MARGIN)
        require(set(replay["outputs"]) == set(frozen["results"]))
        frozen["results"] = replay["outputs"]
    selection = json.loads(checked(dest / "training" / "selected.json", frozen["selection"]))
    limits = {k: selection["results"][k]["choice"]["limit"] for k in ARMS}
    reference = json.loads(checked(dest / "comparison" / "current.json", current))
    require(reference["input"] == DECODE and reference["models"] == [PRIMARY, SECONDARY])
    sets = datasets(root, encoded)
    sets["additional"] = None, extra(dest, sets)
    records = {}
    for name, digest in frozen["results"].items():
        rows = sets[name][1]
        archive = (
            reference["scores"] if name == "additional" else original(previous / "compression", name, rows)
        )
        guesses = json.loads(checked(folder / (name + ".json"), digest))
        records[name] = []
        for row, base, pred in zip(rows, archive, guesses, strict=True):
            require(row["watch"] == pred["watch"] == base["sha"] and row["digest"] == pred["digest"])
            records[name].append(
                dict(
                    group=row["group"],
                    stamp=row["stamp"],
                    digest=row["digest"],
                    **decide(base, pred, limits),
                )
            )
    return records


def run(root, encoded, dest, previous, pin, current, cpu=None):
    records = assemble(root, encoded, dest, previous, pin, current, cpu)
    truth = json.loads(checked(dest / "高频对照" / "truth.json", TRUTH))
    images = json.loads(checked(dest / "高频对照" / "inputs.json", INPUT))
    fields = ("digest", "group", "clock", "elapsed_s")
    known = {}
    for img, label in zip(images, truth, strict=True):
        require(all(label[f] == img[f] for f in fields))
        require(known.setdefault(img["digest"], label["boxes"]) == label["boxes"])
    refs = [dict(img, boxes=known[img["digest"]]) for img in unique(images)]
    scores = summary(records, source(root), refs)
    return seal(
        (dest / "cpu" if cpu else dest) / "outcomes.json",
        dict(
            margin=MARGIN,
            forecast=pin,
            archive=RESULT,
            extra=current,
            labels=TRUTH,
            results=scores,
            **({"cpu": cpu} if cpu else {}),
        ),
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    for arg in ("root", "encoded", "dest", "previous"):
        parser.add_argument(arg, type=Path)
    parser.add_argument("--forecast", required=True)
    parser.add_argument("--current", default=CURRENT)
    parser.add_argument("--cpu")
    args = parser.parse_args()
    print(
        run(
            args.root.resolve(),
            args.encoded,
            args.dest,
            args.previous,
            args.forecast,
            args.current,
            args.cpu,
        )
    )
