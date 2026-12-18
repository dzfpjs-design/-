"""Frozen, strictly offline-use background sequences. Never declare empty labels fire-free."""
import argparse
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
import json
from pathlib import Path
import re
import threading
import zipfile

from scripts import fire_external_fetch as source
from scripts.fire_fesb import digest, seal
from scripts.fire_sequence_source import BANDS, DATASET, LFS_SHA

CAP = 300_000_000
# Selection frozen before downloading pixels. View or parent/clip/angle, start, end, count.
PICKS = """gupo-0128/2025-02-03T13-31-32_camera:_gupo-0128_detection:_119_fp 2025-02-03T13:31:32 13:45:49 30
gupo-0249/2025-01-23T16-23-11_camera:_gupo-0249_detection:_249_fp 2025-01-23T16:23:11 16:36:04 23
gupo-0270/2025-01-22T22-03-09_camera:_gupo-0270_detection:_274_fp 2025-01-22T22:03:09 22:12:52 23
gupo-0270/2025-01-31T22-04-14_camera:_gupo-0270_detection:_275_fp 2025-01-31T22:04:14 22:17:33 30
gupo-0347/2025-01-23T13-56-22_camera:_gupo-0347_detection:_325_fp 2025-01-23T13:56:22 14:09:49 30
gupo-0347/2025-01-27T14-24-56_camera:_gupo-0347_detection:_326_fp 2025-01-27T14:24:56 14:38:13 30
gupo-090/2025-01-18T21-58-27_camera:_gupo-090_detection:_93_fp 2025-01-18T21:58:27 22:11:44 30
ptz_mostazal-02/12_fp/270 2025-03-21T20:43:45 20:48:36 10
ptz_mostazal-02/13_fp/270 2025-03-21T22:03:01 22:07:34 10
ptz_mostazal-02/190_fp/270 2025-04-05T13:30:01 13:34:32 10
ptz_mostazal-02/221_fp/1 2025-04-07T17:37:52 17:42:23 10
ptz_mostazal-02/296_fp/270 2025-04-12T12:02:32 12:07:02 10
ptz_mostazal-02/42_fp/270 2025-03-25T21:14:09 21:18:40 10
ptz_mostazal-02/7_fp/180 2025-03-21T13:00:47 13:05:19 10
ptz_peumo18-01/289_fp/180 2025-04-12T11:23:51 11:28:20 10
ptz_peumo18-01/323_fp/270 2025-04-13T12:29:52 12:34:23 9
ptz_peumo18-01/378_fp/270 2025-04-16T12:32:37 12:37:07 10
ptz_peumo18-02/290_fp/0 2025-04-12T11:20:52 11:25:20 10
ptz_peumo18-02/319_fp/0 2025-04-13T10:58:16 11:02:46 10
ptz_peumo18-02/341_fp/0 2025-04-14T11:28:35 11:33:05 10
ptz_peumo18-02/345_fp/90 2025-04-14T12:32:09 12:36:41 10
ptz_peumo5-01/233_fp/90 2025-04-08T13:14:37 13:19:07 9
ptz_peumo5-01/279_fp/180 2025-04-11T17:55:47 18:00:17 10
ptz_peumo5-01/287_fp/270 2025-04-11T21:19:22 21:23:52 10
ptz_peumo5-01/304_fp/90 2025-04-12T14:21:11 14:25:41 10
ptz_peumo5-01/330_fp/0 2025-04-13T18:02:46 18:07:16 10
ptz_peumo5-01/337_fp/270 2025-04-13T21:20:21 21:24:51 10
ptz_peumo5-01/365_fp/270 2025-04-15T15:13:04 15:17:34 10
ptz_peumo5-02/186_fp/0 2025-04-05T12:57:02 13:01:32 10
ptz_tetasur-01/162_fp/90 2025-04-03T12:00:50 12:05:21 10
ptz_tetasur-01/176_fp/90 2025-04-04T11:55:42 12:00:11 10
sdis-07_brison-110 2024-02-23T09:18:46 09:28:16 23
sdis-07_brison-110 2024-03-06T09:30:59 09:42:29 27
sdis-07_brison-20 2024-01-12T10:47:47 10:56:00 18
sdis-07_marguerite-282 2024-01-27T17:01:13 17:14:14 30
sdis-77_croix-augas-110 2024-07-14T19:55:43 20:04:27 18
sdis-77_croix-augas-8 2024-07-09T18:55:14 19:44:45 70""".splitlines()


def key_and_time(name):
    path = Path(name)
    parts = path.parts
    if parts[:2] != ("pyronear2025", "data") or path.suffix != ".jpg":
        return None
    if len(parts) == 5 and source.FRENCH.fullmatch(path.stem):
        key, stamp = path.stem.rsplit("_", 1)
        return key, datetime.strptime(stamp, "%Y-%m-%dT%H-%M-%S").isoformat()
    if len(parts) != 6 or not parts[4].endswith("_fp"):
        return None
    if parts[3].startswith("gupo-"):
        return "/".join(parts[3:5]), datetime.fromisoformat(path.stem).isoformat()
    if parts[3].startswith("ptz_") and re.fullmatch(r"\d+_\d{4}-\d\d-\d\dT\d\d_\d\d_\d\d", path.stem):
        angle, stamp = path.stem.split("_", 1)
        return "/".join((*parts[3:5], angle)), datetime.fromisoformat(stamp.replace("_", ":")).isoformat()
    return None


def seconds(t, start):
    return int((datetime.fromisoformat(t) - datetime.fromisoformat(start)).total_seconds())


def select(z):
    catalogue = defaultdict(list)
    counts = Counter()
    for obj in z.infolist():
        if obj.filename.endswith(".jpg"):
            counts[obj.CRC, obj.file_size] += 1
        if pair := key_and_time(obj.filename):
            key, clock = pair
            catalogue[key].append((clock, obj.filename))
    for pick in PICKS:
        key, first, end, count = pick.split()
        last = first[:11]+end
        members = sorted((t, f) for t, f in catalogue[key] if first <= t <= last)
        rows = []
        for t, name in members:
            item = z.getinfo(name)
            label = str(Path(name).parent/"labels"/(Path(name).stem+".txt"))
            if (z.getinfo(label).file_size != 0 or counts[item.CRC, item.file_size] != 1
                    or not 0 < item.file_size <= 2_000_000):
                raise ValueError("非空标注、重复或异常图像")
            if rows and not 0 < seconds(t, rows[-1]["clock"]) <= 122:
                raise ValueError("时钟重复或间隔过长")
            rows.append(dict(clock=t, member=name, label=label, size=item.file_size))
        if (len(rows) != int(count) or rows[0]["clock"] != first or rows[-1]["clock"] != last
                or len({r["member"].split("/")[2] for r in rows}) != 1):
            raise ValueError("候选档案不符")
        external = key.startswith("ptz_")
        view = key.split("/")[0]
        # Both Peumo towers stay on the same side of the split.
        site = "peumo" if view.startswith("ptz_peumo") else view.rsplit("-", 1)[0]
        yield dict(site=site, view=view, key=key, date=first[:10], start=first, end=last,
                   split="external" if external else "development", span=seconds(last, first),
                   upstream=members[0][1].split("/")[2], rows=rows)


def local_name(member):
    return digest(member.encode()) + Path(member).suffix


def download(root, z, entries):
    segments = []
    for obj in sorted(entries, key=lambda i: i.header_offset):
        path = root/local_name(obj.filename)
        if path.exists():
            check_member(path, obj)
            continue
        left = obj.header_offset
        right = left + obj.compress_size + 384
        if segments and left <= segments[-1][1]+512 and right-segments[-1][0] < 3_000_000:
            segments[-1][1] = max(segments[-1][1], right)
            segments[-1][2].append(obj)
        else:
            segments.append([left, right, [obj]])
    # source.request charges each retry to the shared counter before sending.
    budget = root/"budget.json"
    spent = json.loads(budget.read_bytes()) if budget.exists() else 0
    if spent + 3*sum(b-a for a, b, _ in segments) > CAP:
        raise ValueError("超出下载限额")
    guard = threading.Lock()

    def fetch(segment):
        a, b, batch = segment
        data = source.request(root, a, b)
        with guard:
            z.fp = source.Segment(a, data)
            for obj in batch:
                source.save(root/local_name(obj.filename), z.read(obj))

    with ThreadPoolExecutor(3) as pool:
        for i in range(0, len(segments), 9):
            list(pool.map(fetch, segments[i:i+9]))
            source.save(root/"progress.json", dict(batches=len(segments), done=min(i+9, len(segments))))


def check_member(path, obj):
    raw = path.read_bytes()
    if len(raw) != obj.file_size or zipfile.crc32(raw) != obj.CRC:
        raise ValueError("源文件摘要不符")
    return digest(raw)


def acquire(external, root):
    if not (external/"archive-central.zip.tail").is_file():
        raise ValueError("需要已固定的视频卷中央目录")
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    with source.archive(external) as z:
        groups = list(select(z))
        entries = [z.getinfo(r[k]) for g in groups for r in g["rows"] for k in ("member", "label")]
        size = sum(i.file_size for i in entries)
        if size > CAP or len(set(i.filename for i in entries)) != len(entries):
            raise ValueError("样本重复或超限")
        plan = dict(source=DATASET+"/videos/README.md", credit="PyroNear Wildfires2025",
                    license="Apache-2.0", source_archive=source.URL, index=source.CENTRAL_SHA,
                    published_lfs_sha256=LFS_SHA, groups=groups, size=size,
                    ground_truth=None, field_evidence=False, alerts=False, history_bands=BANDS,
                    max_gap_seconds=122, models_run=False, development_min_seconds=480,
                    external_min_seconds=241, require_all_same_background=True)
        pin = seal(root/"plan.json", plan)
        print("plan", pin, len(groups), len(entries)//2, size, flush=True)
        download(root, z, entries)
        for group in groups:
            for row in group["rows"]:
                for key in ("member", "label"):
                    name = local_name(row[key])
                    row[key+"_file"] = name
                    row[key+"_sha256"] = check_member(root/name, z.getinfo(row[key]))
        return seal(root/"files.json", dict(plan=pin, groups=groups))


def prior_snapshot(parent, root):
    """Capture candidate-independent, offline SHA inventory. No private paths in the result."""
    from PIL import Image
    from generic_agents.smoke_detector import _decode

    paths = sorted(f for f in parent.rglob("*") if root not in f.parents and f.is_file()
                   and not f.is_symlink() and f.suffix.lower() in (".jpeg", ".jpg"))
    sha, pixels = set(), set()
    for path in paths:
        with Image.open(path) as image:
            if image.size != (1280, 720):
                continue
        raw = path.read_bytes()
        sha.add(digest(raw))
        pixels.add(digest(_decode(raw).tobytes()))
    return seal(root/"prior.json", dict(total_jpeg=len(paths), jpeg=sorted(sha), pixels=sorted(pixels)))

FILES = "4d357d64805609e7e6cb33816f0a4034fc2c71d25f34f9ab6ed0bcfce36946ef"
PRIOR = "a74e4678e54a3db65f87aa09cde21cd936129077c624b3df9c1e5c6cf2bce491"
PLAN = "e68c5809709d374da32ad3fadf762eaed11c3dcc8a18175a60048dbb0a602d8f"


def checked(path, pin):
    raw = path.read_bytes()
    if digest(raw) != pin:
        raise ValueError(f"封存数据异常 {path.name}")
    return raw


def histories(times, match):
    """Choose the closest verified prior to 60/180/300s in each disjoint band."""
    if not times or times[0] != 0 or any(not 0 < b-a <= 122 for a, b in zip(times, times[1:])):
        raise ValueError("时间次序或采样间隔不符")
    result = {}
    for index, now in enumerate(times):
        selected = []
        for (lo, hi), ideal in zip(BANDS, (60, 180, 300), strict=True):
            options = sorted((abs(now-past-ideal), i) for i, past in enumerate(times[:index])
                             if lo <= now-past <= hi)
            best = next((i for _, i in options if match(index, i)), None)
            if best is None:
                break
            selected.append(best)
        if len(selected) == 3:
            result[index] = selected
    return result


def audit(group, root, previous, duplicate):
    from generic_agents.smoke_detector import _decode
    from generic_agents.smoke_fixed_view import camera_view, same_background

    entries, views, issues = [], [], set()
    for row in group["rows"]:
        if checked(root/row["label_file"], row["label_sha256"]) != b"":
            raise ValueError("非空标注")
        raw = checked(root/row["member_file"], row["member_sha256"])
        image = _decode(raw)
        if image.shape[:2] != (720, 1280):
            raise ValueError("原始分辨率不符")
        key = digest(image.tobytes())
        if key in previous["pixels"] or row["member_sha256"] in previous["jpeg"]:
            issues.add("prior_match")
        if duplicate[key] != 1:
            issues.add("repeated_frame")
        views.append(camera_view(None, image))
        entries.append(dict(file=row["member_file"], sha256=row["member_sha256"],
                            label=row["label_file"], pixels_sha256=key, clock=row["clock"],
                            elapsed=seconds(row["clock"], group["start"]), truth=None))
    times = [e["elapsed"] for e in entries]

    def match(i, j):
        return same_background(views[i], views[j])

    if not all(match(index, 0) for index in range(1, len(views))):
        issues.add("background_changed_or_unverified")
    targets = histories(times, match)
    if len(times)-1 not in targets:
        issues.add("missing_verified_history")
    minimum = 241 if group["split"] == "external" else 480
    if group["span"] < minimum or group["span"] != times[-1]:
        issues.add("short_span")
    for n, ids in targets.items():
        entries[n]["history_indices"] = ids
    metadata = {k: v for k, v in group.items() if k != "rows"}
    return dict(**metadata, rows=entries, target_indices=list(targets), excluded=sorted(issues),
                max_gap=max(b-a for a, b in zip(times, times[1:])))


def evaluate(root):
    import cv2
    from generic_agents.smoke_detector import _decode

    cv2.setNumThreads(1)
    prior = json.loads(checked(root/"prior.json", PRIOR))
    files = json.loads(checked(root/"files.json", FILES))
    checked(root/"plan.json", PLAN)
    if files["plan"] != PLAN:
        raise ValueError("封存方案不一致")
    duplicate = Counter()
    for group in files["groups"]:
        for row in group["rows"]:
            pixels = _decode(checked(root/row["member_file"], row["member_sha256"]))
            duplicate[digest(pixels.tobytes())] += 1
    groups = [audit(g, root, prior, duplicate) for g in files["groups"]]
    accepted = [g for g in groups if not g["excluded"]]
    rejected = [g for g in groups if g["excluded"]]
    for field in ("date", "site"):
        a = {g[field] for g in accepted if g["split"] == "development"}
        b = {g[field] for g in accepted if g["split"] == "external"}
        if not a or not b or a & b:
            raise ValueError("分组为空或存在交叉")
    return dict(groups=accepted, excluded=rejected, verified_negative=False, field_evidence=False,
                models_run=False, source_files=FILES, collection_plan=PLAN, prior=PRIOR)



# Human-readable sorting hints only, indexed by the pinned archive order. No smoke truth.
INSPECTION = {
    "逆光或镜头反光": (3, 4, 7, 12, 14, 17, 21, 24, 27, 30, 31, 33, 35),
    "低云雾或低能见度": (1, 10, 16, 17, 21, 29, 34),
    "明显云层": (1, 23, 26, 27, 31, 32, 34),
    "林缘或树影": (5, 6, 8, 9, 12, 13, 15, 18, 19, 20, 35, 36, 37),
    "道路或建筑背景": (8, 9, 10, 14, 22, 23, 24, 25, 26, 27, 28, 29),
    "烟羽状区域待辨": (6, 11, 22, 25, 34),
}


def visual_notes(root):
    files = json.loads(checked(root/"files.json", FILES))
    entries = []
    for index, group in enumerate(files["groups"], start=1):
        rows = group["rows"]
        entries.append(dict(key=group["key"], start=group["start"], truth=None,
                            sampled_indices=[0, len(rows)//2, len(rows)-1],
                            tags=[k for k, indices in INSPECTION.items() if index in indices]))
    return dict(source=FILES, groups=entries, use="review_only", alters_split=False)


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("directory", type=Path)
    cli.add_argument("--archive-root", type=Path, help="仅在恢复采集时指定原视频卷目录")
    args = cli.parse_args()
    if args.archive_root:
        acquire(args.archive_root, args.directory)
    seal(args.directory/"visual_notes.json", visual_notes(args.directory))
    print("核对清单 SHA-256", seal(args.directory/"manifest.json", evaluate(args.directory)))
