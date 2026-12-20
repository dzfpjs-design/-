"""Read pinned byte ranges from the public Project X archive. Never extract file names."""

import argparse
from concurrent.futures import ThreadPoolExecutor, as_completed
from hashlib import sha256
import io
import os
from pathlib import Path
import subprocess
import tempfile
import zipfile
import zlib

from scripts.fire_blind_infer import check, freeze
from scripts.fire_blind_server import private_folder, publish

URL = "https://archive.org/download/smokenet-projectx/smokenet-projectx.zip"
SIZE = 23073855707
RANGES = {
    "catalog": (
        23073583598,
        SIZE,
        "371048964928d265a7ae39807cc30c14ded6f7feec1b13312a68731d108cfa4e",
    ),
    "annotations": (
        0,
        7135971,
        "112f8695c88435d98cb6737407371f1cf05ec1c16e96ca820313fc30c7a14d9a",
    ),
}
START, STOP = 7135971, 1061639418
CHUNK = 16 * 1024 * 1024
INNER = "smokenet-projectx/frames_100.zip"
SAMPLED = "95a0cd1a4008e4403b70ebfbbeaa54fb6268df53d30f6d38b28c1b08a77d4efa"


def fetch(folder, first, end):
    size = end - first
    check(0 <= first < end <= SIZE and size <= CHUNK)
    with tempfile.TemporaryDirectory(dir=folder) as tmp:
        path = Path(tmp) / "part"
        headers = Path(tmp) / "headers"
        subprocess.run(
            [
                "curl",
                "--disable",
                "--silent",
                "--show-error",
                "--fail",
                "--proto",
                "=https",
                "--location",
                "--max-redirs",
                "6",
                "--range",
                f"{first}-{end - 1}",
                "--max-filesize",
                str(size),
                "--connect-timeout",
                "20",
                "--max-time",
                "140",
                "--retry",
                "2",
                "--dump-header",
                str(headers),
                "--output",
                str(path),
                URL,
            ],
            check=True,
            timeout=480,
        )
        fields = (
            headers.read_bytes()
            .decode("latin1")
            .strip()
            .split("\r\n\r\n")[-1]
            .lower()
            .splitlines()
        )
        check(
            fields[0].split()[1] == "206"
            and f"content-range: bytes {first}-{end - 1}/{SIZE}" in fields
            and path.stat().st_size == size,
            "Unconfirmed archive range",
        )
        return path.read_bytes()


def chunk(folder, first, end, filename, expected=None):
    path = folder / filename
    if not path.exists():
        raw = fetch(folder, first, end)
        if expected:
            check(sha256(raw).hexdigest() == expected, "Changed public archive")
        publish(path, raw)
    check(not path.is_symlink() and path.stat().st_size == end - first)
    pin = sha256(path.read_bytes()).hexdigest()
    check(expected is None or pin == expected, "Archive differs from pin")
    if not expected:
        freeze(path.with_suffix(".sha256"), pin)
    return (first, end, path, pin)


class Window(io.RawIOBase):
    """Supply only verified spans while preserving the original ZIP64 offsets."""

    def __init__(self, parts):
        self.parts = parts
        self.pos = 0

    def seekable(self):
        return True

    def seek(self, offset, whence=0):
        self.pos = (0, self.pos, SIZE)[whence] + offset
        check(0 <= self.pos <= SIZE)
        return self.pos

    def tell(self):
        return self.pos

    def read(self, count=-1):
        stop = SIZE if count < 0 else min(self.pos + count, SIZE)
        out = bytearray()
        for a, b, path, pin in self.parts:
            if self.pos >= stop:
                break
            if a <= self.pos < b:
                with path.open("rb") as src:
                    src.seek(self.pos - a)
                    data = src.read(min(stop, b) - self.pos)
                out.extend(data)
                self.pos += len(data)
        check(self.pos == stop, "Unrequested part of archive")
        return bytes(out)


def inputs(folder, download=False):
    private_folder(folder)
    files = []
    for name, (start, end, expected) in RANGES.items():
        check(download or (folder / (name + ".bin")).exists(), "Missing source index")
        files.append(chunk(folder, start, end, name + ".bin", expected))
    return files


def frames(folder, files):
    dest = folder / "frames.zip"
    receipt = folder / "frames.json"
    if dest.exists():
        check(not dest.is_symlink() and receipt.is_file(), "Incomplete frame archive")
        import json

        record = json.loads(receipt.read_bytes())
        check(
            record["catalog"] == RANGES["catalog"][2]
            and record["sha256"] == SAMPLED == file_hash(dest)
        )
        return
    spans = folder / "spans"
    spans.mkdir(mode=0o700, exist_ok=True)
    private_folder(spans)
    with ThreadPoolExecutor(max_workers=2) as pool:
        jobs = [
            pool.submit(chunk, spans, x, min(STOP, x + CHUNK), str(x) + ".bin")
            for x in range(START, STOP, CHUNK)
        ]
        for count, job in enumerate(as_completed(jobs), 1):
            files.append(job.result())
            if count % 4 == 0 or count == len(jobs):
                print(f"Verified {count}/{len(jobs)} ranges", flush=True)
    with zipfile.ZipFile(Window(sorted(files))) as outer:
        member = outer.getinfo(INNER)
        check(member.file_size == 1068425419 and member.CRC == 3280305821)
        with tempfile.NamedTemporaryFile(dir=folder) as out, outer.open(member) as src:
            h = sha256()
            crc = 0
            while data := src.read(2**20):
                out.write(data)
                crc = zlib.crc32(data, crc)
                h.update(data)
            out.flush()
            os.fsync(out.fileno())
            check(
                crc == member.CRC
                and out.tell() == member.file_size
                and h.hexdigest() == SAMPLED
            )
            with zipfile.ZipFile(out.name) as inner:
                check(inner.testzip() is None, "Frame CRC mismatch")
            freeze(
                receipt,
                dict(
                    catalog=RANGES["catalog"][2],
                    sha256=h.hexdigest(),
                    chunks=[[a, b, pin] for a, b, _, pin in sorted(files)],
                ),
            )
            os.link(out.name, dest)


def file_hash(path):
    with path.open("rb") as src:
        h = sha256()
        while data := src.read(2**20):
            h.update(data)
        return h.hexdigest()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("folder", type=Path)
    parser.add_argument("--frames", action="store_true")
    args = parser.parse_args()
    os.umask(0o077)
    args.folder.mkdir(mode=0o700, exist_ok=True)
    verified = inputs(args.folder, download=True)
    if args.frames:
        frames(args.folder, verified)
