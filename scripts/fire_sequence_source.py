"""Freeze small, contiguous non-FP Gupo sequences for offline review only. No model calls."""
import argparse
from collections import Counter
from datetime import datetime
from io import BytesIO
import json
import math
from pathlib import Path
import re
import zipfile

from scripts import fire_external_fetch as source
from scripts.fire_fesb import digest, seal

CHOICES = (
    ("test", "gupo-0347", "2025-01-25T19-42-57", "0"),
    ("val", "gupo-0249", "2025-01-26T11-30-12", "258"),
    ("test", "gupo-0347", "2025-01-28T11-28-50", "322"),
    ("test", "gupo-0347", "2025-01-30T20-14-15", "333"),
    ("val", "gupo-0249", "2025-02-02T20-46-17", "228"),
    ("val", "gupo-0249", "2025-02-03T13-18-48", "226"),
)
LIMIT = 1_200_000
DATASET = "https://huggingface.co/datasets/pyronear/wildfires2025/blob/" + source.REVISION
LFS_SHA = "7991d471d359edae9834d3df6aa5c1c53bef81815815534bf30454a1d0999ba7"


def window(entries, start):
    """Keep every leading empty sidecar and all frames through the first marked minute."""
    times = [datetime.fromisoformat(name) for name, _ in entries]
    if (not times or times[0].strftime("%Y-%m-%dT%H-%M-%S") != start
            or any(t.date() != times[0].date() for t in times)
            or any(b <= a for a, b in zip(times, times[1:]))):
        raise ValueError("分组时钟不连续或不对应")
    zero = next((t for t, (_, n) in zip(times, entries) if n > 0), None)
    if zero is None or zero == times[0]:
        raise ValueError("缺少前置帧或首个标记")
    offsets = [int((t-zero).total_seconds()) for t in times if (t-zero).total_seconds() <= 60]
    if not 4 <= len(offsets) <= 10 or offsets[0] < -60 or offsets[-1] < 30:
        raise ValueError("档案跨度不符")
    return offsets


def selection(z):
    counts = Counter((i.CRC, i.file_size) for i in z.infolist() if i.filename.endswith(".jpg"))
    plan = []
    for split, view, start, number in CHOICES:
        folder = f"{start}_camera:_{view}_detection:_{number}"
        prefix = f"pyronear2025/data/{split}/{view}/{folder}/"
        files = {i.filename: i for i in z.infolist() if i.filename.startswith(prefix) and not i.is_dir()}
        names = sorted(Path(f).stem for f in files if f.endswith(".jpg"))
        expected = {prefix+stem+".jpg" for stem in names}
        expected.update(prefix+"labels/"+stem+".txt" for stem in names)
        if (not names or set(files) != expected or any(
                not re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d", name) for name in names)):
            raise ValueError("不完整的图像与标注配对")
        entries = [(s, files[prefix+"labels/"+s+".txt"].file_size) for s in names]
        rows = []
        for stem, offset in zip(names, window(entries, start)):
            pic, ann = files[prefix+stem+".jpg"], files[prefix+"labels/"+stem+".txt"]
            if counts[pic.CRC, pic.file_size] != 1:
                raise ValueError("归档内疑似重复画面")
            if not 0 < pic.file_size <= LIMIT or not 0 <= ann.file_size <= 2048:
                raise ValueError("异常文件大小")
            rows.append(dict(clock=stem, relative_seconds=offset, photo=pic.filename, label=ann.filename))
        plan.append(dict(split=split, view=view, archive_group=folder, source_count=len(names), rows=rows))
    return plan


def fetch_items(z, root, rows, field):
    infos = [z.getinfo(row[field]) for row in rows]
    suffix = ".jpg" if field == "photo" else ".txt"
    paths = [root/(digest(i.filename.encode())+suffix) for i in infos]
    if not all(p.is_file() for p in paths):
        low = min(i.header_offset for i in infos)
        high = max(i.header_offset+i.compress_size+384 for i in infos)
        if high-low > LIMIT:
            raise ValueError("请求超出本批原片范围")
        z.fp = source.Segment(low, source.request(root, low, high))
        for item, path in zip(infos, paths):
            if not path.exists():
                source.save(path, z.read(item))
    for row, path, item in zip(rows, paths, infos):
        raw = path.read_bytes()
        if len(raw) != item.file_size or zipfile.crc32(raw) != item.CRC:
            raise ValueError("原片或标签与归档不一致")
        row[field+"_file"] = path.name
        row[field+"_sha256"] = digest(raw)


def acquire(archive_root, root):
    if not (archive_root/"archive-central.zip.tail").is_file():
        raise ValueError("需要已固定的 Wildfires2025 视频卷目录")
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    with source.archive(archive_root) as z:
        groups = selection(z)
        plan = dict(groups=groups, source=DATASET+"/videos/README.md", license="Apache-2.0",
                    card=DATASET+"/README.md", publisher="PyroNear / Wildfires2025",
                    origin="Gupo (Chile), fAIrefighter", url=source.URL,
                    archive_digest_as_published=LFS_SHA, index_sha256=source.CENTRAL_SHA,
                    training=False, field_evidence=False, models_run=False,
                    time_zone=None, independently_verified_onset=False)
        pin = seal(root/"plan.json", plan)
        for group in groups:
            for field in ("photo", "label"):
                fetch_items(z, root, group["rows"], field)
    files = dict(plan=pin, groups=groups)
    return files, seal(root/"files.json", files)

FRENCH = (
    ("force-06_ferion-287", "2024-01-15T12:05:59"),
    ("sdis-07_brison-290", "2024-02-21T08:24:24"),
)
BANDS = ((20, 122), (123, 240), (241, 440))


def french_selection(z):
    groups = []
    for camera, clock in FRENCH:
        partner, view = camera.split("_")
        prefix = f"pyronear2025/data/train/{view}/"
        start = datetime.fromisoformat(clock)
        items = sorted(k for k in z.NameToInfo if k.startswith(prefix+camera+"_"+clock[:10])
                       and k.endswith(".jpg"))
        rows = []
        for key in items:
            stamp = datetime.strptime(Path(key).stem[len(camera)+1:], "%Y-%m-%dT%H-%M-%S")
            delta = int((stamp-start).total_seconds())
            if delta > 60:
                break
            label = prefix+"labels/"+Path(key).stem+".txt"
            marked = z.getinfo(label).file_size > 0
            if marked != (delta >= 0):
                raise ValueError("首框前已有框，或首分钟标注不连续")
            if delta >= -440:
                rows.append(dict(photo=key, label=label, clock=stamp.isoformat(), relative_seconds=delta))
        times = [row["relative_seconds"] for row in rows]
        if (0 not in times or not all(any(a <= -dt <= b for dt in times) for a, b in BANDS)
                or not 5 <= len(rows) <= 24 or times[-1] < 30):
            raise ValueError("历史分档或首分钟覆盖不符")
        groups.append(dict(split="train", partner=partner, view=view,
                           archive_group=camera+"_"+clock[:10], rows=rows))
    return groups


def acquire_france(archive_root, root):
    root = root/"france"
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    with source.archive(archive_root) as z:
        groups = french_selection(z)
        pin = seal(root/"plan.json", dict(groups=groups, source=DATASET+"/videos/README.md",
                   license="Apache-2.0", card=DATASET+"/README.md", publisher="PyroNear / Wildfires2025",
                   source_train_split=True, training=False, models_run=False, field_evidence=False,
                   archive_digest_as_published=LFS_SHA, index_sha256=source.CENTRAL_SHA,
                   offsets=BANDS, time_zone=None, independently_verified_onset=False))
        rows = [row for group in groups for row in group["rows"]]
        pics = {Path(r["photo"]).stem: z.getinfo(r["photo"]) for r in rows}
        if any(i.file_size > LIMIT or i.compress_size > LIMIT for i in pics.values()):
            raise ValueError("法国图像超限")
        source.fetch(root, z, pics, ".jpg")
        for row in rows:
            for key, folder in (("photo", "frames"), ("label", "labels")):
                info = z.getinfo(row[key])
                name = Path(info.filename).name
                path = root/folder/name
                if key == "label" and not path.exists():
                    path.parent.mkdir(exist_ok=True)
                    source.save(path, (archive_root/"labels"/name).read_bytes())
                raw = path.read_bytes()
                if len(raw) != info.file_size or zipfile.crc32(raw) != info.CRC:
                    raise ValueError("档案摘要不符")
                row[key+"_file"] = "france/"+folder+"/"+name
                row[key+"_sha256"] = digest(raw)
    files = dict(plan=pin, groups=groups)
    return files, seal(root/"files.json", files)

PINS = {
    "files.json": "40ebf44f77aac959abf6d9d4842efe12f280078a5dd3478ee8ca75dcbfd6f59c",
    "france/files.json": "6e597b70eb50e97b0b47be49d14f790a802e75700c536850fbeaddac4034f7c1",
}


def yolo(raw, category):
    """Preserve upstream classes. Empty means unmarked, never confirmed negative."""
    result = []
    if not raw:
        return result
    for line in raw.decode("ascii").splitlines():
        fields = line.split()
        if len(fields) != 5 or fields[0] != str(category):
            raise ValueError("标注类别或列数不符")
        x, y, w, h = map(float, fields[1:])
        box = [x-w/2, y-h/2, x+w/2, y+h/2]
        if not (w > 0 and h > 0 and all(math.isfinite(z) and 0 <= z <= 1 for z in box)):
            raise ValueError("标注坐标无效")
        result.append(box)
    return result


def checked(path, pin):
    data = path.read_bytes()
    if digest(data) != pin:
        raise ValueError(f"校验失败 {path.name}")
    return data


def verify(root):
    from PIL import Image
    from generic_agents.smoke_detector import _decode
    from generic_agents.smoke_fixed_view import camera_view, same_background

    seen = set()
    groups = []
    for path, pin in PINS.items():
        files = json.loads(checked(root/path, pin))
        checked((root/path).parent/"plan.json", files["plan"])
        category = int(path.startswith("france/"))
        for group in files["groups"]:
            def read_photo(row):
                raw = checked(root/row["photo_file"], row["photo_sha256"])
                with Image.open(BytesIO(raw), formats=("JPEG",)) as img:
                    if img.size != (1280, 720) or img.getexif().get(274, 1) != 1:
                        raise ValueError("分辨率或方向不符")
                return _decode(raw)

            origin = next(r for r in group["rows"] if r["relative_seconds"] == 0)
            ref = camera_view(None, read_photo(origin))
            records = []
            for row in group["rows"]:
                pixels = read_photo(row)
                key = digest(pixels.tobytes())
                if key in seen:
                    raise ValueError("重复画面")
                seen.add(key)
                annotation = checked(root/row["label_file"], row["label_sha256"])
                boxes = yolo(annotation, category)
                if bool(boxes) != (row["relative_seconds"] >= 0):
                    raise ValueError("标记时间不符")
                aligned = same_background(ref, camera_view(None, pixels))
                records.append(dict(**row, boxes_xyxy=boxes, source_class=category if boxes else None,
                                    marked=bool(boxes), smoke_truth=None, pixels_sha256=key,
                                    matched_background=aligned))
            history = [[row["relative_seconds"] for row in records if row["matched_background"]
                        and low <= -row["relative_seconds"] <= high] for low, high in BANDS]
            if category and not all(history):
                raise ValueError("法国样本历史画面不足")
            groups.append({**group, "history_offsets": history, "rows": records})
    return dict(source_files=PINS, history_bands=BANDS, groups=groups, training=False,
                acceptance_eligible=False, field_evidence=False, time_zone=None, incident_ids=None)


def run(root, archive_root=None):
    if archive_root is not None:
        if not (archive_root/"archive-central.zip.tail").is_file():
            raise ValueError("需要已固定的 Wildfires2025 视频卷目录")
        if not (root/"files.json").exists():
            acquire(archive_root, root)
        if not (root/"france/files.json").exists():
            acquire_france(archive_root, root)
    return seal(root/"manifest.json", verify(root))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    parser.add_argument("--archive-root", type=Path, help="仅复建缺少的分组，使用已核对的目录与法国标注")
    args = parser.parse_args()
    print("封存清单 SHA-256", run(args.directory, args.archive_root))
