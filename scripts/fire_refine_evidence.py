"""Offline evidence shown next to a decision. Never an input to the model or an alarm."""

from concurrent.futures import ThreadPoolExecutor
from hashlib import sha256
from pathlib import Path

import cv2
import numpy as np

from scripts.fire_feature_maps import checked, seal, store
from scripts.fire_refine_crops import pixels
from scripts.fire_refine_data import read, require
from scripts.fire_site_review import photo

METEO = "c1bd30b59a975ff1f4f1a021bdf78a7cfbb286dcfa1237e8e15c09a9e790cd85"


def conditions(source, reading):
    if reading is None:
        return None
    require(all(source[k] == reading[k] for k in ("digest", "stamp", "group")))
    air = reading["weather"]
    if not air:
        return None
    require(0 <= air["wind_age"] <= 5 and 0 <= air["humidity_age"] <= 20)
    require(0 <= air["wind_m_s"] <= 150 and 0 <= air["humidity_pct"] <= 100)
    return {k: air[k] for k in ("wind_m_s", "humidity_pct", "wind_age", "humidity_age")}


def picture(out, pair):
    folder, entry = pair
    width, height = entry["size"]
    require(width > 0 and height > 0 and width * height <= 16_000_000)
    source = folder / (entry["packet"] + ".rgb")
    dst = Path("frames") / (entry["packet"] + ".png")
    saved = out / dst
    # Decoded buffers are temporary. A retained PNG must still match the
    # original full-resolution RGB digest, including channel order.
    raw = None
    if source.exists() or source.is_symlink():
        raw = checked(source, entry["rgb"])
        require(len(raw) == width * height * 3)
    if saved.exists():
        blob = saved.read_bytes()
    else:
        require(raw is not None)
        rgb = np.frombuffer(raw, dtype=np.uint8).reshape(height, width, 3)
        bgr = cv2.cvtColor(rgb, cv2.COLOR_RGB2BGR)
        ok, encoded = cv2.imencode(".png", bgr, [cv2.IMWRITE_PNG_COMPRESSION, 2])
        require(ok)
        blob = encoded.tobytes()
    require(blob.startswith(b"\x89PNG\r\n\x1a\n"))
    restored = cv2.imdecode(np.frombuffer(blob, np.uint8), cv2.IMREAD_UNCHANGED)
    require(
        restored is not None
        and restored.shape == (height, width, 3)
        and restored.dtype == np.uint8
    )
    rgb = cv2.cvtColor(restored, cv2.COLOR_BGR2RGB)
    require(sha256(rgb).hexdigest() == entry["rgb"])
    return dst.as_posix(), store(saved, blob)


def evidence(root, out, groups, rows):
    cv2.setNumThreads(1)
    needed = {p for r in rows for p in (r["current"], r["past"]) if p}
    needed.update(
        point["photo"]
        for r in rows
        for v in r["choices"].values()
        for point in v["trail"]
    )
    weather = read(out, "weather", METEO)
    require(weather["frames"] == len(weather["rows"]) == len(groups["timeline"][1]))
    media = {}
    for name in ("timeline", "days"):
        folder, entries = groups[name]
        native, frames = pixels(out, name, entries)
        for i, entry in enumerate(entries):
            match = weather["rows"][i] if name == "timeline" else None
            air = conditions(entry, match)
            src = photo(root, out, folder, entry)
            if src in needed:
                require(src not in media)
                media[src] = (native, frames[i], air, entry["stamp"])
    require(set(media) == needed)

    def convert(key):
        folder, frame, air, stamp = media[key]
        full, digest = picture(out, (folder, frame))
        return dict(full=full, digest=digest, air=air, stamp=stamp)

    keys = sorted(needed)
    with ThreadPoolExecutor(max_workers=6) as pool:
        views = dict(zip(keys, pool.map(convert, keys), strict=True))
    seal(out / "evidence.json", dict(weather=METEO, frames=views))
    return views
