"""Regenerate the private, already-opened FIRESENSE paired review fixture from its relay."""
import argparse
from fractions import Fraction
from hashlib import sha256
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import time

import av

from generic_agents import fire_frame_detail as detail
from generic_agents.instance_live_video_runner import picture
from scripts.fire_wire_probe import source, exposure, encode


STANDARD = "9184b1d180aaadb3467061f99543d4b6bad958503f45e81411a9177c0d083eda"
LOSSLESS = "8e8c0e09643f96fc190ad19eb2f408588702216a25a92399edf3300b37abf9b4"


def sample(root):
    row, video, clock = source(root.resolve(), "pos03")
    with TemporaryDirectory() as folder:
        relay = Path(folder) / "relay.mkv"
        encode(os.environ["GA_FIRE_ENCODER"], video, relay)
        with av.open(str(relay)) as stream:
            for i, frame in enumerate(stream.decode(video=0)):
                if i == 0:
                    origin = frame.pts
                exposure(i, frame.pts, origin, frame.time_base, clock, Fraction(row["time_base"]))
                if i != 172:
                    continue
                if (frame.width, frame.height) != (row["width"], row["height"]):
                    raise ValueError("Changed exposure geometry")
                now = time.monotonic()
                holder = detail.Originals(now + detail.AGE)

                def retain(jpeg, preview):
                    holder.put(now, detail.key(frame.pts, i + 1, jpeg), preview)

                jpeg = picture(frame, retain=retain)
                raw = holder.get(detail.key(frame.pts, i + 1, jpeg), lossless=True)
                if sha256(jpeg).hexdigest() != STANDARD or sha256(raw).hexdigest() != LOSSLESS:
                    raise ValueError("Paired fixture changed")
                return raw
    raise ValueError("Missing exposure")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("archive", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    data = sample(args.archive)
    with open(args.output, "xb", opener=lambda name, flags: os.open(name, flags, 0o600)) as dest:
        dest.write(data)
    print(sha256(data).hexdigest())
