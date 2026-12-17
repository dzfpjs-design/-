"""Rebuild one offline, minute-sampled HPWREN day without imputing a fire label."""

import argparse
from datetime import datetime, timezone
import json
from pathlib import Path
import re
import time
from zoneinfo import ZoneInfo

from scripts.fire_external_fetch import sha, save

CAMERA = "bh-w-mobo-c"
DAY = "20261203"
ZONE = ZoneInfo("America/Los_Angeles")
CDN = "https://cdn.hpwren.ucsd.edu/"
CREDIT = "Data courtesy of HPWREN, University of California San Diego (https://www.hpwren.ucsd.edu/)."
LICENSE = "https://www.hpwren.ucsd.edu/cc.html"
PINS = {
    DAY: "a4375160cc85b844f33ac6656b8927b8e5bc07db3b5d155c469ef2768987766a",
    "20261204": "ffabc5db3c061a181055caf6acea346f0f1ef1ac4f2d6baac6efbdb65d0e940d",
}
INPUTS = {
    DAY: "5310c37c99875d0875478797ff27e0fc5f7f1f0473a369c7e48151306e78ff1f",
    "20261204": "6e279f8fbb1541066cf05d38b78481e8bfe094ad219f1b758efea2fcbf3f955d",
}
CLOCK = {
    DAY: "f1bc494369a88890fc6cb728a54af0600a8a6b445f1d2dc50f2951b5fdaaf4b1",
    "20261204": "410bfb830dfff14c11bc9d558e195ee2a376ad144573e9d0c0a17d0975d7d5ab",
}


def archive_files(day):
    if day not in PINS:
        raise ValueError("Only pinned archives are supported")
    base = f"{CDN}hpwren-cameras/{CAMERA}/{day[:4]}/{day}/"
    for n in range(1, 9):
        yield f"Q{n}.mp4", base + f"Q{n}.mp4"
        yield f"Q{n}.txt", base + f"{day}_{CAMERA}_Q{n}.txt"


def timestamps(raw, part, day):
    lines = raw.decode("ascii").splitlines()
    if len(lines) != 180 or any(not re.fullmatch(r"\d{10}\.jpg", line) for line in lines):
        raise ValueError("Unexpected frame list")
    values = [int(t[:-4]) for t in lines]
    for index, stamp in enumerate(values):
        local = datetime.fromtimestamp(stamp, ZONE)
        if local.strftime("%Y%m%d") != day or local.hour * 60 + local.minute != (part - 1) * 180 + index:
            raise ValueError("Wrong date, clock or sequence")
    return values


def verify(root, day):
    files = [dict(file=k, url=u, sha256=sha((root / k).read_bytes())) for k, u in archive_files(day)]
    digest = sha("".join(x["sha256"] + "  " + x["file"] + "\n" for x in files).encode())
    if digest != PINS[day]:
        raise ValueError("Changed MP4 or frame list")
    return files


def rebuild(root, day):
    import cv2

    cv2.setNumThreads(1)
    files = verify(root, day)
    out = root / "frames"
    out.mkdir(exist_ok=True)
    rows = []
    seen = {}
    repeated = []
    stamps = []
    for part in range(1, 9):
        seq = timestamps((root / f"Q{part}.txt").read_bytes(), part, day)
        cap = cv2.VideoCapture(str(root / f"Q{part}.mp4"), cv2.CAP_FFMPEG, [cv2.CAP_PROP_N_THREADS, 2])
        try:
            for stamp in seq:
                ok, frame = cap.read()
                if not ok or frame.shape != (2048, 3072, 3):
                    raise ValueError("Missing image or resolution change")
                reduced = cv2.resize(frame, (1536, 1024), interpolation=cv2.INTER_AREA)
                good, image = cv2.imencode(".jpg", reduced, [cv2.IMWRITE_JPEG_QUALITY, 95])
                if not good:
                    raise ValueError("Encoding failed")
                raw = image.tobytes()
                key = sha(raw)
                stamps.append(stamp)
                if key in seen:
                    repeated.append(dict(stamp=stamp, duplicate_of=seen[key]))
                    continue
                seen[key] = stamp
                path = out / f"{stamp}.jpg"
                if path.exists():
                    if sha(path.read_bytes()) != key:
                        raise ValueError("Changed frame " + path.name)
                else:
                    save(path, raw)
                rows.append(
                    dict(
                        site="bh",
                        group=day + "_" + CAMERA,
                        stamp=stamp,
                        digest=key,
                        file=path.relative_to(root).as_posix(),
                        size=[1536, 1024],
                    )
                )
            if cap.read()[0]:
                raise ValueError("More frames than timestamps")
        finally:
            cap.release()
        if not (root / "source.json").exists():
            save(root / "status.json", dict(parts=part, frames=len(stamps), unique=len(rows)))
    gaps = [j - i for i, j in zip(stamps, stamps[1:])]
    if repeated or sha(encode(rows)) != INPUTS[day]:
        raise ValueError("Unexpected duplicate or decoder variation")
    publish(root / "inputs.json", rows)
    summary = dict(
        source=files,
        camera=CAMERA,
        day=day,
        timezone=str(ZONE),
        credit=CREDIT,
        license=LICENSE,
        samples=len(stamps),
        unique=len(rows),
        repeated=repeated,
        first=stamps[0],
        last=stamps[-1],
        min_gap=min(gaps),
        max_gap=max(gaps),
        fire_truth=None,
        inputs_sha256=sha((root / "inputs.json").read_bytes()),
    )
    publish(root / "source.json", summary)
    return summary


def encode(payload):
    return json.dumps(payload, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()


def publish(path, payload):
    if path.exists():
        if path.read_bytes() != encode(payload):
            raise ValueError("Unexpected manifest drift")
    else:
        save(path, payload)


def reference(day, part, stamp):
    return f"{CDN}MTA/{CAMERA}/large/{day}/Q{part}/{stamp}.jpg"


def fetch(root, day):
    """Explicit, rate-limited archive access. No lookup of a live camera."""
    import requests

    if (
        day not in PINS
        or datetime.now(timezone.utc).timestamp()
        < datetime.strptime(day, "%Y%m%d").replace(tzinfo=ZONE).timestamp() + 2 * 86400
    ):
        raise ValueError("Requires a complete archive older than 24 hours")
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    with requests.Session() as session:

        def download(path, url, limit):
            if path.exists():
                return
            time.sleep(2)
            with session.get(url, stream=True, timeout=(10, 40), allow_redirects=False) as res:
                size = int(res.headers.get("Content-Length", 0))
                if res.status_code != 200 or not 0 < size <= limit:
                    raise ValueError(f"Unavailable archive {path.name}, HTTP {res.status_code}")
                raw = res.raw.read(size)
                if len(raw) != size:
                    raise ValueError("Interrupted transfer")
                save(path, raw)

        for name, url in archive_files(day):
            download(root / name, url, 68000000 if name.endswith(".mp4") else 6000)
        verify(root, day)
        for n in range(1, 9):
            value = timestamps((root / f"Q{n}.txt").read_bytes(), n, day)[90]
            download(root / f"check-{n}.jpg", reference(day, n, value), 4000000)


def check_clock(root, day):
    """Compare the timestamped JPEG at minute 90 in every block to adjacent decoded frames."""
    import cv2
    import numpy as np

    observations = []
    for part in range(1, 9):
        ts = timestamps((root / f"Q{part}.txt").read_bytes(), part, day)
        stamp = ts[90]
        raw = (root / f"check-{part}.jpg").read_bytes()
        a = cv2.imdecode(np.frombuffer(raw, np.uint8), cv2.IMREAD_GRAYSCALE)
        if a is None:
            raise ValueError("Invalid reference image")
        a = cv2.resize(a, (1536, 1024), interpolation=cv2.INTER_AREA)
        errors = []
        for i in (89, 90, 91):
            data = cv2.imread(str(root / "frames" / f"{ts[i]}.jpg"), cv2.IMREAD_GRAYSCALE)
            errors.append(float(cv2.absdiff(data, a).mean()))
        if errors[1] >= min(errors[0], errors[2]):
            raise ValueError("Ambiguous video to clock alignment")
        observations.append(
            dict(
                part=part,
                stamp=stamp,
                url=reference(day, part, stamp),
                sha256=sha(raw),
                mean_absolute_error=errors,
            )
        )
    if sha(encode(observations)) != CLOCK[day]:
        raise ValueError("Timestamp cross-check changed")
    publish(root / "clock.json", observations)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path)
    parser.add_argument("--day", choices=list(PINS))
    parser.add_argument("--fetch", action="store_true", help="Download public archived files only")
    args = parser.parse_args()
    for day in [args.day] if args.day else list(PINS):
        folder = args.root if day == DAY else args.root / day
        if args.fetch:
            fetch(folder, day)
        summary = rebuild(folder, day)
        check_clock(folder, day)
        print(day, summary["unique"], summary["inputs_sha256"])


if __name__ == "__main__":
    main()
