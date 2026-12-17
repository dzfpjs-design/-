"""Obtain the public FIRESENSE smoke clips locally. No inference or dispatch."""
import argparse
from concurrent.futures import ThreadPoolExecutor
from fractions import Fraction
from hashlib import md5, sha256
import json
import os
from pathlib import Path
import subprocess
import time
import zipfile

API = "https://zenodo.org/api/records/836749"
NAME = "smoke_videos.1407.zip"
URL = API + "/files/" + NAME + "/content"
SIZE = 197589846
MD5 = "5ee6bc867c4a9332b4e75f308c26fc23"
SHA = "876035a132f81119504e9fa53634d56215dd84b29c986d373bff4ee638b37eea"
CHUNK = 4 * 1024 * 1024
SEED = "f6d26e5c3a9552819590ece4e9acd1c7d160e6ab66ec3985d8999390b7d41c4f"


def check(ok, message):
    if not ok:
        raise ValueError(message)


def save(path, body):
    if not isinstance(body, bytes):
        body = json.dumps(body, sort_keys=True, allow_nan=False, ensure_ascii=False, indent=2).encode()
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.exists():
        check(path.read_bytes() == body, "Existing file changed: " + path.name)
        return
    partial = path.with_suffix(path.suffix + ".tmp")
    partial.write_bytes(body)
    partial.replace(path)


def download(url, interval=None):
    import requests
    from urllib3.exceptions import HTTPError
    headers = {"Accept-Encoding": "identity"}
    if interval:
        start, end = interval
        check(0 <= start < end <= SIZE and end-start <= CHUNK, "Invalid interval")
        headers["Range"] = f"bytes={start}-{end-1}"
    for attempt in range(5):
        try:
            with requests.get(url, headers=headers, stream=True, timeout=(7, 45),
                              allow_redirects=False) as response:
                if interval:
                    check(response.status_code == 206 and response.headers.get("Content-Range")
                          == f"bytes {start}-{end-1}/{SIZE}", "Wrong archive byte range")
                    content = response.raw.read(end-start)
                    check(len(content) == end-start, "Truncated archive")
                else:
                    check(response.status_code == 200, "Metadata unavailable")
                    content = response.raw.read(1_000_000)
                    check(0 < len(content) < 1_000_000, "Invalid metadata length")
                return content
        except (ValueError, requests.RequestException, HTTPError, OSError) as exc:
            if attempt == 4:
                raise RuntimeError("Public record unavailable, resume later") from exc
            time.sleep(2**attempt)


def metadata(folder):
    dest = folder / "record.json"
    body = dest.read_bytes() if dest.exists() else download(API)
    info = json.loads(body)
    spec = next(item for item in info["files"] if item["key"] == NAME)
    check(info["metadata"]["license"]["id"] == "cc-by-4.0"
          and spec["size"] == SIZE and spec["checksum"] == "md5:" + MD5
          and spec["links"]["self"] == URL, "Catalog mismatch")
    save(dest, body)
    return info["metadata"]


def archive(folder):
    destination = folder / NAME
    offsets = list(range(0, SIZE, CHUNK))

    def verified(raw):
        return (len(raw) == SIZE and sha256(raw).hexdigest() == SHA
                and md5(raw, usedforsecurity=False).hexdigest() == MD5)

    def obtain(start):
        end = min(start + CHUNK, SIZE)
        dest = folder / "parts" / f"{start:09d}.bin"
        if not dest.is_file():
            save(dest, download(URL, (start, end)))
        check(dest.stat().st_size == end-start, "Incomplete part")
        return dest

    if not destination.exists():
        with ThreadPoolExecutor(max_workers=3) as pool:
            files = list(pool.map(obtain, offsets))
        raw = b"".join(f.read_bytes() for f in files)
        check(verified(raw), "Archive checksum mismatch")
        save(destination, raw)
        for f in files:
            f.unlink()
    else:
        check(verified(destination.read_bytes()), "Changed archive")
    return destination


LICENSE = "https://creativecommons.org/licenses/by/4.0/legalcode.txt"
LICENSE_SHA = "9ba9550ad48438d0836ddab3da480b3b69ffa0aac7b7878b5a0039e7ab429411"
ATTRIBUTION = ("Nikos Grammalidis, Kosmas Dimitropoulos, Enis Cetin (2017). "
               "FIRESENSE database of videos for flame and smoke detection. "
               "Zenodo. https://doi.org/10.5281/zenodo.836749 · CC BY 4.0 · "
               "https://creativecommons.org/licenses/by/4.0/")
MEMBERS = {f"{group}/test{group}{n:02d}.{offset+n}.avi"
           for group, count, offset in (("neg", 9, 806), ("pos", 13, 816))
           for n in range(1, count+1)}


def license_copy(folder):
    path = folder / "CC-BY-4.0.txt"
    txt = path.read_bytes() if path.exists() else download(LICENSE)
    check(sha256(txt).hexdigest() == LICENSE_SHA, "License version changed")
    save(path, txt)
    save(folder / "SOURCE.txt", (
        ATTRIBUTION + "\n" + API + "\n" + URL + "\n"
        "Smoke clips and ZIP retained unmodified. Technical timing index added.\n"
        "pos and neg are clip-level source categories only. No frame labels, "
        "confirmed ignition IDs, exposure timestamps or fire verification are implied.\n"
    ).encode())


def extract(folder, source):
    with zipfile.ZipFile(source) as stream:
        items = stream.infolist()
        check(len(items) == len(MEMBERS)+2 and
              {r.filename for r in items} == MEMBERS | {"pos/", "neg/"}, "Unexpected member list")
        result = []
        for entry in sorted(items, key=lambda r: r.filename):
            if entry.is_dir():
                continue
            check(0 < entry.file_size <= 100_000_000 and entry.compress_type in (0, 8)
                  and not entry.flag_bits & 1, "Invalid clip member")
            raw = stream.read(entry)
            check(len(raw) == entry.file_size and raw[:4] == b"RIFF" and raw[8:12] == b"AVI "
                  and zipfile.crc32(raw) == entry.CRC, "Invalid AVI or CRC")
            digest = sha256(raw).hexdigest()
            if entry.filename == "pos/testpos07.823.avi":
                check(digest == SEED, "Seed does not match independent range read")
            save(folder / entry.filename, raw)
            result.append(dict(file=entry.filename, category=entry.filename.split("/")[0],
                               size_bytes=len(raw), sha256=digest, crc32=f"{entry.CRC:08x}"))
    return result


def clocks(info):
    streams = info["streams"]
    check(len(streams) == 1 and info.get("frames"), "No video frames")
    stream, frames = streams[0], info["frames"]
    base = Fraction(stream["time_base"])
    rate = Fraction(stream["avg_frame_rate"])
    check(base > 0 and rate > 0, "Invalid time base")
    ticks = [int(frame.get("pts", frame.get("best_effort_timestamp"))) for frame in frames]
    fallback = sum("pts" not in frame for frame in frames)
    steps = [b-a for a, b in zip(ticks, ticks[1:])]
    check(ticks[0] >= 0 and all(t > 0 for t in steps), "Non-monotonic video timestamps")
    declared = int(stream["nb_frames"])
    total = int(stream["duration_ts"])
    check(total > 0 and stream["width"] > 0 and stream["height"] > 0,
          "Invalid media duration or dimensions")
    summary = dict(width=stream["width"], height=stream["height"], codec=stream["codec_name"],
                   fps=stream["avg_frame_rate"], time_base=stream["time_base"],
                   declared_frames=declared, decoded_frames=len(ticks),
                   duration_ticks=total, duration_seconds=float(total * base),
                   first_pts=ticks[0], last_pts=ticks[-1], last_seconds=float(ticks[-1] * base),
                   off_cadence_steps=sum(dt * base * rate != 1 for dt in steps),
                   estimated_pts=fallback, frame_count_match=declared == len(ticks))
    return summary, ticks


def inspect(folder, clip):
    path = folder / clip["file"]
    check(sha256(path.read_bytes()).hexdigest() == clip["sha256"], "Video changed")
    cmd = ["ffprobe", "-v", "error", "-protocol_whitelist", "file", "-threads", "1",
           "-f", "avi", "-select_streams", "v:0", "-show_frames",
           "-show_entries", "frame=pts,best_effort_timestamp:stream=codec_name,width,height,"
           "avg_frame_rate,time_base,start_pts,duration_ts,nb_frames", "-of", "json", str(path)]
    run = subprocess.run(cmd, capture_output=True, timeout=120, check=True)
    info, ticks = clocks(json.loads(run.stdout))
    rel = "pts/" + path.stem + ".json"
    save(folder / rel, ticks)
    return dict(clip, **info, pts_file=rel, pts_sha256=sha256((folder / rel).read_bytes()).hexdigest(),
                decoder_reported_error=bool(run.stderr.strip()))


def build(folder):
    folder = Path(folder)
    folder.mkdir(parents=True, exist_ok=True)
    metadata(folder)
    license_copy(folder)
    source = archive(folder)
    clips = extract(folder, source)
    with ThreadPoolExecutor(max_workers=2) as pool:
        rows = list(pool.map(lambda c: inspect(folder, c), clips))
    save(folder / "manifest.json", rows)
    files = ("manifest.json", NAME, "record.json", "CC-BY-4.0.txt", "SOURCE.txt")
    save(folder / "lock.json", dict(credit=ATTRIBUTION, source=URL, md5=MD5,
         files={p: sha256((folder / p).read_bytes()).hexdigest() for p in files},
         clips=len(rows), decoded_frames=sum(r["decoded_frames"] for r in rows),
         verified_wildfire_ids=0, onset_annotations=0))
    return rows


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("folder", type=Path)
    os.umask(0o077)
    result = build(parser.parse_args().folder)
    print(len(result), "clips,", sum(row["decoded_frames"] for row in result), "frames")
