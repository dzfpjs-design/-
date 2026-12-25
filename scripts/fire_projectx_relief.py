"""Inspect possible obstructions along candidate sight lines, without opening a camera image."""
from pathlib import Path
import argparse

from scripts import fire_camera_relief as terrain
from scripts.fire_blind_infer import check, freeze
from scripts.fire_projectx_followup import load
from scripts.fire_projectx_followup_views import PLAN

TILES = "7fe9528a96dca0d0ae898f9bb5be88d86a7c147a931168b3ddde618cf6dd06d1"
STATIONS = "b6b8b7550ea029dbafad08100c2dad7c87ed7e1f28bb6fc92af40c59d54e3709"
DISPLAY = "0cd57934ac9291893c9410fa41cd99b7ae504465ad033c1fc662971c89b1b113"


class Nevada(terrain.Surface):
    latitudes = (39, 42)

    def manifest(self, root):
        return load(root / "tiles.json", TILES)


EXTRA = "11d06c4c19e7fbcf4254016e984bf8936624e6fd544a41afad118705335f0981"


class Border(Nevada):
    def manifest(self, root):
        return load(root / "extra.json", EXTRA)


def candidates(rows, displays, clips):
    """Only use exact, unique location matches. Multiple devices may share one point."""
    registry = {r["clip"]: r for r in rows}
    labels = {s["clip"]: s for s in displays}
    check(len(registry) == len(rows) and len(labels) == len(displays)
          and registry.keys() == labels.keys() and clips.keys() <= labels.keys())
    for key, window in clips.items():
        row, label = registry[key], labels[key]
        check(row["group"] == label["group"] == window["group"]
              and label["source"] == window["source"] and not row["confirmed_identity"])
        name = label["display_alias"].lower()
        if row["title_alias"]:
            # One historical title spells McClellan without the terminal d on screen.
            check(row["title_alias"].replace("_", "") == name
                  or (row["title_alias"], name) == ("mcclellan", "mcclelland"))
            refs = [row]
        else:
            check(name and name in ("peavine", "jacks"))
            refs = [item for item in rows if item["title_alias"] == name]
        points = {tuple(r["station_yx"]) for r in refs if r.get("station_yx")}
        check(len(points) == 1 and all(r.get("station_yx") for r in refs),
              "Ambiguous historical station")
        sources = {entry["attributes"]["Location"] for r in refs for entry in r["public_records"]}
        check(sources)
        yield key, row, next(iter(points)), len(sources)


def run(base, tiles, output, supplement=None):
    from pyproj import Geod
    earth = Geod(ellps="WGS84")
    if supplement:
        from scripts.fire_projectx_supplement import PLAN as extra_plan
        surface, pin, cells = Border(tiles), extra_plan, EXTRA
        clips = load(supplement, pin)["clips"]
    else:
        surface, pin, cells = Nevada(tiles), PLAN, TILES
        clips = load(base / "独立判读/plan.json", pin)["clips"]
    registry = load(base / "机位/内华达/directions.json", STATIONS)["rows"]
    labels = load(base / "分组核查.json", DISPLAY)["clips"]
    results = {}
    for key, row, yx, count in candidates(registry, labels, clips):
        p, q = yx[::-1], row["registration_yx"][::-1]
        az, _, meters = earth.inv(*p, *q)
        relief = terrain.evaluate(earth, surface, p, q, None, row.get("km", meters / 1000))
        results[key] = dict(group=row["group"], incident=row["incident"],
                            azimuth_to_registry=round(az % 360, 2), station_names=count,
                            alias_only=not row["title_alias"], historical_view=None,
                            visible_smoke=None, relief=relief)
    check(surface.used == surface.pins.keys())
    return freeze(output, dict(plan=pin, stations=STATIONS, display=DISPLAY, cells=cells,
                               results=results, **terrain.OFFLINE))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for argument in ("base", "tiles", "output"):
        parser.add_argument(argument, type=Path)
    parser.add_argument("--supplement", type=Path)
    print(run(**vars(parser.parse_args())))
