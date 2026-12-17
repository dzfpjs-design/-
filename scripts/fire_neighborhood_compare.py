"""Paired gains and losses from frozen picks. Does not read or rank imagery."""
import argparse
from collections import Counter
import json
from pathlib import Path

from scripts.fire_neighborhood_data import HOLDOUT
from scripts.fire_neighborhood_eval import aggregate


def compare(directory):
    rows = [json.loads((directory/f'{spec[0]}.review.json').read_text()) for spec in HOLDOUT]
    if aggregate(rows) != json.loads((directory/'totals.json').read_text()):
        raise ValueError('独立评估汇总与明细不一致')
    result = Counter()
    for spec, row in zip(HOLDOUT, rows):
        old, new = (row['picks'][k] for k in ('old', 'guarded'))
        if row['day'] != spec[0] or len(old) != len(new):
            raise ValueError('过境日或预算不匹配')
        for field in ('single', 'weak_clear'):
            reference = set(map(tuple, row['single_cells'][field]))
            for n in (5, 10, None):
                a, b = (set(map(tuple, queue[:n])) & reference for queue in (old, new))
                key = f'{field}_{n or "all"}'
                result[key+'_old'] += len(a)
                result[key+'_new'] += len(b)
                result[key+'_gained'] += len(b-a)
                result[key+'_lost'] += len(a-b)
                if n is None:
                    result[f'{spec[1]}_{field}_old'] += len(a)
                    result[f'{spec[1]}_{field}_new'] += len(b)
        delta = row['methods']['guarded']['combined'] - row['methods']['old']['combined']
        result['improved' if delta > 0 else 'worse' if delta < 0 else 'same'] += 1
    return dict(result)


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('directory', type=Path)
    args = parser.parse_args()
    print(json.dumps(compare(args.directory/'independent'), indent=2))
