"""Prepare private, anonymous, camera-clock review views without reading any labels."""

import argparse
from datetime import datetime, timedelta
from hashlib import sha256
from io import BytesIO
import json
import os
from pathlib import Path

from scripts.fire_archive_clips import read
from scripts.fire_blind_infer import check, freeze
from scripts.fire_blind_server import private_folder, publish
from scripts.fire_projectx_hold_clock import SEAL, inputs, intervals
from scripts.fire_projectx_ptz import PTZ

TICK = timedelta(milliseconds=10)
# Exclude the bottom telemetry bar from the reviewer image AND its box coordinates.
CROP = (0, 0, 1920, 1008)
RENDER = "rgb-1920x1008-jpeg96-444-v1"


def times_for(frames):
    start = datetime.fromisoformat(frames[0][2])
    result = []
    for _, _, text, _ in frames:
        stamp = datetime.fromisoformat(text)
        ticks, remainder = divmod(stamp - start, TICK)
        check(
            stamp.tzinfo is None
            and not remainder
            and (not result or result[-1] < ticks <= result[-1] + 6000)
        )
        result.append(ticks)
    return [n // 100 if n % 100 == 0 else n / 100 for n in result]


def verify_spans(rows, spans):
    used = set()
    previous = -1
    for a, b in spans:
        check(previous < a < b < len(rows))
        segment = rows[a : b + 1]
        times_for(segment)
        check(rows[a][3] is not None)
        for i, (n, pts, _, pose) in enumerate(segment, a):
            check(n == i and type(pts) is int and pose == rows[a][3])
            check(i == a or pts > rows[i - 1][1])
            used.add(n)
        previous = b
    return used


def render(raw, frames, keep, folder):
    import av

    pins = {}
    with av.open(
        BytesIO(raw),
        format="mov",
        options={"enable_drefs": "0", "use_absolute_path": "0"},
    ) as stream:
        (track,) = stream.streams.video
        check(track.codec_context.name == "h264" and track.frames == len(frames))
        track.thread_type = "FRAME"
        track.thread_count = 4
        count = 0
        for i, picture in enumerate(stream.decode(video=0)):
            check(
                not picture.is_corrupt
                and (picture.width, picture.height) == (1920, 1080)
            )
            check(frames[i][:2] == [i, picture.pts])
            count += 1
            if i not in keep:
                continue
            buf = BytesIO()
            picture.to_image().crop(CROP).save(buf, "JPEG", quality=96, subsampling=0)
            raw_jpeg = buf.getvalue()
            pin = sha256(raw_jpeg).hexdigest()
            path = folder / f"{i}.jpg"
            try:
                publish(path, raw_jpeg)
            except FileExistsError:
                check(not path.is_symlink() and read(path, pin) == raw_jpeg)
            pins[str(i)] = pin
        check(count == len(frames) and len(pins) == len(keep))
    return pins


def prepare(sealed, clocks, ptz, out):
    private_folder(clocks)
    out.mkdir(mode=0o700, exist_ok=True)
    private_folder(out)
    check(not ptz.is_symlink())
    pins = json.loads(read(ptz, PTZ))
    sources, _, load = inputs(sealed)
    check(
        pins["seal"] == SEAL
        and not pins["model_predictions"]
        and not pins["scene_labels"]
    )
    windows = json.loads(read(clocks / "windows.json", pins["windows_sha256"]))
    index = json.loads(read(clocks / "index.json", pins["index_sha256"]))
    items = {}
    for key, pose in pins["clips"].items():
        path = out / key
        path.mkdir(mode=0o700, exist_ok=True)
        private_folder(path)
        pin = pose["clock_sha256"]
        check(pin == index["clocks"][key]["sha256"])
        clock = json.loads(read(clocks / (key + ".json"), pin))
        check(clock["source"] == sources[key]["sha256"] == pose["source"])
        check(clock["group"] == pose["group"] == sources[key]["group"])
        check([r[:3] for r in clock["frames"]] == [r[:3] for r in pose["frames"]])
        spans = intervals(clock["frames"])
        check(dict(sha256=pin, **spans) == windows["windows"][key])
        check(
            all(
                any(left <= a < b <= right for left, right in spans["spans"])
                for a, b in pose["spans"]
            )
        )
        used = verify_spans(pose["frames"], pose["spans"])
        hashes = render(load(key[:12]), pose["frames"], used, path)
        items[key] = dict(
            frames=pose["frames"],
            spans=pose["spans"],
            jpeg=hashes,
            source=pose["source"],
            group=pose["group"],
            clock=pin,
        )
        print(len(hashes), len(pose["spans"]), flush=True)
    return freeze(
        out / "views.json",
        dict(
            ptz=PTZ,
            archive=SEAL,
            clips=items,
            crop=CROP,
            render=RENDER,
            allow_model_access=False,
            acceptance=False,
            field_evidence=False,
        ),
    )


if __name__ == "__main__":
    os.umask(0o077)
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("sealed", "clocks", "ptz", "out"):
        parser.add_argument("--" + name, required=True, type=Path)
    print(prepare(**vars(parser.parse_args())))
