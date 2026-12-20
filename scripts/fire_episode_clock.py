"""Bind actual printed dates and times to two previously opened GWFP control clips."""

import argparse
from datetime import datetime
from hashlib import sha256
from io import BytesIO
from pathlib import Path

from scripts.fire_blind_infer import check, freeze

# These are transcriptions of the visible overlays on the *originals*.
# File dates, the 8 fps movie and the old i*60 convention are not camera time.
SAMPLES = {
    ("fog05", 0): "20240711.180010",
    ("clear10", 0): "20240723.150037",
    ("clear10", 99): "20240723.163936",
    ("fog05", 173): "20240711.205310",
    ("clear10", 173): "20240723.175336",
}
ALPHABET = "0123456789."
CLIPS = ("fog05", "clear10")


def cells(frame):
    import numpy as np

    check(
        frame.format.name in ("yuv420p", "yuvj420p")
        and (frame.width, frame.height) == (3072, 2048)
    )
    # The yellow overlay has high contrast in chroma even on a bright sky.
    plane = frame.planes[1]
    u = np.frombuffer(plane, dtype=np.uint8).reshape(plane.height, plane.line_size)
    glyphs = (
        u[3:20, 20:200]
        .reshape(17, 15, 12)
        .transpose(1, 0, 2)
        .reshape(15, -1)
        .astype(float)
    )
    glyphs -= glyphs.mean(axis=1, keepdims=True)
    return glyphs / np.maximum(np.linalg.norm(glyphs, axis=1, keepdims=True), 1)


def templates(data):
    import numpy as np

    bank = []
    for symbol in ALPHABET:
        refs = [
            data[name][i, j]
            for (name, i), text in SAMPLES.items()
            for j, c in enumerate(text)
            if c == symbol
        ]
        bank.append(np.mean(refs, axis=0))
    matrix = np.asarray(bank)
    return matrix / np.linalg.norm(matrix, axis=1, keepdims=True)


def read_clock(scores):
    import numpy as np

    check(scores.shape == (15, len(ALPHABET)) and np.isfinite(scores).all())
    ordered = np.sort(scores, axis=1)
    quality = ordered[:, -1].min()
    margin = (ordered[:, -1] - ordered[:, -2]).min()
    check(quality >= 0.85 and margin >= 0.15, "Uncertain clock glyph")
    token = "".join(ALPHABET[j] for j in scores.argmax(axis=1))
    check(token[8] == "." and token.count(".") == 1)
    stamp = datetime.strptime(token, "%Y%m%d.%H%M%S")
    return stamp, round(float(quality), 4), round(float(margin), 4)


def timeline(name, scores, frames):
    result = []
    for i, (frame, matrix) in enumerate(zip(frames, scores, strict=True)):
        stamp, quality, margin = read_clock(matrix)
        if (name, i) in SAMPLES:
            check(stamp.strftime("%Y%m%d.%H%M%S") == SAMPLES[name, i])
        if not i:
            origin = stamp
        seconds = int((stamp - origin).total_seconds())
        check(
            not i or seconds > result[-1]["seconds"], "Camera time reversed or repeated"
        )
        check(frame["i"] == i)
        result.append(
            dict(
                i=i,
                display=stamp.isoformat(),
                seconds=seconds,
                jpeg=frame["watch"],
                fit=quality,
                margin=margin,
            )
        )
    return result


def run(root):
    import av
    import numpy as np
    from generic_agents.instance_live_video_runner import picture, _angle
    from scripts import fire_extra_fog as archive
    from scripts.fire_feature_maps import checked

    features, frames, videos = {}, {}, {}
    for n, (entry, path, rows, _) in enumerate(
        archive.sources(root / "早期烟羽白化-1218")
    ):
        name = ("clear" if n % 2 else "fog") + f"{n // 2 + 1:02d}"
        if name not in CLIPS:
            continue
        blit = checked(path / "video.mp4", entry["video"])
        values = []
        with av.open(
            BytesIO(blit),
            mode="r",
            format="mp4",
            options={"protocol_whitelist": "pipe"},
        ) as stream:
            (track,) = stream.streams.video
            check(track.frames == len(rows) == 180)
            track.thread_count = 2
            for frame, meta in zip(stream.decode(track), rows, strict=True):
                check(frame.pts == meta["pts"] and _angle(frame) == 0)
                check(
                    sha256(picture(frame)).hexdigest() == meta["watch"],
                    "Camera input changed",
                )
                values.append(cells(frame))
        features[name] = np.stack(values)
        frames[name] = rows
        videos[name] = entry["video"]
    check(set(features) == set(CLIPS))
    bank = templates(features)
    return dict(
        videos=videos,
        acceptance=False,
        field_evidence=False,
        clips={k: timeline(k, features[k] @ bank.T, frames[k]) for k in CLIPS},
    )


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("root", type=Path)
    cli.add_argument("out", type=Path)
    args = cli.parse_args()
    print(freeze(args.out / "clocks.json", run(args.root)))
