"""Post-selection analysis of the isolated recurring cell, never a blind evaluation."""
import argparse
from pathlib import Path

from generic_agents.fire_thermal import ThermalSample, assess_series
from scripts import fire_h09_recurring as study
from scripts import fire_h09_visibility as clouds
from scripts.fire_blind_infer import check, freeze
from scripts.fire_h09_context import margins
from scripts.fire_projectx_clock import read

PRODUCTS = {
    "202308291520": [
        "AHI-CMSK_v1r1_h09_s202308291520210_e202308291529404_c202308291537468.nc",
        "72974bb3f898a7a47cec1bc24a9a2527-38",
        316880255,
        "0 1 1915 3488 3503 3504 3529 3625 4582 4583 4599 4600 4630 4631",
        "e0b6a281bdabb58f984c781a88a8464f327889abc18ad9f25e88bf8d5f508afa"
    ],
    "202308291530": [
        "AHI-CMSK_v1r1_h09_s202308291530210_e202308291539404_c202308291548021.nc",
        "a56e7b8e8a255034e45aedaf6edbfb7e-38",
        316022762,
        "0 1 1934 3451 3475 3491 3516 3613 4570 4571 4587 4588 4618 4619",
        "fa0499da739fdf024966968dcdc5d123b8f2d9ca5896304c825d96747b716f3b"
    ],
    "202308291540": [
        "AHI-CMSK_v1r1_h09_s202308291540210_e202308291549404_c202308291557459.nc",
        "2d290641cafe45cc41fe2840274e84d2-38",
        317058891,
        "0 1 3491 3507 3532 3569 3628 3905 4585 4586 4602 4603 4633 4634",
        "9abd97df42fb7b4e59147505cac39d6a78f950c533d484828080326e68198f48"
    ]
}
KEY = "2023-08-29T1540"
XY = (3067, 4420)


def analyze(root, masks, download=False):
    src, process = study.source, study.process
    plan = src.manifest(root)
    sealed = study.prior.sealed(root, plan)[KEY]
    original = sealed["area"]
    pins = read(root / "segments.json", src.SOURCES)
    base, scans = process.read(root, KEY, pins)
    x, y = XY
    check(study.scan(base, scans, (x, x, y, y)) == [[x, y]])
    check(all(max(abs(x - a), abs(y - b)) > 1
              for a, b in original["primary"] + original["original"]))
    lat, lon, radius = src.data.prior.replay._geometry(base, x, y)
    samples = [
        ThermalSample(process.SAT, XY, stamps[y][0], stamps[y][1], lat, lon,
                      radius, grid, satellite_longitude=base.projection[0])
        for stamps, grid in scans.values()
    ]
    history = []
    for slot, sample, report in zip(src.slots(KEY), samples, assess_series(samples), strict=True):
        row = dict(x=x, y=y, slot=slot.isoformat(), b13_at=sample.observed13_at.isoformat(),
                   margins=margins(sample, report), **report)
        row["cloud"], = clouds.extract(masks, clouds.stamp(row), [row], download, products=PRODUCTS)
        history.append(row)
    points = [p for p in study.prior.filter_points(sealed, src.catalog(root)[KEY])
              if p["xy"] == XY and p["kind"] == 0 and p["confidence"] >= 30]
    check(len(points) == 2 and len({(p["platform"], p["at"]) for p in points}) == 1)
    return dict(history=history, same_pass=points, selected_by_earlier_expansion=[x, y] in original["extra"],
                passes_clear_sequence=clouds.watch(history), source_products=PRODUCTS,
                blind=False, acceptance=False, field_evidence=False)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("archive", type=Path)
    parser.add_argument("masks", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--download", action="store_true")
    args = parser.parse_args()
    print(freeze(args.output, analyze(args.archive, args.masks, args.download)))
