"""Acquire only the nine catalog-selected clips. No annotations, frames or inference."""
import argparse
from hashlib import sha256
import json
from pathlib import Path
from zipfile import ZipFile
from zlib import crc32

from scripts.fire_blind_infer import check, digest, freeze
from scripts.fire_blind_server import private_folder, publish
from scripts import fire_projectx_source as source


PLAN = "37e8a594cd88dad30424ee49dc027d74cc199650650af36d57838faeb22eb86e"
SEAL = "e95e5a15af7d260582d115facdc8bda85d7dbd662f5722bea7c3d326f6fef020"
LIMIT = 64 * 1024 * 1024


def selection(plan):
    check(plan.is_file() and not plan.is_symlink())
    data = plan.read_bytes()
    check(sha256(data).hexdigest() == PLAN, "Changed identity holdout")
    index = json.loads(data)
    check(index["split"] == "hold" and not index["training"] and not index["acceptance"])
    selected = {}
    for group in index["groups"]:
        if group["perimeter"] and group["review_first"]:
            check(not group["quarantine"] and len(group["possible"]) == 1)
            key, = group["review_first"]
            check(key in group["clips"] and key not in selected)
            selected[key] = group["group"]
    check(len(selected) == len(set(selected.values())) == 9)
    return selected


def members(catalog, selected, *, limit=LIMIT):
    check(0 < limit <= 192 * 1024 * 1024)
    start, stop, pin = source.RANGES["catalog"]
    check(catalog.is_file() and not catalog.is_symlink())
    check(catalog.stat().st_size == stop - start and sha256(catalog.read_bytes()).hexdigest() == pin)
    catalog_part = (start, stop, catalog, pin)
    with ZipFile(source.Window([catalog_part])) as archive:
        items = sorted(archive.infolist(), key=lambda info: info.header_offset)
        check(len(items) == len({info.filename for info in items}) == 1365)
        ends = [info.header_offset for info in items[1:]] + [archive.start_dir]
        wanted = {}
        for info, end in zip(items, ends, strict=True):
            path = Path(info.filename)
            if path.suffix != ".mp4" or digest(path.name) not in selected:
                continue
            key = digest(path.name)
            check(key not in wanted and info.filename == "smokenet-projectx/raw_data/" + path.name)
            check(0 < info.compress_size <= limit and 0 < info.file_size <= limit)
            check(source.STOP <= info.header_offset < end <= start)
            check(30 <= end - info.header_offset - info.compress_size <= 1024)
            wanted[key] = (info, end)
    check(wanted.keys() == selected.keys())
    return catalog_part, wanted


def read_one(folder, catalog_part, item, download, *, allow_matroska=False):
    info, end = item
    parts = []
    for offset in range(info.header_offset, end, source.CHUNK):
        name = str(offset) + ".bin"
        check(download or (folder / name).is_file(), "Missing offline range")
        parts.append(source.chunk(folder, offset, min(offset + source.CHUNK, end), name))
    with ZipFile(source.Window(parts + [catalog_part])) as archive:
        raw = archive.read(info.filename)  # Includes ZIP CRC verification.
    check(len(raw) == info.file_size and (
        raw[4:8] == b"ftyp" or (allow_matroska and is_matroska(raw))))
    return raw


def is_matroska(raw):
    # The source has several .mp4 names with an EBML Matroska header.
    return raw.startswith(b"\x1a\x45\xdf\xa3") and b"\x42\x82\x88matroska" in raw[:40]


def acquire(plan, catalog, folder, download=False):
    private_folder(folder)
    chosen = selection(plan)
    part, table = members(catalog, chosen)
    freeze(folder / "selection.json", dict(plan=PLAN, groups=chosen, catalog=part[3]))
    result = {}
    for key, group in sorted(chosen.items()):
        path = folder / (key + ".mp4")
        stamp = folder / (key + ".json")
        check(not path.is_symlink() and not stamp.is_symlink())
        if stamp.exists():
            check(path.is_file() and path.stat().st_size == table[key][0].file_size)
            raw = path.read_bytes()
        else:
            raw = read_one(folder, part, table[key], download)
            if path.exists():
                check(path.is_file() and path.read_bytes() == raw)
            else:
                publish(path, raw)
        info, end = table[key]
        check(crc32(raw) == info.CRC, "Archive checksums differ")
        record = dict(group=group, sha256=sha256(raw).hexdigest(), size=len(raw),
                      start=info.header_offset, stop=end, crc=info.CRC)
        freeze(stamp, record)
        result[key] = record
        print(len(result), len(raw), flush=True)
    manifest = dict(clips=result, plan=PLAN, field_evidence=False, blind_score=False, training=False)
    check(digest(manifest) == SEAL, "The selected archive bytes do not match the frozen inputs")
    freeze(folder / "sealed.json", manifest)
    return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for arg in ("plan", "catalog", "folder"):
        parser.add_argument(arg, type=Path)
    parser.add_argument("--download", action="store_true")
    args = parser.parse_args()
    acquire(args.plan, args.catalog, args.folder, args.download)
