"""Read the original PyroNear candidate lists using the pinned detector environment."""
import argparse
from pathlib import Path
import os
from scripts import fire_native_windows as archive
from scripts.fire_canopy_policy import disjoint
from scripts.fire_onset import fingerprint


def export(root, dest):
    disjoint(root)
    seal = archive.clips.maps.seal
    files = {}
    for part in (*archive.DEV,*archive.EVENTS,*archive.DAYS):
        pin, rows = archive.source_rows(root,part)
        items = [{k:r[k] for k in ('group','digest','stamp','boxes')} for r in rows]
        files[part] = seal(dest/(part+'.json'),dict(part=part, input=pin, rows=items))
    return seal(dest/'index.json',dict(code=fingerprint(Path(__file__).read_bytes()),files=files))


if __name__ == '__main__':
    os.umask(0o077)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('root',type=Path)
    parser.add_argument('dest',type=Path)
    args = parser.parse_args()
    print(export(args.root.resolve(),args.dest))
