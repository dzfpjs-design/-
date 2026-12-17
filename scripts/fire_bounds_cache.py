"""Rebuild native-pixel patches in a private run, never touch the original scan."""

import argparse
from pathlib import Path

import torch
from scripts import fire_focus_crops as crops
from scripts.fire_focus_scan import PARTS, data
from scripts.fire_onset import lock, read, require


def rebuild(root, out, part, workers):
    require(1 <= workers <= 4 and part in PARTS, "Invalid worker count or part")
    original = root / "烟羽局部复核/locked" / part / "scan"
    folder = out / part / "scan"
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    ids = read(original / "index.json")
    for name in ["index", "plan", *ids]:
        require(name.isalnum(), "Unexpected scan key")
        lock(folder / (name + ".json"), read(original / (name + ".json")))
    plan = read(original / "plan.json")
    require(plan["part"] == part, "Wrong source")
    crops.build(root, out, part, workers)
    current = out / part / "crops/index.json"
    lock(
        out / part / "ready.json",
        dict(
            scan=data.file_sha(original / "index.json"),
            input=plan["source"],
            crops=data.file_sha(current),
            rows=len(read(current)),
        ),
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path)
    parser.add_argument("dest", type=Path)
    parser.add_argument("parts", nargs="+", choices=PARTS)
    parser.add_argument("--workers", type=int, default=3)
    args = parser.parse_args()
    torch.set_num_threads(1)
    for part in args.parts:
        rebuild(args.root, args.dest, part, args.workers)
        print(part, "ready", flush=True)


if __name__ == "__main__":
    main()
