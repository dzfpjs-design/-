"""Fetch exactly the preceding week of same-slot HSD for the preselected panels."""
from datetime import datetime, timedelta
from pathlib import Path
import sys

from scripts import fire_tas_replay as tas, fire_tas_controls as controls
from scripts.fire_nsw_archive import directory
from scripts.fire_occurrence_source import digest, publish, verified_json

DAYS = tuple(range(1, 8))


def panels(root):
    return tuple(zip((root/'塔州极轨', root/'塔州同次'), controls.COHORTS, strict=True))


def history(slot):
    return [slot - timedelta(days=i) for i in DAYS
            if tas.handover(slot - timedelta(days=i)) == tas.handover(slot)]


def plan(root, dest):
    urls = {}
    for folder, pin in panels(root):
        for row in verified_json(folder/'plan.json', pin)['cases']:
            slot = datetime.fromisoformat(row['slot'])
            segment = tas.fire_hsd.segment_number(row['lat'], row['lon'])
            for before in history(slot):
                urls.update(tas.sources(before, segment))
    publish(dest/'days.json', dict(program=digest(Path(__file__).read_bytes()),
            sources=controls.COHORTS, days=DAYS, files=urls, acceptance=False, field_evidence=False))
    return urls


if __name__ == '__main__':
    parent, output = map(Path, sys.argv[1:3])
    urls = plan(parent, directory(output))
    print('planned', len(urls), digest((output/'days.json').read_bytes()), flush=True)
    scans = directory(output/'scans')
    proof = tas.backup.acquire(scans, urls)
    items = tas.checked(scans, urls, proof)
    print('checked', proof, 'missing', sum(not v for v in items.values()))
