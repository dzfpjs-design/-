"""Score the same published candidate settings in validation frames without reading COCO labels."""
from concurrent.futures import ProcessPoolExecutor
import os
from pathlib import Path
import sys

from scripts import fire_pyro25_predict as sweep
from scripts.fire_nemo_archive import INDEX, inventory
from scripts.fire_onset import read, require

IMAGES = '65225c63f3f218d0e5a106971dadfb492e29a6bfe1249f502daaf70cceb80e60'


def inputs(home):
    data = read(home/'validation.json', IMAGES)
    files = inventory(home)
    require(data['index'] == INDEX and [r['name'] for r in data['rows']] == sorted(files),
            'Unrecognized NEMO subset')
    return [(r['name'], r['sha']) for r in data['rows']]


def run(root, folder, workers):
    launch = sweep.source.seal(folder/'protocol.json', {**sweep.protocol(), 'images':IMAGES})
    items = inputs(folder)
    jobs = [(folder, folder/'passes'/f'{i:04d}.json', launch, items[i:i+8])
            for i in range(0, len(items), 8)]
    blocks = {}
    with ProcessPoolExecutor(workers, initializer=sweep.setup, initargs=(root,)) as pool:
        for job, pin in zip(jobs, pool.map(sweep.batch, jobs), strict=True):
            blocks[job[1].name] = pin
            print(len(blocks), len(jobs), flush=True)
    print(sweep.source.seal(folder/'predictions.json', dict(plan=launch, blocks=blocks)), flush=True)


if __name__ == '__main__':
    os.umask(0o077)
    run(Path(sys.argv[1]).resolve(), Path(sys.argv[2]).resolve(), int(sys.argv[3]))
