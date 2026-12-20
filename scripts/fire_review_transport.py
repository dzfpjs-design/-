"""Paired still-image compression audit on already opened development groups only."""
from collections import Counter
from datetime import datetime, timezone
from hashlib import sha256
import json
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory

from scripts import fire_stream_gaps as gaps
from scripts.fire_wire_probe import ENCODER


def select_frames(rows):
    """Never assign truth to an earlier unmarked prompt."""
    marked = [i for i, row in enumerate(rows) if row["t"] >= 0]
    hit = [i for i in marked if rows[i]["hit"]]
    original = [i for i in hit if rows[i]["base"]]
    if not hit:
        for i in marked:
            yield "miss", i
    elif not original or hit[0] < original[0]:
        yield "early" if original else "gain", hit[0]
    before = [i for i, row in enumerate(rows) if row["t"] < 0 and row["shown"]]
    if before and not any(rows[i]["base"] for i in before):
        yield "unknown", before[0]


def subset(folder, french):
    indices = {name: gaps.load(folder/name/"index.json", gaps.PINS[name])
               for name in ("camera", "双模型", "采样-camera")}
    truth = gaps.load(french/"labels.json", gaps.PINS["labels"])
    inventory = gaps.load(french/"inventory.json", gaps.PINS["inventory"])
    days = {v["key"]: v["day"] for v in inventory["groups"] if not v["excluded"]}
    ordered = sorted(truth, key=lambda v: (days[v["key"]], v["frames"][0]["sha256"]))
    seen = set()
    for number, reference in enumerate(ordered, 1):
        rows, _ = gaps.group_rows(folder, indices, reference, seen)
        for tag, index in select_frames(rows):
            frame = reference["frames"][index]
            photo = folder/"复核画面"/(frame["sha256"]+".jpg")
            gaps.require(photo.is_file() and not photo.is_symlink())
            raw = photo.read_bytes()
            gaps.require(sha256(raw).hexdigest() == frame["sha256"])
            yield tag, number, rows[index]["t"], frame["boxes"], raw
    gaps.require(len(seen) == 584)


def compress(raw, quality=72):
    gaps.require(quality in (72, 90))
    # Keep the FFmpeg libraries from PyAV separate from the model's OpenCV process.
    decoder = """import av, sys
sys.path.insert(0, sys.argv[1])
from generic_agents.instance_live_video_runner import picture
with av.open(sys.argv[2]) as stream:
    frame, = stream.decode(video=0)
    if sys.argv[3] == "72":
        data = picture(frame)
    else:
        from io import BytesIO
        from generic_agents.instance_live_video_runner import _angle
        if (frame.width, frame.height, _angle(frame)) != (1280, 720, 0):
            raise ValueError("Unexpected archive geometry")
        image = frame.to_image()
        out = BytesIO()
        image.save(out, format="JPEG", quality=90, optimize=False)
        data = out.getvalue()
        if not 0 < len(data) <= 1024*1024:
            raise ValueError("Frame over limit")
    sys.stdout.buffer.write(data)
"""
    with TemporaryDirectory() as tmp:
        path = Path(tmp)/"source.mkv"
        subprocess.run([os.environ["GA_FIRE_ENCODER"], "-nostdin", "-loglevel", "error",
                        "-f", "mjpeg", "-framerate", "5", "-i", "pipe:0", "-frames:v", "1",
                        *ENCODER, str(path)], input=raw, check=True, timeout=15)
        src = Path(__file__).resolve().parents[1]/"src"
        return subprocess.check_output([sys.executable, "-I", "-B", "-c", decoder, str(src), str(path), str(quality)],
                                       env={"PATH": os.defpath, "LANG": "C.UTF-8"}, timeout=15)


def score(primary, local, raw, marks):
    from scripts.fire_stream_demand import on_demand
    primary._history.clear()
    decision = primary.analyze(raw, captured_at=datetime(2020, 1, 1, tzinfo=timezone.utc),
                               scope_id="archive", source_id="still", view_id="still")
    status, box = on_demand(decision, raw, local)
    gaps.require(status != "unavailable" and decision["secondary_score"] is not None)
    return dict(sha=sha256(raw).hexdigest(), primary=decision["smoke_probability"],
                secondary=decision["secondary_score"], status=status, alarm=decision["alarm"], box=box,
                hit=gaps.match(box, marks) >= .5 if marks else None)


def run(root, station, folder, french, target, baseline=None):
    from scripts.fire_stream_demand import cv2, torch, replay, source
    cv2.setNumThreads(1)
    torch.set_num_threads(1)
    cfg = json.loads((Path.home()/".config/generic-agents/smoke-runtime.json").read_bytes())
    bench = replay.camera.bench
    primary = bench.SmokeDetector(cfg["GA_SMOKE_PRIMARY_ONNX"], cfg["GA_SMOKE_SECONDARY_ONNX"],
                                  primary_sha256=bench.PRIMARY, secondary_sha256=bench.SECONDARY)
    local = source.local.Local(station/"离线复核", source.BUNDLE, root/source.local.core.net.HOME/"权重",
                               root/"SmokeyNet/smokeynet.onnx")
    prior = None
    if baseline is not None:
        prior = gaps.load(baseline, "ef1b48f43877815bc67e9c6c61e76120bb6c4137ece6614d18c0bec817ba1370")
        gaps.require(prior["pins"] == gaps.PINS and prior["codec"] == list(ENCODER)
                     and prior["model"] == source.BUNDLE and prior["primary"] == bench.PRIMARY
                     and prior["secondary"] == bench.SECONDARY)
    groups = []
    for tag, number, offset, marks, raw in subset(folder, french):
        wire = compress(raw)
        if prior is None:
            row = dict(tag=tag, number=number, offset=offset, raw=score(primary, local, raw, marks),
                       wire=score(primary, local, wire, marks))
        else:
            row = prior["groups"][len(groups)]
            gaps.require((row["tag"], row["number"], row["offset"]) == (tag, number, offset)
                         and row["raw"]["sha"] == sha256(raw).hexdigest()
                         and row["wire"]["sha"] == sha256(wire).hexdigest())
        high = compress(raw, 90)
        row.update(high=score(primary, local, high, marks), bytes72=len(wire), bytes90=len(high))
        groups.append(row)
        if len(groups) % 5 == 0:
            print(len(groups), flush=True)
    gaps.require(Counter(row["tag"] for row in groups) == dict(miss=23, gain=4, early=10, unknown=7))
    return gaps.save(target, dict(groups=groups, pins=gaps.PINS, codec=ENCODER, model=source.BUNDLE,
                                  primary=bench.PRIMARY, secondary=bench.SECONDARY,
                                  field_evidence=False, acceptance=False, deploy=False))


if __name__ == "__main__":
    os.umask(0o077)
    print(run(*map(Path, sys.argv[1:])))
