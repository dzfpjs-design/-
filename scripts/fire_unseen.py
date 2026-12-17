"""Freeze whole camera dates before retrieving any FIgLib exposure (research only)."""
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from pathlib import Path
from urllib.parse import unquote
from zoneinfo import ZoneInfo
import argparse
import os
import re

from scripts.fire_corpus import BASE, FILTER, request, save, sha
from scripts.fire_fresh_source import freeze, prior, read, require

ARCHIVE = "89fdc903cab8d03740a3c76b5d6c9ae1f4df9dd0122ecc1d6eceb9f74f105067"
PRIOR = "41f97e800eec57befc3c5fa577d4f9059445a7387acd95ee071ddddccae14809"
FILE = re.compile(r'(\d{10})_((?:%2B|[-+])\d{5})\.jpg')
PLAN = "3859d04967cec080e43fa64f7af391dfa84ecc1effcdf70a75bf20a64ce636b0"
ZONE = ZoneInfo("America/Los_Angeles")


def exclusion(root):
    dates = prior(root)
    for k in ("新增序列/hpwren", "首分钟补标/extra", "跟踪核验"):
        for row in read(root / k / "inputs.json"):
            if row["group"][:8].isdigit():
                dates.add(row["group"][:8])
    require(sha(",".join(sorted(dates)).encode()) == PRIOR, "Previous inventory changed")
    fr = {row["day"].replace("-", "") for k in ("外部烟羽/selection", "追加日期/dates")
          for row in read(root / (k + ".json"))}
    satellite = set(re.findall(r'20\d{6}', (root / "火场边界/inputs.json").read_text()))
    return dates, fr, satellite


def exposures(html):
    # Some public links append an extra %2B to .jpg. The visible file name and
    # the link must match exactly, apart from this documented trailing suffix.
    by_stamp = defaultdict(dict)
    for link, name in re.findall(r'<a href=([^>]+)>([^<]*\.jpg)</a>', html):
        name = name.replace("+", "%2B")
        match = FILE.fullmatch(name)
        require(match and link in (name, name + "%2B"), "Unexpected archive name")
        stamp, t = int(match[1]), int(unquote(match[2]))
        require(t not in by_stamp[stamp], "Duplicate exposure")
        by_stamp[stamp][t] = name
    require(by_stamp, "Empty archive")
    clocks = Counter(stamp - t for stamp, offsets in by_stamp.items() for t in offsets)
    centers = [c for c, count in clocks.items() if count == len(by_stamp)]
    require(len(centers) == 1, "Inconsistent archive offsets")
    center = centers[0]
    rows = []
    for stamp, options in sorted(by_stamp.items()):
        t = stamp - center
        require(set(options) <= {t, -t}, "Unrelated offset alias")
        if -1210 <= t <= 310:
            rows.append(dict(stamp=stamp, t=t, href=options[t]))
    require(len(rows) == 26 and abs(rows[0]["t"] + 1200) <= 5
            and abs(rows[-1]["t"] - 300) <= 5 and any(0 <= r["t"] <= 60 for r in rows)
            and all(50 <= b["stamp"] - a["stamp"] <= 70 for a, b in zip(rows, rows[1:])),
            "Incomplete minute sequence")
    return center, rows, len(clocks) != 1


def choose(entries):
    # One view per date. Prefer unambiguous archives, an exact zero exposure,
    # then the stable archive name. Never use image content or detector output.
    def priority(g):
        return (g["aliases"], not any(x["t"] == 0 for x in g["frames"]), g["group"])
    return [min(entries[k], key=priority) for k in sorted(entries)]


def plan(root, work):
    dates, fr, satellite = exclusion(root)
    index = request(BASE + "index.html", work / "archive.html")
    require(sha(index) == ARCHIVE, "Archive inventory changed")
    groups = set(re.findall(r'href=[\'"]?(\d{8}_[A-Za-z0-9_.-]+)/index\.html', index.decode()))
    choices, rejected, catalogs = defaultdict(list), {}, {}
    for group in sorted(groups):
        day = group[:8]
        if not ("20240101" <= day <= "20261115") or day in dates:
            continue
        if re.search(FILTER + "|mulch", group.lower()) or not group.endswith("-mobo-c"):
            rejected[group] = "non-target or non-color"
            continue
        data = request(BASE + group + "/index.html", work / "catalog" / group / "index.html")
        catalogs[group] = sha(data)
        try:
            center, frames, aliases = exposures(data.decode())
        except ValueError as exc:
            rejected[group] = str(exc)
            continue
        civil = datetime.fromtimestamp(center, ZONE)
        require(civil.strftime("%Y%m%d") == day, "Wrong date")
        choices[day].append(dict(group=group, zero=center, frames=frames, aliases=aliases,
                                 wall_time=civil.isoformat(), daytime=7 <= civil.hour < 19,
                                 french_day_overlap=day in fr, satellite_day_overlap=day in satellite))
    selected = choose(choices)
    require(selected, "Empty selection")
    result = dict(archive=ARCHIVE, prior=PRIOR, catalogs=catalogs, rejected=rejected,
                  candidates={k: [x["group"] for x in v] for k, v in choices.items()},
                  selected=selected)
    freeze(work / "truth" / "selection.json", result)
    verify_plan(work)
    return result


def verify_plan(work):
    require(sha((work / "truth" / "selection.json").read_bytes()) == PLAN, "Plan changed")


def fetch(work):
    verify_plan(work)
    selection = read(work / "truth" / "selection.json")
    require(selection["archive"] == ARCHIVE and selection["prior"] == PRIOR, "Wrong plan")
    jobs = [(event["group"], r["href"]) for event in selection["selected"] for r in event["frames"]]
    require(len(jobs) <= 400, "Unexpected transfer size")

    def get(job):
        group, name = job
        require(re.fullmatch(r'\d{8}_[A-Za-z0-9_.-]+', group) and FILE.fullmatch(name),
                "Unexpected source path")
        key = sha((group + "/" + name).encode())
        path = work / "raw" / (key + ".jpg")
        try:
            data = request(BASE + group + "/" + name, path, jpeg=True)
            return dict(key=key, digest=sha(data), bytes=len(data))
        except Exception as exc:
            return dict(key=key, error=type(exc).__name__)

    done = []
    with ThreadPoolExecutor(max_workers=3) as pool:
        for result in pool.map(get, jobs):
            done.append(result)
            save(work / "progress.json", done)
    require(not any("error" in r for r in done), "Incomplete transfer. Resume with fetch")
    freeze(work / "truth" / "received.json", done)


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("task", choices=("plan", "fetch", "seal"))
    p.add_argument("root", type=Path)
    opt = p.parse_args()
    os.umask(0o077)
    work = opt.root / "独立首烟"
    (work / "truth").mkdir(parents=True, exist_ok=True)
    if opt.task == "plan":
        plan(opt.root, work)
    elif opt.task == "fetch":
        fetch(work)
    else:
        from scripts.fire_unseen_seal import seal
        seal(opt.root, work, plan(opt.root, work))


if __name__ == "__main__":
    main()
