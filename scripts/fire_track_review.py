"""Build the local paired-frame reader. No external service or workbench writes."""
import argparse
from collections import defaultdict
from datetime import datetime
from pathlib import Path
from urllib.parse import quote
from zoneinfo import ZoneInfo

from scripts.fire_onset import require, serialize
from scripts.fire_track_growth import tracks
from scripts.fire_track_score import load, match, select


def build(root):
    frames, detections, pairs = load(root)
    by_time = defaultdict(list)
    for pair in pairs:
        if pair['pool'] == 'concurrent':
            by_time[pair['a']['digest'], pair['b']['digest']].append(pair)
    result = []
    for keys, rows in by_time.items():
        source, target = (frames[k] for k in keys)
        dt = target['stamp']-source['stamp']
        require(0 < dt <= 240 and source['group'] == target['group'], 'Invalid clock')
        ids = [(p['a']['index'], p['b']['index']) for p in rows if p['same_plume']]
        require(len(ids) == len({a for a, _ in ids}) == len({b for _, b in ids}), 'Ambiguous column')
        letters = [{i: chr(65+n) for n, i in enumerate(indices)} for indices in zip(*ids)]
        require(bool(ids), 'No shared smoke')
        entry = dict(site=source['site'].upper(), sides=[], seconds=dt, methods={})
        for k, label in zip(keys, letters, strict=True):
            f = frames[k]
            t = datetime.fromtimestamp(f['stamp'], ZoneInfo("America/Los_Angeles"))
            entry['sides'].append(dict(url=quote(f['file']), time=t.strftime('%H:%M:%S'),
                                       marks=[dict(box=b, name=label.get(i, '·'))
                                              for i, b in enumerate(f['boxes'])]))
        for method, cutoff in (('top1', .5), ('dual', .5), ('tiled', .5), ('tiled', .2)):
            hits = [select(detections[k], method, cutoff) for k in keys]
            maps = [match(frames[k]['boxes'], h) for k, h in zip(keys, hits, strict=True)]
            left, right = ([obj['box'] for obj in row] for row in hits)
            strict = tracks(left, right, dt, False)
            expanded = tracks(left, right, dt, True)
            status = []
            for a, b in ids:
                x, y = maps[0].get(a), maps[1].get(b)
                missing = ('两帧均漏检' if x is None and y is None else
                           '前帧漏检' if x is None else '后帧漏检' if y is None else '')
                states = [missing or ('连续命中' if (x, y) in edges else '两帧命中，未关联')
                          for edges in (strict, expanded)]
                status.append([letters[0][a], *states])
            entry['methods'][method+str(cutoff)] = dict(
                results=[[dict(box=h['box'], found=i in m.values()) for i, h in enumerate(objects)]
                         for objects, m in zip(hits, maps, strict=True)], status=status)
        result.append(entry)
    require(len(result) == 6, 'Incomplete pair set')
    return sorted(result, key=lambda x: x['sides'][0]['time'])


def export(root):
    dataset = serialize(build(root)).decode().replace('<', r'\u003c')
    html = Path(__file__).with_suffix('.html').read_text(encoding='utf-8')
    out = root/'同机位烟羽跟踪复核.html'
    tmp = out.with_suffix('.partial')
    tmp.write_text(html.replace('/*INPUT*/null', dataset), encoding='utf-8')
    tmp.replace(out)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('root', type=Path)
    export(parser.parse_args().root)
