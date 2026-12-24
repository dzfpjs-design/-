"""Build a private, read-only viewer from reverified development results and original photos."""
import argparse
from hashlib import sha256
import json
import os
from pathlib import Path
from tempfile import NamedTemporaryFile
from urllib.parse import quote
from datetime import datetime
from zoneinfo import ZoneInfo

from scripts import fire_sage_control as control, fire_sage_control_score as score
from scripts import fire_sage_control_days as days
from scripts.fire_joint_archive import read, require
from scripts.fire_blind_infer import freeze
from scripts.fire_sage import box

REVIEW = "8e74910b8be7e2b8720ca39adc359fb66632cfb70353e948bb27c34f51b3d72d"


def title_for(source, group, views):
    if source == "joint":
        return views[group]["title"]
    if source == "france50":
        return group.rsplit("_", 1)[0].split("_", 1)[-1].replace("-", " ").title()
    camera, direction, *_ = group.rsplit("_", 1)[-1].split("-")
    site = {"bm": "Big Black Mountain", "om": "Otay Mountain", "lp": "Lyons Peak"}[camera]
    return site + " " + {"n": "北向", "s": "南向", "w": "西向", "e": "东向"}[direction]


def extra_work(root, days_archive, output, photo):
    pairs, saved, baseline = days.inputs(root, days_archive)
    grids = days.recover(root, output, pairs, saved, 0)
    result = days.count(pairs, saved, baseline, grids)
    freeze(output / "day-summary.json", result)
    previous, work, hours = {}, [], {}
    for (folder, now, prior), reference in zip(pairs, baseline, strict=True):
        group, stamp = now["group"], now["stamp"]
        if prior is None:
            continue
        actual = grids.get(now["digest"], set())
        old = previous.get((group, prior["stamp"], prior["digest"]))
        previous[group, stamp, now["digest"]] = actual
        new = actual - (old or set())
        if not new or reference["dual"]:
            continue
        hour = datetime.fromtimestamp(stamp, ZoneInfo("America/Los_Angeles")).strftime("%Y-%m-%d %H")
        hours[hour] = hours.get(hour, 0) + 1
        work.append(dict(title="Boucher Hill 西向", section="新增复看", at=stamp, offset=None,
                         current=photo(folder, now), previous=photo(folder, prior), gap=stamp-prior["stamp"],
                         actual=sorted(actual), still=None, new=sorted(new) if old is not None else None,
                         truth=None, baseline=None, hasBaseline=True))
    require(len(work) == result["methods"]["new"]["added"], "Workload changed")
    freeze(output / "local-hours.json", hours)
    return work


def build(root, archive, output, days_archive):
    root, archive, output = root.resolve(), archive.resolve(), output.resolve()
    require(archive.is_relative_to(root) and output.is_relative_to(root), "Keep review under research root")
    rows = control.run(root, archive, output)
    truth = score.labels(root)
    freeze(output / "summary.json", score.evaluate(rows, truth))
    freeze(output / "matched.json", score.matched(rows, truth, root))
    review = json.loads(read(archive / "review.json", pin=REVIEW))
    views = {v["group"]: v for case in review["cases"] for v in case["cameras"]}
    main = {(m["group"],m["stamp"]): m["dual"] for m in json.loads(
        read(root / "烟羽专用训练/history/test.baseline.json", pin=score.HISTORY))}
    for group, camera in views.items():
        for frame in camera["frames"]:
            temporal = frame["temporal"]
            main[group,frame["at"]] = temporal["box"] if temporal["response"] else None

    def photo(folder, item):
        target = folder / item["file"]
        require(target.resolve().is_relative_to(root) and target.resolve().is_relative_to(folder.resolve()),
                "Invalid photo path")
        require(sha256(read(target, limit=16000000)).hexdigest() == item["digest"], "Changed image")
        return quote(os.path.relpath(target, output))

    data, seen = [], {}
    for row, pair in zip(rows, control.comparison(root, archive), strict=True):
        src, g, at, base, now, before, _ = pair
        identity = control.identity(pair)
        require(identity == {k:row[k] for k in identity}, "Wrong camera")
        actual = control.regions(row["actual"])
        prev = seen.get((src, g, at-row["gap"]))
        residual = None if prev is None else [i for i in actual if i not in prev]
        seen[src,g,at] = actual
        title = title_for(src, g, views)
        if src == "joint":
            offset = at - views[g]["onset"]
            gt = None
            section = title
        else:
            _, offset, status, gt = truth[src, g, at]
            if status != "annotated":
                gt = None
            section = "法国" if src == "france50" else (
                "起烟前" if status == "pre_onset" else "未标注" if gt is None else
                "首分钟" if 0 <= offset <= 60 else "首分钟后")
        data.append(dict(title=title, at=at, section=section, offset=offset, gap=row["gap"],
                         current=photo(base, now), previous=photo(base, before), truth=gt,
                         actual=actual, still=control.regions(row["still"]), new=residual,
                         hasBaseline=(g,at) in main, baseline=main.get((g,at))))
    data.extend(extra_work(root, days_archive, output, photo))
    payload = json.dumps(dict(frames=data, tiles=[box(i) for i in range(45)]), allow_nan=False,
                         ensure_ascii=False, separators=(",", ":")).replace("<", "\\u003c")
    html = Path(__file__).with_suffix(".html").read_text(encoding="utf8")
    return html.replace("__FIRE_DATA__", payload)


if __name__ == "__main__":
    os.umask(0o077)
    cli = argparse.ArgumentParser(description=__doc__)
    for arg in ("root", "archive", "output", "days_archive"):
        cli.add_argument(arg, type=Path)
    args = cli.parse_args()
    page = build(args.root, args.archive, args.output, args.days_archive)
    target = args.output / "烟羽位置对照.html"
    with NamedTemporaryFile(dir=args.output, delete=False) as temp:
        temp.write(page.encode())
    os.replace(temp.name, target)
    print(sha256(target.read_bytes()).hexdigest())
