"""Score frozen development decisions only, including all empty sampling windows."""

from collections import Counter
import os
from pathlib import Path
import sys

from scripts import fire_opening_overlap as dates, fire_stream_replay as replay
from scripts.fire_blind_infer import check, freeze
from scripts.fire_blind_server import private_folder

policy = replay.policy
ARMS = policy.ARMS
FLAGS = replay.source.FLAGS


def load(target, part, token):
    folder = target/("采样-"+part)
    private_folder(folder)
    index = replay.bound(folder/"index.json", token)
    plan = replay.bound(folder/"plan.json", index["plan"])
    check(index["part"] == part and len(index["groups"]) == replay.LENGTHS[part])
    check(plan["code"] == replay.fingerprint(replay) and plan["modules"][0] == replay.fingerprint(policy))
    check(plan["arms"] == list(ARMS) and plan["settings"] == {k: list(v) for k, v in policy.CLOCKS.items()})
    answer = {}
    for name, pin in index["groups"].items():
        group = replay.bound(folder/(name+".json"), pin)
        check(group["name"] == name and group["plan"] == index["plan"])
        answer[name] = group
    check(sum(len(g["order"]) for g in answer.values()) == replay.source.COUNTS[part])
    return answer


def unpack(group, one):
    seen = one["visited"]
    calls = set(one["alarms"])
    check(seen == sorted(set(seen)) and calls.issubset(seen) and 0 <= one["extra"] <= len(seen))
    cues = {int(k): v for k, v in one["cues"].items()}
    check(calls.issubset(cues) and cues.keys() <= set(seen))
    check(not seen or (seen[0] >= 0 and seen[-1] < len(group["order"])))
    for boxes in cues.values():
        check(len(boxes) == len(ARMS) and all(b is None or policy._box(b) for b in boxes))
        check(not boxes[0] or all(x == boxes[0] for x in boxes))
    return seen, calls, cues


def marked_summary(group, one, ref, arm):
    seen, calls, cues = unpack(group, one)
    before, after, precise = [], [], []
    coverage = sum(ref[i][0] >= 0 for i in seen)
    for i in seen:
        boxes = cues.get(i)
        if not boxes or not boxes[arm]:
            continue
        t, marks = ref[i]
        if t < 0:
            before.append(i)
        else:
            after.append(i)
            if any(policy._aligned(boxes[arm], b, .50) for b in marks):
                precise.append(i)
    first = ref[precise[0]][0] if precise else None
    return dict(images=len(seen), extra=one["extra"], no_frame=int(coverage == 0), alarms=len(calls),
                before_mark=int(bool(before)), clean=int(bool(precise) and not before), hit=int(bool(precise)),
                accurate_first=int(bool(precise) and precise[0] == after[0]), off_first=int(bool(after)
                and after[0] not in precise), alerts=len(before)+len(after), initial=int(first == 0),
                missed=int(coverage > 0 and not precise), first=first)


def summarize(entries, phases):
    fields = entries[0][0].keys()-{"first"}
    sums = [dict(sorted((k, sum(v[k] for v in phase)) for k in fields)) for phase in entries]
    check(len(sums) == phases)
    return dict(total={k: sum(s[k] for s in sums) for k in sorted(fields)}, phases=sums)


def camera(groups, root, french):
    folder = french/"法国"
    references = dates.french.labels(folder)
    inventory = dates.french.read(folder, "inventory", dates.french.INVENTORY)
    _, subset = dates.overlap(inventory["groups"], dates.previous(root))
    check(len(subset) == 16 and groups.keys() == references.keys() and set(subset) <= groups.keys())
    originals = replay.source.opening.load(folder, french/"法国判读", "france")
    truth = {}
    for name, g in groups.items():
        frames = references[name]["frames"]
        check(g["stamps"] == sorted(frames) and [frames[t][2] for t in sorted(frames)] == g["order"])
        origin = min(t for t, (label, _, _) in frames.items() if label == "smoke")
        truth[name] = [(t-origin, frames[t][1]) for t in sorted(frames)]
        check(any(t < 0 for t, _ in truth[name]))
        check(all(bool(boxes) == (0 <= t < 60) and t < 60 for t, boxes in truth[name]))
        seen, calls, cues = unpack(g, g["series"]["full"][0])
        check(seen == list(range(len(frames))))
        for i in seen:
            previous = originals[g["order"][i]]["decisions"]["temporal"]
            check(previous["alarm"] == (i in calls) and previous["box"] == cues.get(i, [None])[0],
                  "Full-rate camera baseline changed")

    def audit(names):
        out = {}
        for setting, (interval, _) in policy.CLOCKS.items():
            n = max(1, interval)
            heads = {}
            for arm, label in enumerate(ARMS):
                results = [[marked_summary(groups[k], groups[k]["series"][setting][phase], truth[k], arm)
                            for k in names] for phase in range(n)]
                summary = summarize(results, n)
                check(all(row["hit"]+row["no_frame"]+row["missed"] == len(names)
                          for row in summary["phases"]))
                heads[label] = summary
            out[setting] = heads
        return out

    return dict(all=audit(sorted(groups)), separate=audit(sorted(subset)), separate_groups=sorted(subset))


def movie_summary(group, one, arm):
    seen, calls, cues = unpack(group, one)
    chosen = [i for i in seen if i in cues and cues[i][arm]]
    base = [i for i in seen if i in cues and cues[i][0]]
    first = group["stamps"][chosen[0]] if chosen else None
    return dict(images=len(seen), extra=one["extra"], no_frame=int(not seen), alarms=len(calls),
                hit=int(bool(chosen)), alerts=len(chosen), added=len(chosen)-len(base),
                earlier=int(bool(base and chosen[0] < base[0])), primary=int(bool(calls)),
                new=int(bool(chosen and not base)), first=first)


def movie(groups):
    check(set(groups) == set(replay.source.clips.source.SITES))
    result = {}
    for prefix, count in (("pos", 13), ("neg", 9)):
        selection = [g for k, g in groups.items() if k.startswith(prefix)]
        check(len(selection) == count)
        check(all(all(a < b for a, b in zip(g["stamps"], g["stamps"][1:])) for g in selection))
        settings = {}
        for setting, (interval, _) in policy.CLOCKS.items():
            n = max(interval, 1)
            settings[setting] = {label: summarize(
                [[movie_summary(g, g["series"][setting][phase], arm) for g in selection]
                 for phase in range(n)], n) for arm, label in enumerate(ARMS)}
        result[prefix] = settings
    return result


def weather(groups):
    result = {}
    for prefix in ("fog", "clear"):
        selection = [g["records"] for k, g in groups.items() if k.startswith(prefix)]
        check(len(selection) == 10 and all(len(group) == 180 for group in selection))
        arms = {}
        for arm, label in enumerate(ARMS[:-1]):
            stats = Counter()
            for group in selection:
                stats["primary_clips"] += int(any(r["alarm"] for r in group))
                stats["new_clips"] += int(any(r["added"][arm] and not r["existing"] for r in group))
                for r in group:
                    add = bool(r["added"][arm]) and not r["existing"]
                    stats.update(images=1, primary=int(r["alarm"]), original=int(r["existing"]),
                                 added=int(add), limited=int(add and not r["good"]),
                                 additional_to_alarm=int(bool(r["added"][arm]) and not r["alarm"]))
            arms[label] = dict(stats)
        result[prefix] = arms
    return result


def run(root, french, target, part, token):
    groups = load(target, part, token)
    if part == "camera":
        result = camera(groups, root, french)
    elif part == "video":
        result = movie(groups)
    else:
        check(part == "weather")
        result = weather(groups)
    return freeze(target/(part+"-score.json"), dict(part=part, source=token, result=result,
                  code=replay.fingerprint(sys.modules[__name__]), **FLAGS))


if __name__ == "__main__":
    os.umask(0o077)
    print(run(*map(Path, sys.argv[1:4]), *sys.argv[4:]))
