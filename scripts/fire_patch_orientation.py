"""Acquire the independent fixed-camera orientation controls from GWFP v4."""
import argparse
from collections import Counter
import json
from pathlib import Path

from scripts.fire_feature_maps import digest, seal
from scripts.fire_prior_cues import require
from scripts import fire_patch_fog_source as source

CLIPS = "1c3a01a63f9c65316f3c31b7af4582ccbbdec89f6516726284f788a8eb4b851a"


def controls(folder):
    locations = {}
    catalog = source.fetch_catalog(folder / "gwfp4-central.bin", locations)
    copies = Counter(identity for _, identity in catalog)
    chosen = []
    for path, key in catalog:
        if (path.endswith(".mp4") and "/WildFires Videos/Stationary/No Flame/" in path
                and copies[key] == 1):
            # Q numbers here are local ordinals only. No timestamps or incident IDs are inferred.
            chosen.append(dict(filename=path, day="archive", part=len(chosen), camera="stationary",
                               size=key[0], crc=key[1]))
    require(len(chosen) == 6)
    base = folder / "补充无明火烟雾"
    clips = [source.acquire(base, row, locations) for row in chosen]
    require(digest(json.dumps(clips, separators=(",", ":"), sort_keys=True).encode()) == CLIPS)
    return seal(base / "clips.json", clips)


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("folder", type=Path)
    print(controls(cli.parse_args().folder))
