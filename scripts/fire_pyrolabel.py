"""Freeze additional French source boxes before model use. Never infer incident IDs."""
import argparse
from collections import Counter, defaultdict
from datetime import datetime
import json
import re
from pathlib import Path

from scripts import fire_external_fetch as source
from scripts.fire_fesb import digest, seal
from scripts.fire_matched import old
from scripts.fire_season_external import check_member, download, local_name

LEGACY = re.compile(r"(pyronear_(?:brison|marguerite|st_peray|valbonne|courmettes|ferion|cabanelle|salaunes_\d)_\d)_"
                    r"(20\d\d_\d\d_\d\dT\d\d_\d\d_\d\d)", re.I)
FOLDER = "火情原始标注"


def exclusions(base):
    dates, _ = old(base)
    for row in json.loads((base/"同源复测"/"inputs.json").read_bytes()):
        dates.add(row["source_date"])
    for directory in ("新时序盲样", "季节值守/境外背景"):
        dates.update(re.findall(r"202\d-\d\d-\d\d", (base/directory/"manifest.json").read_text()))
    return sorted(dates)


def parse(member):
    p = Path(member)
    if (len(p.parts) != 5 or p.parts[:2] != ("pyronear2025", "data")
            or p.parts[2] not in ("train", "test", "val") or p.suffix != ".jpg"):
        return
    match = LEGACY.fullmatch(p.stem)
    if match and match[1].lower() == p.parts[3].lower():
        return match[1].lower(), datetime.strptime(match[2], "%Y_%m_%dT%H_%M_%S")
    match = source.FRENCH.fullmatch(p.stem)
    if match and match[2] == p.parts[3]:
        return match[1]+"_"+match[2], datetime.strptime(match[3], "%Y-%m-%dT%H-%M-%S")


def select(z, dates):
    """Use each camera-day's first positive sidecar and its labelled +/-60s window."""
    views, excluded = defaultdict(list), set(dates)
    for name in z.NameToInfo:
        key = parse(name)
        if key is None:
            continue
        view, time = key
        day = time.date().isoformat()
        if day in excluded:
            continue
        p = Path(name)
        label = str(p.parent/"labels"/(p.stem+".txt"))
        # Missing sidecars have unknown semantics. Never pretend that they were empty.
        views[day, view].append((time, name, label if label in z.NameToInfo else None))
    for (day, view), rows in sorted(views.items()):
        times = [t for t, _, label in rows if label and z.getinfo(label).file_size]
        if not times:
            continue
        first = min(times)
        files, absent = [], []
        for t, name, label in sorted(rows):
            delta = int((t-first).total_seconds())
            if abs(delta) > 60:
                continue
            if not label:
                absent.append(name)
                continue
            files.append(dict(time=t.isoformat(), delta=delta, image=name, label=label))
        if len(set(f["time"] for f in files)) != len(files):
            raise ValueError("重复拍摄时刻")
        site = view.rsplit("_", 1)[0] if view.startswith("pyronear_") else view.split("_")[1].rsplit("-", 1)[0]
        yield dict(group=day+"_"+view, view=view, site=site.removeprefix("pyronear_"), day=day,
                   first=first.isoformat(), missing=absent, files=files)


def freeze(base, z, fetch=False):
    root = base/FOLDER
    dates = exclusions(base)
    groups = list(select(z, dates))
    plan = dict(source=source.URL, central=source.CENTRAL_SHA, license="Apache-2.0",
                credit="Pyronear, Wildfires 2025 (France)", excluded=dates, groups=groups)
    entries = [z.getinfo(f[k]) for g in groups for f in g["files"] for k in ("image", "label")]
    if (len(entries) != 242 or sum(i.file_size for i in entries) > 16_000_000 or
            any(i.file_size > 2_000_000 or i.compress_size > 2_000_000 or
                i.compress_type not in (0, 8) or i.flag_bits & 1 for i in entries)):
        raise ValueError("初筛结果或卷成员异常")
    root.mkdir(exist_ok=True)
    plan_sha = seal(root/"plan.json", plan)
    if plan_sha != PLAN:
        raise ValueError("封存初筛名单有变")
    if fetch:
        download(root, z, entries)
    checks = {i.filename: check_member(root/local_name(i.filename), i) for i in entries}
    return plan_sha, seal(root/"files.json", dict(plan=plan_sha, checks=checks))

PLAN = "f65ef69674e03ca7be1c1ba858d11e0e53c0ca57deb41df6d8a5a4f1f63d80f4"
FILES = "7f21d99b90cdee64709a8388dbc0fbdd447ac01ad0317488e68fe8820e7ef819"
PRIOR = "de1c2d08f8cc5a4d06c0ecfd4c8df7b523cf9102eb581109a393e1333362eff6"


def boxes(raw, expected):
    from scripts.fire_external import annotation

    lines = raw.decode("ascii").splitlines()
    if any(not s.split() or s.split()[0] != str(expected) for s in lines):
        raise ValueError("标注类别与原来源不一致")
    # Reuse strict geometry validation, retaining the actual source class separately.
    return annotation("\n".join("1 "+" ".join(s.split()[1:]) for s in lines))


def unpack(root, prior):
    from generic_agents.smoke_detector import _decode

    plan = json.loads((root/"plan.json").read_bytes())
    seen, pixels = set(prior["jpeg"]), set(prior["pixels"])
    inputs, labels = [], []
    for g in plan["groups"]:
        expected = 0 if g["view"].startswith("pyronear_") else 1
        for f in g["files"]:
            filename = local_name(f["image"])
            image = (root/filename).read_bytes()
            sha = digest(image)
            array = _decode(image)
            px = digest(array.tobytes())
            if array.shape != (720, 1280, 3) or sha in seen or px in pixels:
                raise ValueError("原片尺寸异常或与已有图像重复")
            seen.add(sha)
            pixels.add(px)
            raw = (root/local_name(f["label"])).read_bytes()
            rects = boxes(raw, expected)
            if (f["delta"] == 0 and not rects) or (f["delta"] < 0 and rects):
                raise ValueError("首框位置矛盾")
            # Camera civil time, deliberately independent of the host timezone.
            stamp = int((datetime.fromisoformat(f["time"])-datetime(1970, 1, 1)).total_seconds())
            key = dict(group=g["group"], stamp=stamp, digest=sha)
            inputs.append(dict(**key, file=filename, site=g["site"], size=[1280, 720]))
            labels.append(dict(**key, boxes=rects, split=Path(f["image"]).parts[2],
                               class_id=expected if rects else None, time=f["time"],
                               day=g["day"], delta=f["delta"]))
    order = [(r["group"], r["stamp"]) for r in inputs]
    if order != sorted(set(order)):
        raise ValueError("盲输入顺序异常")
    return inputs, labels


def prepare(base, fetch=False):
    from scripts.fire_season_external import checked, prior_snapshot

    root = base/FOLDER
    if not (base/"外部烟羽"/"archive-central.zip.tail").is_file():
        raise ValueError("需要本地视频卷目录")
    with source.archive(base/"外部烟羽") as z:
        if freeze(base, z, fetch) != (PLAN, FILES):
            raise ValueError("封存来源改变")
    if not (root/"prior.json").exists() and fetch:
        prior_snapshot(base, root)
    inventory = json.loads(checked(root/"prior.json", PRIOR))
    inputs, labels = unpack(root, inventory)
    return seal(root/"inputs.json", inputs), seal(root/"labels.json", labels)

INPUTS = "9dc9c78d806e9d0e961a74f321e27cfceeb75bc6923a4a8f1f6f60a110063426"
LABELS = "574b17c30def3260938957af54b8878b8d19413078961399184a51f72dd2b3bc"
BDIFF = "92d092674b6251e23db1a45d599a15a761fe2f98a896c5eda6becabdf87faeb9"
SDIS = "89301122a49ff13e784c40d8291a29602ed58612f9a2acfca7f983cd8eb806af"
WILDFIRES = "744278c2307f57aae4b727876d8a72a538d3ff448a3ceffef7331aab049babf2"


def registry(root):
    """French government export. Only counts by day and department, never a forced ID."""
    import csv
    import zipfile

    with zipfile.ZipFile(root/"BDIFF-2023-2024.zip") as z:
        if z.getinfo("Incendies.csv").file_size != 500378:
            raise ValueError("法国登记表版本有变")
        raw = z.read("Incendies.csv")
    if digest(raw) != BDIFF:
        raise ValueError("法国登记表校验失败")
    rows = csv.reader(raw.decode("utf-8").splitlines()[3:], delimiter=";")
    return Counter((r[2], r[5][:10]) for r in rows)


def token(filename):
    return re.sub("[^a-z0-9]", "", Path(filename).stem.lower().removeprefix("pyronear_"))


def provenance(base):
    from scripts.fire_season_external import checked

    root = base/FOLDER
    records = registry(root)
    sdis = json.loads(checked(base/"外部干扰"/"metadata.json", SDIS))
    names = {r["image_name"]: r["shard"].split("-")[0] for r in sdis}
    wild = json.loads(checked(base/"外部烟羽"/"wildfires2025.meta.json", WILDFIRES))
    images = defaultdict(list)
    for row in wild["siblings"]:
        p = Path(row["rfilename"])
        if p.suffix.lower() == ".jpg" and p.parts[0] in ("Pyro25", "samples-francia"):
            images[token(p)].append(str(p))
    groups = json.loads(checked(root/"plan.json", PLAN))["groups"]
    frames = json.loads(checked(root/"inputs.json", INPUTS))
    rows = []
    for g in groups:
        dept = "06" if g["view"].startswith("force-06_") else "07"
        for f in g["files"]:
            member = f["image"]
            frame = frames[len(rows)]
            if frame["file"] != local_name(member) or frame["group"] != g["group"]:
                raise ValueError("盲输入与来源顺序不一致")
            rows.append(dict(digest=frame["digest"], group=frame["group"], stamp=frame["stamp"],
                             pyro_sdis_split=names.get(Path(member).name),
                             other_image_paths=sorted(images[token(member)]),
                             department_hint=dept, same_day_registry_count=records[dept, g["day"]],
                             incident_id=None))
    return seal(root/"provenance.json", rows)

PROVENANCE = "e67c1f70357df972c8d941c89ae92a309f9b3de88e8e44d6ad1c33b4f091b80a"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("base", type=Path)
    parser.add_argument("--fetch", action="store_true", help="仅恢复计划内缺失的归档文件")
    args = parser.parse_args()
    if prepare(args.base, args.fetch) != (INPUTS, LABELS) or provenance(args.base) != PROVENANCE:
        raise ValueError("盲清单、原始标注或来源交叉核对摘要不一致")
    print(json.dumps(dict(inputs=INPUTS, labels=LABELS, provenance=PROVENANCE)))


if __name__ == "__main__":
    main()
