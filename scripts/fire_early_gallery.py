"""Private read-only inspection of the open archive only. No general file or API access."""
import argparse
import base64
import json
from pathlib import Path

from scripts import fire_cross_scale_review as comparison
from scripts.fire_feature_maps import checked, digest, store
from scripts.fire_onset import require

RESULT = "a5535b59f6a253f32ef07131645bef3a00d0bfbcbccf12a065c0f3fe71942f5f"
METHODS = ("joint", "strong", "near", "supplement", "primary")


def build(root, out):
    archive, _, _, _ = comparison.trial.area.load(root)
    report = comparison.first.read(out/"joint.json", RESULT)
    locations = comparison.first.read(out/"joint-locations.json", report["locations"])
    require(locations["source"] == comparison.SCORE and report["code"] == locations["code"] ==
            digest(Path(comparison.__file__).read_bytes()), "Unexpected score")
    groups = []
    keys = set()
    for group, rows in sorted(report["groups"].items()):
        day = group[:8]
        require(day.isdigit() and len(day)==8, "Invalid day")
        images = []
        for entry in sorted(rows, key=lambda r:r["second"]):
            key = entry["key"]
            record = archive[key]
            path = (root/record["file"]).resolve()
            require(record["group"] == group and key not in keys and 0 <= entry["second"] <= 60
                    and path.is_relative_to(root.resolve()), "Mismatched photo")
            photo = checked(path, key)
            require(photo.startswith(b"\xff\xd8\xff"), "Unexpected image format")
            keys.add(key)
            methods = {}
            for name in METHODS:
                items = locations["predictions"]["archive"][key][name]
                labels = record["boxes"]
                hit = comparison.trial.track.match(labels, items)
                require(bool(hit) == entry["hits"][name], "Detached decision")
                methods[name] = dict(boxes=[p["box"] for p in items], matched=sorted(hit))
            images.append(dict(second=entry["second"], truth=record["boxes"], methods=methods,
                               image=base64.b64encode(photo).decode("ascii")))
        groups.append(dict(day=f"{day[:4]}.{day[4:6]}.{day[6:]}", photos=images))
    require(len(groups)==28 and len(keys)==49, "Incomplete early archive")
    for name in METHODS:
        total = sum(any(p["methods"][name]["matched"] for p in g["photos"]) for g in groups)
        require(total == report["early"]["60"][name]["hit_groups"], "Incorrect group count")
    template = Path(__file__).with_suffix(".html").read_text()
    require(template.count("/*ARCHIVE*/")==1, "Unexpected template")
    payload = json.dumps(groups, separators=(",", ":")).replace("<", r"\u003c")
    return store(out/"早期烟羽复核.html", template.replace("/*ARCHIVE*/",payload).encode())


if __name__ == "__main__":
    cli = argparse.ArgumentParser()
    cli.add_argument("root", type=Path)
    cli.add_argument("out", type=Path)
    args = cli.parse_args()
    print(build(args.root, args.out))
