"""Public southern California replays, never a held-out sample or field signal.

The three camera series are historical case studies already opened in fire_origin.
No blind manifests, reviewer files, app database or alert endpoints are accessed.
"""
import argparse
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from hashlib import sha256
import json
import os
from pathlib import Path
import re
from tempfile import NamedTemporaryFile
from urllib.request import urlopen
from xml.etree import ElementTree

from scripts import fire_blind_infer as replay

UTC = timezone.utc
CAMERAS = {
    "20250107_PalisadesFire_69bravo-e-mobo-c": (
        1736274241, 80, "e3610961a76beccf0285086f2c85bf91fecec8e2e58af10868e2bbf6692d2ca0",
        "bd1e153dc1974eeeb1de2e54e2bd8ed7e17abeab9baeec426afc8012a637ccda"),
    "20250107_PalisadesFire_dwpgm-s-mobo-c": (
        1736274332, 81, "5cb1def286622a188c35be1e3aceeb9869106aef7e34d31c3a00bcfb8b9d317f",
        "c4d98922e0fca48207aa343e4164950ca52552b96b63e3c0f0c6ff0bd5455d6a"),
    "20250107_EatonFire_wilson-s-mobo-c": (
        1736303279, 80, "b41631bdb347f819b109dfdc43690c286eb4b2580d0322c792306c5bb574a1fe",
        "be9fb4731ab9a6a35bbb5bad01b750235f369549a29642cdfb12df308cd567f8"),
}
HOURS = ("007/17", "007/18", "007/19", "008/01", "008/02", "008/03")
GOES = "https://noaa-goes18.s3.amazonaws.com/"
PRODUCT = r"OR_ABI-L2-FDCC-M6_G18_s(\d{14})_e(\d{14})_c(\d{14})\.nc"
CATALOG = "https://cdn.hpwren.ucsd.edu/HPWREN-FIgLib-Data/"
ASOS = "https://mesonet.agron.iastate.edu/cgi-bin/request/asos.py?station=SMO&station=EMT&station=BUR&data=relh&data=sknt&data=drct&data=gust&data=vsby&year1=2025&month1=1&day1=7&year2=2025&month2=1&day2=9&tz=Etc%2FUTC&format=onlycomma&latlon=yes&elev=yes&missing=M&trace=T&direct=no&report_type=1&report_type=2"
GOES_PIN = "9c66a4ac8a19753c13faf4758dcd133e4faf7431efb25d81415e52a865d618be"
ASOS_PIN = "0ffba80b07fa2fa933ba2e7423310e315b037ede1a4b6511bf670df28e31c51c"


def require(ok, reason):
    if not ok:
        raise ValueError(reason)


def read(file, limit=2_000_000, pin=None):
    require(file.is_file() and not file.is_symlink() and 0 < file.stat().st_size <= limit,
            "Missing or invalid file " + file.name)
    data = file.read_bytes()
    require(not pin or sha256(data).hexdigest() == pin, "Archive changed " + file.name)
    return data


def fingerprints(folder, names, pin):
    hashes = [sha256(read(folder / name)).hexdigest() for name in names]
    manifest = "".join(f"{n} {h}\n" for n, h in zip(names, hashes, strict=True))
    require(sha256(manifest.encode()).hexdigest() == pin, "Sequence changed " + folder.name)
    return tuple(hashes)


def camera_index(folder):
    onset, count, pin, _ = CAMERAS[folder.name]
    index = read(folder / "index.html", pin=pin)
    files = sorted(set(re.findall(rb"\d{10}_[+-]\d{5}\.jpg", index)))
    require(len(files) == count and all(int(f[:10])-int(f[11:17]) == onset for f in files),
            "Camera index disagrees with the original clock")
    return [f.decode("ascii") for f in files]


def camera(folder):
    files = camera_index(folder)
    hashes = fingerprints(folder, files, CAMERAS[folder.name][3])
    key = sha256(folder.name.encode()).hexdigest()[:32]
    return replay.Sequence(key, tuple(int(f[:10]) for f in files), hashes, folder, tuple(files))


def product_times(name):
    match = re.fullmatch(PRODUCT, name)
    require(match, "Unexpected GOES product")
    start, end, created = [datetime.strptime(t, "%Y%j%H%M%S%f").replace(tzinfo=UTC)
                           for t in match.groups()]
    require(start < end <= created, "Bad product chronology")
    return start, end, created


def satellite_index(archive, hour):
    prefix = "ABI-L2-FDCC/2025/" + hour + "/"
    raw = read(archive / "list" / (hour.replace("/", "-") + ".xml"), 65_536)
    root = ElementTree.fromstring(raw)
    require(root.findtext("{*}IsTruncated") == "false" and root.findtext("{*}Prefix") == prefix,
            "Truncated or wrong product listing")
    names = []
    for item in root.findall("{*}Contents"):
        key = item.findtext("{*}Key")
        require(key.startswith(prefix), "Unexpected object prefix")
        name = key[len(prefix):]
        start = product_times(name)[0]
        require(start.strftime("%Y/%j/%H") == "2025/" + hour, "Wrong satellite hour")
        names.append(name)
    require(sorted(product_times(n)[0].minute for n in names) == list(range(1, 60, 5)),
            "Missing or repeated scan")
    return sorted(names)


def verify(archive):
    require(not archive.is_symlink(), "Unexpected input directory")
    read(archive / "asos.csv", pin=ASOS_PIN)
    names = [name for h in HOURS for name in satellite_index(archive, h)]
    fingerprints(archive / "goes", names, GOES_PIN)
    return names, {k: camera(archive / k) for k in CAMERAS}


def fetch(url, dest):
    if dest.exists():
        read(dest)
        return
    dest.parent.mkdir(parents=True, exist_ok=True)
    with urlopen(url, timeout=40) as reply:
        raw = reply.read(2_000_001)
    require(0 < len(raw) <= 2_000_000, "Unexpected response size")
    with NamedTemporaryFile(dir=dest.parent) as f:
        f.write(raw)
        f.flush()
        os.fsync(f.fileno())
        os.link(f.name, dest)


def acquire(archive):
    # Only pinned public origins. Source file names are validated before use.
    todo = [(ASOS, archive / "asos.csv")]
    for h in HOURS:
        prefix = "ABI-L2-FDCC/2025/" + h + "/"
        fetch(GOES + "?list-type=2&prefix=" + prefix, archive / "list" / (h.replace("/", "-")+".xml"))
        todo.extend((GOES + prefix + n, archive / "goes" / n) for n in satellite_index(archive, h))
    for group in CAMERAS:
        url, folder = CATALOG + group + "/", archive / group
        fetch(url + "index.html", folder / "index.html")
        todo.extend((url + f.replace("+", "%2B"), folder / f) for f in camera_index(folder))
    with ThreadPoolExecutor(max_workers=4) as pool:
        list(pool.map(lambda pair: fetch(*pair), todo))
    verify(archive)


def score(root, folder):
    _, cameras = verify(folder / "archive")
    recipe = replay.recipe(False)
    plan = dict(research=True, field_evidence=False, blind=False, recipe=recipe,
                views={g: s.identity() for g, s in cameras.items()})
    binding = replay.freeze(folder / "input.json", plan)
    initialized = False
    outputs = {}
    for group, seq in cameras.items():
        target = folder / (group + ".json")
        if not target.exists():
            if not initialized:
                replay.init(root)
                initialized = True
            rows = replay.predict(seq)
            replay.freeze(target, dict(binding=binding, view=seq.key, rows=rows))
        doc = json.loads(read(target))
        require(doc["binding"] == binding and doc["view"] == seq.key
                and [(a["epoch"], a["sha256"]) for a in doc["rows"]]
                == list(zip(seq.epochs, seq.hashes, strict=True)), "Wrong inference checkpoint")
        outputs[group] = sha256(target.read_bytes()).hexdigest()
        print(group, len(doc["rows"]), outputs[group], flush=True)
    replay.freeze(folder / "scores.json", dict(binding=binding, outputs=outputs))


if __name__ == "__main__":
    os.umask(0o077)
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("folder", type=Path)
    cmd = cli.add_mutually_exclusive_group(required=True)
    cmd.add_argument("--download", action="store_true")
    cmd.add_argument("--models", type=Path)
    args = cli.parse_args()
    path = args.folder.resolve()
    if args.download:
        acquire(path / "archive")
    else:
        score(args.models, path)
