"""Decode only the timestamp band of the second Project X cohort. Never infer smoke."""
import argparse
from concurrent.futures import ProcessPoolExecutor, as_completed
from hashlib import sha256
from io import BytesIO
from itertools import islice, chain
import json
from pathlib import Path

from scripts.fire_blind_infer import check, digest, freeze
from scripts.fire_blind_server import private_folder, publish
from scripts import fire_projectx_hold_clock as clock
from scripts.fire_projectx_followup import load, LIMIT, ORIGINALS, SELECTION

MAX_FRAMES = 25191  # The longest video in the pinned second cohort.
CLOCKS = "de714f5e48d0d694491292a3d45882e26ed723cadce1328eac9ce27b316244db"
BAND_HEIGHT = 40
READERS = {}
ALTERNATE = {}
# Printed time cells only. References are from the first seconds of three
# recordings. Their digits are never used to validate themselves: the nine
# independent OCR checkpoints per recording start at 10% of its duration.
GLYPHS = {
    "35a03551afbb": ((14,17,24),815,{0:"2019/07/13 14:59:36.16",7:"2019/07/13 14:59:48.09"}),
    "acee1c16fb73": ((10,12,19),732,{0:"2019/07/13 14:59:35.56",3:"2019/07/13 14:59:38.56"}),
    "caf82a8da08e": ((17,20,40),1260,{0:"2018/09/04 15:00:00.25",4:"2018/09/04 15:00:05.26",
                                       9:"2018/09/04 15:00:17.25",16:"2018/09/04 15:00:34.25"}),
}


def prepare(bank,root,entries):
    READERS.update(clock.clocks(clock.inputs(bank)[2]))
    ALTERNATE[(13,16,25)] = READERS[(13,16,20)]
    for prefix, (style, x, marks) in GLYPHS.items():
        key, = [k for k in entries if k.startswith(prefix)]
        path = root / (key+".mp4")
        check(not path.is_symlink() and 0 < path.stat().st_size == entries[key]["size"] <= LIMIT)
        raw = path.read_bytes()
        check(sha256(raw).hexdigest() == entries[key]["sha256"])
        anchors = [(band(row,style),x,marks[i])
                   for i,(_,row) in enumerate(islice(strips(raw,False),max(marks)+1)) if i in marks]
        check(len(anchors) == len(marks))
        ALTERNATE[style] = clock.Clock(*style[:2],anchors)


def strips(raw, mkv):
    import av
    import numpy as np
    options = {"enable_drefs":"0", "use_absolute_path":"0"} if not mkv else {}
    with av.open(BytesIO(raw), format="matroska" if mkv else "mov", options=options) as media:
        track, = media.streams.video
        check(track.codec_context.name in ("h264","vp9") and track.frames <= MAX_FRAMES)
        check((track.width,track.height) in ((1920,1080),(1280,720),(1900,1080)))
        track.thread_count = 2
        last = None
        total = 0
        for i, frame in enumerate(media.decode(video=0)):
            check(i < MAX_FRAMES and not frame.is_corrupt and frame.pts is not None)
            check((frame.width,frame.height) == (track.width,track.height))
            check(frame.format.name in ("yuv420p","yuvj420p"))
            check(last is None or last < frame.pts)
            last = frame.pts
            plane = frame.planes[0]
            n = BAND_HEIGHT * plane.line_size
            strip = np.frombuffer(plane,np.uint8,n,(frame.height-BAND_HEIGHT)*plane.line_size)
            yield int(last), strip.reshape(BAND_HEIGHT,-1)[:,:frame.width].copy()
            total += 1
        check(total and (not track.frames or track.frames == total))


def band(pixels, style):
    _, height, bottom = style
    return pixels[BAND_HEIGHT-bottom:BAND_HEIGHT-bottom+height]


def choose(samples, readers, alternate=None):
    # Use only the timestamp glyphs. No comparison with incident dates,
    # filenames, camera locations, or smoke can affect the chosen font.
    plausible = [style for style, reader in readers.items()
                 if sum(reader.read(band(p,style)) is not None for _,p in samples) >= 2]
    if len(plausible) > 1:
        return None, None
    if plausible:
        return plausible[0], readers[plausible[0]]
    return choose(samples, alternate) if alternate else (None, None)


def sample_indices(n):
    return {round(i*(n-1)/10) for i in range(1,10)}


def proof(path, pixels):
    from PIL import Image, ImageOps
    image = ImageOps.expand(Image.fromarray(255-pixels),border=10,fill=255)
    data = BytesIO()
    image.resize((image.width*4,image.height*4)).save(data,format="PNG")
    raw = data.getvalue()
    check(not path.is_symlink())
    if not path.exists():
        publish(path,raw)
    check(path.read_bytes() == raw)
    return sha256(raw).hexdigest()


def measure(root, out, key, entry):
    mkv = (root / (key+".mkv")).exists()
    src = root / (key + (".mkv" if mkv else ".mp4"))
    check(not src.is_symlink() and 0 < src.stat().st_size == entry["size"] <= LIMIT)
    raw = src.read_bytes()
    check(sha256(raw).hexdigest() == entry["sha256"])
    dest = out / (key+".json")
    check(not dest.is_symlink())
    if dest.exists():
        saved = json.loads(dest.read_bytes())
        check(saved["source"] == entry["sha256"] and saved["group"] == entry["group"])
        check(digest(saved) == sha256(dest.read_bytes()).hexdigest())
        for name,pin in saved["checks"].items():
            check(Path(name).name == name and name.startswith(key+"-"))
            check(sha256((out / name).read_bytes()).hexdigest() == pin)
        return saved
    reads = strips(raw, mkv)
    start = list(islice(reads, 12))
    style, reader = choose(start, READERS, ALTERNATE)
    frames, checks = [], {}
    # The length of a VP9 stream may not be in its container metadata.
    # Retain no image data outside the camera clock cells.
    crops = []
    for i,(pts, pixels) in enumerate(chain(start,reads)):
        strip = band(pixels, style) if style else None
        match = reader.read(strip) if style else None
        frames.append([i, pts, *match] if match else [i, pts, None, None])
        crops.append(strip[:, match[1]:match[1]+22*style[0]].copy() if match else None)
    for i in sorted(sample_indices(len(frames))):
        if crops[i] is not None:
            name = f"{key}-{i}.png"
            checks[name] = proof(out / name, crops[i])
    body = dict(source=entry["sha256"], group=entry["group"], style=style,
                frames=frames, checks=checks, clock="display" if style else "unsupported",
                utc_offset=None, acceptance=False)
    freeze(dest,body)
    return body


def run(root, bank, out):
    private_folder(root)
    private_folder(out)
    plan = load(root / "selection.json", SELECTION)
    check(not any(plan[k] for k in ("acceptance","training","blind_score","field_evidence")))
    data = load(root / "originals.json", ORIGINALS)
    entries = data["records"]
    check(data["selection"] == SELECTION and entries.keys() == plan["clips"].keys())
    check(entries and all(e["group"] == plan["clips"][key] for key,e in entries.items()))
    index = {}
    with ProcessPoolExecutor(max_workers=4, initializer=prepare, initargs=(bank,root,entries)) as pool:
        jobs = {pool.submit(measure,root,out,k,row):k for k,row in entries.items()}
        for task in as_completed(jobs):
            key = jobs[task]
            item = task.result()
            frames = item["frames"]
            state = clock.intervals(frames)
            index[key] = dict(sha256=digest(item), total=len(frames), checks=len(item["checks"]), **state)
            print("clock", key[:12], len(frames), len(frames)-state["missing"], flush=True)
    manifest = dict(selection=SELECTION, records=index, acceptance=False, training=False, blind_score=False)
    check(digest(manifest) == CLOCKS, "Changed camera times or independent checkpoints")
    freeze(out / "index.json", manifest)


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    for arg in ("root","bank","out"):
        p.add_argument(arg,type=Path)
    a = p.parse_args()
    run(a.root, a.bank, a.out)
