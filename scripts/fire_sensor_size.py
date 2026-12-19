"""Paired H.264 test. No requests to cameras, live databases or notification services."""
from concurrent.futures import ThreadPoolExecutor
from io import BytesIO
from pathlib import Path
import argparse
import json

from PIL import Image

from scripts.fire_bench import _read
from scripts.fire_feature_maps import seal, checked, store, digest
from scripts.fire_gateway_detail import LIMIT
from scripts.fire_gateway_keyframes import OPTIONS, keyframe
from scripts.fire_prior_cues import require

INDEX = "efa4890f28d1bf217664b97262abe321b44fb3f4b6ac5a86bc0f9ae3d54b340b"
PROFILES = dict(normal=(1280, 720), primary=(1280, 1280), secondary=(1024, 1024))


def inputs(root):
    base = root / "值守画质-1218/keys"
    index = json.loads(checked(base / "index.json", INDEX))
    method = json.loads(checked(base / "method.json", index["method"]))
    require(method["options"] == OPTIONS)
    rows = []
    for name, pin in sorted(index["blocks"].items()):
        require(Path(name).name == name)
        block = json.loads(checked(base / name, pin))
        require(block["method"] == index["method"] and block["engine"] == index["engine"])
        rows.extend(block["rows"])
    require([row["key"] for row in rows] == method["keys"] and len(set(method["keys"])) == 1124)
    stills = root / "连续视频/网关逐帧复核/stills"
    sealed = json.loads(checked(stills / "sealed.json", method["source"]))
    files = json.loads(checked(stills / "plan.json", sealed["plan"]))["images"]
    paths = {key: name for name, key in files}
    require(len(paths) == len(files))
    return index["engine"], method["labels"], rows, paths


def render(source, bounds):
    image = source.copy()
    image.thumbnail(bounds)
    stream = BytesIO()
    image.save(stream, format="JPEG", quality=72, optimize=False)
    return image.size, stream.getvalue()


def prepare(root, output, workers):
    import PIL
    import av
    from generic_agents.instance_live_video_runner import picture

    engine, _, rows, files = inputs(root)
    require(dict(av=av.__version__, codec=list(av.library_versions["libavcodec"]), pillow=PIL.__version__) == engine)
    protocol = seal(output / "protocol.json", dict(engine=engine, index=INDEX, profiles=PROFILES,
                    script=digest(Path(__file__).read_bytes())))

    def make(row):
        key = row["key"]
        directory = output / "photos" / key
        dest = directory / "record.json"
        if not dest.exists():
            raw = _read(root, dict(file=files[key], sha256=key))
            with Image.open(BytesIO(raw)) as image:
                require(0 < image.width * image.height <= 16_000_000)
                frame, packet = keyframe(image.convert("RGB"))
            require(packet == row["packet"])
            source = frame.to_image()
            variants = {}
            for name, bounds in PROFILES.items():
                size, data = render(source, bounds)
                if name == "normal":
                    require(digest(data) == row["normal"]["digest"] and data == picture(frame))
                require(0 < len(data) <= LIMIT)
                variants[name] = dict(size=size, length=len(data), sha=store(directory / (name+".jpg"), data))
            seal(dest, dict(protocol=protocol, key=key, shape=source.size, images=variants))
        data = dest.read_bytes()
        saved = json.loads(data)
        require(saved["protocol"] == protocol and saved["key"] == key)
        require(saved["images"]["normal"]["sha"] == row["normal"]["digest"])
        for name in PROFILES:
            checked(directory / (name+".jpg"), saved["images"][name]["sha"])
        return digest(data)

    with ThreadPoolExecutor(workers) as pool:
        pins = []
        for pin in pool.map(make, rows):
            pins.append(pin)
            if len(pins) % 128 == 0:
                print("encoded", len(pins), flush=True)
    print("inputs", seal(output / "index.json", dict(protocol=protocol, files=pins)))


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("root", type=Path)
    cli.add_argument("output", type=Path)
    cli.add_argument("--workers", type=int, default=5)
    args = cli.parse_args()
    prepare(args.root.resolve(), args.output, args.workers)
