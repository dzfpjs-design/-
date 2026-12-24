"""Measure initial framing on pinned original and H.264 relay frames, across sampling offsets."""
from collections import Counter
from datetime import datetime, timedelta, timezone
from fractions import Fraction
from functools import lru_cache
from hashlib import sha256
import json
from pathlib import Path
import sys

import cv2
import numpy as np

from generic_agents import fire_backdrop, fire_fixed_edges, fire_visibility, fire_view_return, smoke_fixed_view
from generic_agents.fire_temporal import MAX_GAP
from scripts.fire_interval_replay import LOCKS, checked, source, offsets, save


def simulate(folder, rows, scale):
    base = datetime(2020, 1, 1, tzinfo=timezone.utc)
    clock = [v['pts'] for v in rows]
    seconds = [float(Fraction(scale)*(t-clock[0])) for t in clock]

    @lru_cache(100)
    def frame(i):
        raw = checked(folder/f'{i:06d}.jpg', rows[i]['jpeg'])
        image = cv2.imdecode(np.frombuffer(raw, np.uint8), cv2.IMREAD_COLOR)
        return raw, smoke_fixed_view.camera_view(None, image)

    runs = []
    for seq in offsets(clock, scale):
        prior, states = {}, []
        for i in seq:
            if seconds[i] - seconds[seq[0]] > 6:
                break
            raw, view = frame(i)
            now = base + timedelta(seconds=seconds[i])
            item = {}
            fire_visibility.inspect_frames([item], [(now, raw)])
            state, affected, wait = fire_backdrop.assess(
                [(now,raw)], [item], {(rows[i]['jpeg'],now):view}, prior, MAX_GAP)
            prior = dict(at=now.isoformat(), backdrop=state)
            if wait:
                prior['checking_since'] = wait.isoformat()
            status = 'changed' if affected else 'stable' if item.get('view_stable') else item.get('view_check','other')
            states.append([i, round(seconds[i]-seconds[seq[0]],6), status, rows[i]['primary'] >= .5])
        runs.append(states)
    return runs


def run(root, dest):
    ledger = {}
    for name, pin in LOCKS.items():
        for k, v in json.loads(checked(root/name, pin)).items():
            if k in ledger:
                raise ValueError('Repeated source')
            ledger[k] = v
    if set(ledger) != {f'{group}{n:02d}/{kind}' for group,size in (('pos',13),('neg',9))
                       for n in range(1,size+1) for kind in ('source','relay')}:
        raise ValueError('Different set of source clips')
    records = {}
    for key, pin in sorted(ledger.items()):
        name = key.split('/')[0]
        entry, _, pts = source(root.parent/'FIRESENSE',name)
        data = json.loads(checked(root/key/'result.json',pin))
        rows = data['rows']
        if (entry['sha256'] != data['key'] or [v['pts'] for v in rows] != pts or
                any(v['frame']!=i or not 0<=v['primary']<=1 for i,v in enumerate(rows))):
            raise ValueError('Different source or frame order')
        runs = simulate(root/key, rows, entry['time_base'])
        records[key] = runs
        changed = [next((t for _,t,s,_ in run if s=='changed'), None) for run in runs]
        print(key, len(runs), sorted(Counter(changed).items(),key=str), flush=True)
    files = [__file__,fire_backdrop.__file__,fire_visibility.__file__,smoke_fixed_view.__file__,
             fire_fixed_edges.__file__,fire_view_return.__file__,fire_backdrop.fire_area_guard.__file__]
    print(save(dest, dict(locks=LOCKS, code=[sha256(Path(f).read_bytes()).hexdigest() for f in files],
                          runs=records)))


if __name__ == '__main__':
    cv2.setNumThreads(1)
    run(Path(sys.argv[1]),Path(sys.argv[2]))
