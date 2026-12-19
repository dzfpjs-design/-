"""Subset of Chen et al., FLAME 2 (10.21227/swyw-6j78), CC BY 4.0. Research only."""
import argparse
from concurrent.futures import ThreadPoolExecutor
from io import BytesIO
from pathlib import Path
import re
import struct
import time
from urllib.error import URLError
from urllib.request import Request, urlopen
import zlib

from PIL import Image

from scripts.fire_feature_maps import checked, digest, seal, store
from scripts.fire_prior_cues import require

REPO = ("https://huggingface.co/datasets/hanvithSai/gavin-flame2-raw-partial/resolve/"
        "0664bf007f2f82f90be09bd05bc5f19c8ddfcad6/")
PAIRS = REPO + "%239%29%20254p%20Frame%20Pairs.zip"
LABELS = REPO + "%2310%29%20Frame%20Pair%20Labels.txt"
SIZE = 8917245884
OFFSET = 8906936670
DIRECTORY = "36b260ec92c51664f402e505016be3fc128c072dc4cf573ae10f5974ff12e5a7"
MARKS = "99c465d3ec8305e552e1dba8b4c894acf891ab7dfa489b9f3c2b391fc0060515"
N = 53451
CHANNELS = ("RGB", "Thermal")


def get(url, first, end):
    require(0 <= first < end <= SIZE and end-first <= 16*1024*1024)
    req = Request(url)
    if url == PAIRS:
        req.add_header("Range", f"bytes={first}-{end-1}")
    for attempt in range(3):
        try:
            with urlopen(req, timeout=40) as response:
                if url == PAIRS:
                    require(response.status == 206 and response.headers["Content-Range"]
                            == f"bytes {first}-{end-1}/{SIZE}")
                else:
                    require(url == LABELS and response.status == 200)
                raw = response.read(end-first+1)
            require(len(raw) == end-first)
            return raw
        except (URLError, TimeoutError, ConnectionError):
            if attempt == 2:
                raise
            time.sleep(2**attempt)


def fixed(path, sha, url, first, end):
    if not path.exists():
        raw = get(url, first, end)
        require(digest(raw) == sha)
        store(path, raw)
    return checked(path, sha)


def catalog(raw):
    require(digest(raw) == DIRECTORY)
    files = {}
    pos = 0
    for _ in range(2*N):
        require(raw[pos:pos+4] == b"PK\x01\x02" and struct.unpack_from("<H", raw, pos+10)[0] == 8)
        crc, length, size, n, extra, comment = struct.unpack_from("<3I3H", raw, pos+16)
        at, = struct.unpack_from("<I", raw, pos+42)
        name = raw[pos+46:pos+46+n].decode("ascii")
        if at == 0xffffffff:
            require(extra == 12 and raw[pos+46+n:pos+50+n] == b"\x01\x00\x08\x00")
            at, = struct.unpack_from("<Q", raw, pos+50+n)
        match = re.fullmatch(r"254p (RGB|Thermal) Images/254p \1 Frame \((\d+)\)\.jpg", name)
        require(match and 0 < length < 300000 and 0 < size < 300000)
        key = match[1], int(match[2])
        require(key not in files and 1 <= key[1] <= N and 0 <= at < at+length < OFFSET)
        files[key] = (at, name, length, size, crc)
        pos += 46+n+extra+comment
    require(pos+OFFSET == 8917245786 and raw[pos:pos+4] == b"PK\x06\x06")
    return files


def samples(raw):
    """Eight adjacent frames per range, separated NN windows, and one transition."""
    require(digest(raw) == MARKS)
    labels = {}
    anchors = [10030 + 220*i for i in range(16)]
    for line in raw.decode("ascii").splitlines():
        match = re.fullmatch(r"(\d+)\s+(\d+)\s+([YN]{2})", line)
        if not match:
            continue
        lo, hi = int(match[1]), int(match[2])
        if match[3] != "NN":
            anchors.append((lo+hi)//2-3)
        for i in range(lo, hi+1):
            labels[i] = "conflict" if i in labels else match[3]
    require(len(labels) == N and [k for k, v in labels.items() if v == "conflict"] == [41642])
    anchors.append(13697)
    require(len(anchors) == 35 and len({i for a in anchors for i in range(a, a+8)}) == len(anchors)*8)
    return {a: [labels[i] for i in range(a, a+8)] for a in sorted(anchors)}


def unpack(data, entry):
    _, name, length, size, crc = entry
    require(data[:4] == b"PK\x03\x04" and struct.unpack_from("<H", data, 8)[0] == 8)
    n, e = struct.unpack_from("<HH", data, 26)
    start = 30+n+e
    require(data[30:30+n].decode("ascii") == name and start+length <= len(data))
    reader = zlib.decompressobj(-15)
    raw = reader.decompress(data[start:start+length], size+1)
    require(reader.eof and not reader.unconsumed_tail and not reader.unused_data
            and len(raw) == size and zlib.crc32(raw) == crc)
    return raw


def collect(folder):
    files = catalog(fixed(folder/"index.bin", DIRECTORY, PAIRS, OFFSET, SIZE))
    windows = samples(fixed(folder/"labels.txt", MARKS, LABELS, 0, 543))
    protocol = seal(folder/"plan.json", dict(directory=DIRECTORY, labels=MARKS, windows=windows,
                    code=digest(Path(__file__).read_bytes())))
    jobs = [(channel, a) for a in windows for channel in CHANNELS]

    def load(job):
        channel, a = job
        group = [(files[channel, i], folder / channel / f"{i}.jpg") for i in range(a, a+8)]
        first = group[0][0][0]
        last = group[-1][0]
        require(first < last[0])
        if not all(path.exists() for _, path in group):
            data = get(PAIRS, first, min(OFFSET, last[0]+last[2]+512))
            for item, path in group:
                store(path, unpack(data[item[0]-first:], item))
        hashes = []
        for (_, _, _, size, crc), path in group:
            raw = path.read_bytes()
            require(len(raw) == size and zlib.crc32(raw) == crc)
            with Image.open(BytesIO(raw), formats=("JPEG",)) as im:
                require(im.size == (254, 254))
                im.load()
            hashes.append(digest(raw))
        return hashes

    result = {}
    with ThreadPoolExecutor(4) as pool:
        for (channel, a), hashes in zip(jobs, pool.map(load, jobs), strict=True):
            result.setdefault(a, {})[channel] = hashes
            if channel == "Thermal":
                print("paired", a, flush=True)
    print("sealed", seal(folder/"pairs.json", dict(protocol=protocol, groups=result)))


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("folder", type=Path)
    collect(cli.parse_args().folder)
