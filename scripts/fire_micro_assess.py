"""Compare matched workloads and distinguish candidate coverage from usable detections."""

import argparse
from pathlib import Path

from scripts import fire_site_report as report
from scripts.fire_micro_fit import ARMS
from scripts.fire_micro_replay import BASE, PREVIOUS, NETS, SPLITS, read
from scripts.fire_site_data import checksum, require, seal
from scripts.fire_site_fit import decision
from scripts.fire_site_replay import extra

METHODS = {
    key if mode == "plain" else key + "_vote": (key, mode)
    for key in NETS
    for mode in ("plain", "voted")
}


def data(root, encoded, prior, where, pin, device):
    folder = where / ("replay-" + device)
    manifest = read(folder, "index", pin)
    policy = read(folder, "policy", manifest["policy"])
    require(policy["device"] == device and policy["reference"] == PREVIOUS)
    for module, digest in policy["scripts"].items():
        require(
            module in ("fire_micro_peaks", "fire_micro_replay")
            and checksum(Path(__file__).with_name(module + ".py").read_bytes())
            == digest
        )
    reference = read(prior / "forecast", "index", PREVIOUS)
    current = read(prior / "training", "selected", BASE)
    selected = read(where / "fit", "selected", policy["selection"])
    limits = manifest["limits"]
    for key in NETS:
        rec = (selected if key in ARMS else current)["results"][key]
        require(
            rec["choice"] == decision(rec["history"])
            and rec["choice"]["limit"] == limits[key]
        )
    sets = report.datasets(root, encoded)
    sets["additional"] = prior / "comparison", extra(prior, sets)
    tables = {}
    for name in SPLITS:
        require(policy["inputs"][name] == reference["inputs"][name])
        rows = sets[name][1]
        baseline = read(prior / "forecast", name, reference["results"][name])
        require(len(baseline) == len(rows))
        all_rows = {}
        for key in NETS:
            record = read(folder / name, key, manifest["pins"][name][key])
            require(
                record["arm"] == key
                and record["split"] == name
                and record["policy"] == manifest["policy"]
            )
            all_rows[key] = record["rows"]
        for row, ref, *preds in zip(rows, baseline, *all_rows.values(), strict=True):
            require(row["watch"] == ref["watch"] and row["digest"] == ref["digest"])
            orig = ref["history"]
            require(all((v is None) == (orig["state"] == "unavailable") for v in preds))
            if preds[0] and device == "mps":
                require(preds[0]["plain"] == {k: orig[k] for k in ("box", "score")})
        tables[name] = all_rows
    return sets, tables, limits


def external(prior):
    folder = prior / "高频对照"
    labels = read(folder, "truth", report.TRUTH)
    images = read(folder, "inputs", report.INPUT)
    bases = read(prior / "comparison", "current", report.CURRENT)
    require(
        bases["input"] == report.DECODE
        and bases["models"] == [report.PRIMARY, report.SECONDARY]
    )
    known = {}
    for img, lab in zip(images, labels, strict=True):
        require(
            all(img[k] == lab[k] for k in ("digest", "group", "clock", "elapsed_s"))
        )
        require(known.setdefault(img["digest"], lab["boxes"]) == lab["boxes"])
    return [
        dict(img, boxes=known[img["digest"]]) for img in report.unique(images)
    ], bases["scores"]


def evaluate(base, prediction, limit, mode):
    free = base["good"] and not any(base[key] for key in ("alarm", "cue", "follow"))
    candidate = None
    if prediction is not None:
        item = prediction[mode]
        require(
            item["score"] == prediction["plain"]["score"]
            and prediction["plain"] == prediction["peaks"][0]
        )
        if free and report.eligible(item["score"], limit):
            candidate = report.compact(item["box"])
    return dict(
        ready=prediction is not None, extra=candidate, total=base["cue"] or candidate
    )


def cases(sets, tables, limits, marks, previous, prior):
    other, additional = external(prior)
    records = {}
    for name in ("timeline", "additional", "days"):
        rows = sets[name][1]
        items = []
        bases = (
            additional
            if name == "additional"
            else report.original(previous / "compression", name, rows)
        )
        if name == "timeline":
            zero = report.earliest(marks)
        for i, (v, base) in enumerate(zip(rows, bases, strict=True)):
            require(v["watch"] == base["sha"])
            signals = {key: predictions[i] for key, predictions in tables[name].items()}
            row = dict(
                group=v["group"],
                stamp=v["stamp"],
                digest=v["digest"],
                current=base["cue"],
                weak=base["weak"],
                alarm=base["alarm"],
                follow=base["follow"],
                boxes=[],
                before=False,
                lag=None,
                t=None,
            )
            for method, (key, mode) in METHODS.items():
                row[method] = evaluate(base, signals[key], limits[key], mode)
            if name == "timeline":
                label = marks[i]
                require(all(v[k] == label[k] for k in ("group", "stamp", "digest")))
                lag = v["stamp"] - zero[label["event"]]
                row.update(
                    t=label["t"],
                    lag=lag,
                    before=not label["box"] and lag <= -300,
                    event=label["event"],
                    boxes=[label["box"]]
                    if label["box"] and label["box_status"] == "annotated"
                    else [],
                )
            elif name == "additional":
                label = other[i]
                require(
                    v["digest"] == label["digest"]
                    and v["stamp"] == label["elapsed_s"]
                    and v["group"] == label["group"]
                )
                row["boxes"] = label["boxes"]
            if row["boxes"]:
                row["candidates"] = signals
            items.append(row)
        records[name] = items
    return records


def hits(rows, method):
    def selected(item):
        return item[method]["total"] if method != "current" else item["current"]

    found = [r for r in rows if report.match(selected(r), r["boxes"])]
    return dict(
        located=len(found),
        views=len({r["group"] for r in found}),
        indicated=sum(bool(selected(r)) for r in rows),
    )


def stats(rows, context):
    result = dict(n=len(rows), current=hits(rows, "current"), methods={}, proposals={})
    for method in METHODS:
        prior = {
            r["group"]
            for r in context
            if r["t"] is not None
            and r["t"] < 0
            and (r["alarm"] or r["follow"] or r[method]["total"])
        }
        clean = hits([r for r in rows if r["group"] not in prior], method)
        result["methods"][method] = dict(
            **hits(rows, method), clean_views=clean["views"]
        )
    # Coverage is a diagnostic ceiling only. No best-overlap proposal is
    # returned to the reviewer. Never derive a cutoff from this table.
    for key in NETS:
        available = [r for r in rows if r["candidates"][key]]

        def correct(item, top):
            return any(
                report.match(p["box"], item["boxes"])
                for p in item["candidates"][key]["peaks"][:top]
            )

        result["proposals"][key] = dict(
            ready=len(available),
            one=sum(correct(r, 1) for r in available),
            twenty=sum(correct(r, 20) for r in available),
            refined=sum(
                report.match(r["candidates"][key]["voted"]["box"], r["boxes"])
                for r in available
            ),
        )
    return result


def workload(rows):
    return dict(
        n=len(rows),
        alarms=sum(r["alarm"] for r in rows),
        methods={m: report.burden([r for r in rows if r[m]["extra"]]) for m in METHODS},
    )


def summary(records):
    whole = records["timeline"]
    marked = [r for r in whole if r["boxes"]]
    external = [r for r in records["additional"] if r["boxes"]]
    return dict(
        strict=stats([r for r in marked if 0 <= r["t"] < 60], whole),
        edge=stats([r for r in marked if r["t"] == 60], whole),
        event=stats([r for r in marked if 0 <= r["lag"] < 60], whole),
        all=stats(marked, whole),
        external=stats(external, []),
        before=workload([r for r in whole if r["before"]]),
        days=workload(records["days"]),
    )


def onset(whole):
    """Use one clock per incident. Never feed annotation-based diagnostics to a detector."""
    start = [r for r in whole if r["boxes"] and 0 <= r["lag"] < 60]
    edge = [r for r in whole if r["boxes"] and r["lag"] == 60]
    events = {r["event"] for r in start + edge}
    methods = {}
    for name in ("current", *METHODS):

        def found(row):
            box = row["current"] if name == "current" else row[name]["total"]
            return report.match(box, row["boxes"])

        early = {r["event"] for r in start if found(r)}
        last = {r["event"] for r in edge if found(r)}
        methods[name] = dict(
            before=len(early),
            added_at_60=len(last - early),
            inclusive=len(early | last),
        )

    def centered(box, references):
        x, y = (box[0] + box[2]) / 2, (box[1] + box[3]) / 2
        return any(lx <= x <= rx and ty <= y <= by for lx, ty, rx, by in references)

    proposals = {}
    for key in NETS:
        freq = dict(unavailable=0, first=0, other=0, center_only=0, outside=0)
        for row in start:
            candidate = row["candidates"][key]
            if not candidate:
                freq["unavailable"] += 1
                continue
            peaks = candidate["peaks"][:20]
            for i, peak in enumerate(peaks):
                if report.match(peak["box"], row["boxes"]):
                    freq["other" if i else "first"] += 1
                    break
            else:
                inside = any(centered(p["box"], row["boxes"]) for p in peaks)
                freq["center_only" if inside else "outside"] += 1
        proposals[key] = freq
    return dict(
        events=len(events),
        frames=len(start),
        edge_frames=len(edge),
        methods=methods,
        proposals_before_60=proposals,
        acceptance=False,
        field_evidence=False,
    )


def compare(tables, cpu, limits):
    checks = {}
    for key in NETS:
        counts = dict(n=0, guarded=0, raw=0, plain=0, voted=0, score=0.0)
        for split in SPLITS:
            for a, b in zip(tables[split][key], cpu[split][key], strict=True):
                require((a is None) == (b is None))
                if a is None:
                    continue
                u, v = a["plain"]["score"], b["plain"]["score"]
                counts["n"] += 1
                counts["score"] = max(counts["score"], abs(u - v))
                limit = limits[key]
                counts["raw"] += int((u > limit) != (v > limit))
                counts["guarded"] += int(
                    report.eligible(u, limit) != report.eligible(v, limit)
                )
                for mode in ("plain", "voted"):
                    if max(u, v) > limit + report.MARGIN:
                        counts[mode] += int(
                            report.overlap(a[mode]["box"], b[mode]["box"]) < 0.999
                        )
        checks[key] = counts
    return checks


def run(root, encoded, prior, previous, dest, pin, cpu=None):
    groups, tables, limits = data(root, encoded, prior, dest, pin, "mps")
    checks = None
    if cpu:
        _, reference, fixed = data(root, encoded, prior, dest, cpu, "cpu")
        require(
            limits == fixed
            and read(
                dest / "replay-mps",
                "policy",
                read(dest / "replay-mps", "index", pin)["policy"],
            )["selection"]
            == read(
                dest / "replay-cpu",
                "policy",
                read(dest / "replay-cpu", "index", cpu)["policy"],
            )["selection"]
        )
        checks = compare(tables, reference, limits)
    labels = report.source(root)["timeline"]
    raw = cases(groups, tables, limits, labels, previous, prior)
    scores = summary(raw)
    payload = dict(
        index=pin,
        additional=report.TRUTH,
        current=report.CURRENT,
        base=report.RESULT,
        margin=report.MARGIN,
        metrics=scores,
    )
    if checks:
        cpu_records = cases(groups, reference, limits, labels, previous, prior)
        payload.update(
            cpu=cpu,
            checks=checks,
            other=summary(cpu_records),
        )
    result = seal(dest / ("verified.json" if checks else "measured.json"), payload)
    if checks:
        comparison = onset(raw["timeline"])
        alternative = onset(cpu_records["timeline"])
        seal(
            dest / "onset.json", dict(verified=result, mps=comparison, cpu=alternative)
        )
    return (
        result,
        groups,
        raw,
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    for item in ("root", "encoded", "prior", "previous", "dest"):
        parser.add_argument(item, type=Path)
    parser.add_argument("--pin", required=True)
    parser.add_argument("--cpu")
    args = parser.parse_args()
    print(
        run(
            args.root,
            args.encoded,
            args.prior,
            args.previous,
            args.dest,
            args.pin,
            args.cpu,
        )[0]
    )
