"""Local, read-only comparison of first visible smoke and the last clear image."""
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import re
import sys

from scripts import fire_early_specialist as trial, fire_shift_packets as packets
from scripts.fire_cite_archive import check
from scripts.fire_opening_burden import weak
from scripts.fire_cite_review import spatial_evidence
from scripts.fire_shift_replay import LABELS
from scripts.fire_occurrence_source import digest, verified_json
from scripts.fire_tube_boxes import read

LOCAL = timezone(timedelta(hours=8))


def photo(raw, folder, ref, epoch):
    name = ref['sha256']+'.jpg'
    check(re.fullmatch('[0-9a-f]{64}\\.jpg', name), 'Invalid image identifier')
    path = folder/name
    check(not path.is_symlink(), 'Unexpected image link')
    original = read(raw, dict(file=ref['file'], sha=ref['sha256']))
    if not path.exists():
        with path.open('xb') as out:
            out.write(original)
    check(digest(path.read_bytes()) == ref['sha256'], 'Different original image')
    return dict(file='frames/'+name, time=datetime.fromtimestamp(epoch, LOCAL).strftime('%Y-%m-%d %H:%M:%S'))


def earlier_output(clock, times, selected, votes, proposals):
    """Expose pre-onset additions against the original temporal method, not error labels."""
    new = {}
    for method in ('assisted','full'):
        for i, p in zip(selected, proposals, strict=True):
            if times[i] >= clock['R']:
                break
            if votes[i]['temporal']['response']:
                return {}
            if method in new:
                continue
            top = p['boxes'][0] if p['boxes'] else None
            if (top and top[0]>=.5 and
                    (method=='full' or weak(votes[i]['yolo11n']['score'],votes[i]['temporal']['secondary']))):
                new[method]=(i,top[1])
    return new


def attach_early(raw, folder, tables, selected, index, plan, results, targets, dest):
    previous = spatial_evidence(raw, LABELS)
    for key, row in targets.items():
        rec, images, votes = tables[key]
        clock = rec['human']
        stamps = [it['epoch'] for it in rec['frames']]
        packet = verified_json(folder/(key+'.json'), index['views'][key])
        exposures = trial.validate(packet, key, plan, [images[i] for i in selected[key]])
        estimates = earlier_output(clock,stamps,selected[key],votes,exposures)
        row['earlier'] = {}
        for m,(i,box) in estimates.items():
            prior = previous.get(key,{}).get('L')
            t = stamps[i]
            refs = []
            if prior and t == clock['L']:
                check(prior['file']==images[i]['file'], 'Incorrect earlier photo')
                if prior['ref']:
                    refs = [prior['ref']]
            row['earlier'][m] = dict(photo=photo(raw,dest,images[i],t), box=box, refs=refs,
                                   seconds=clock['R']-t, at_last_clear=t==clock['L'],
                                   before_clear=t<clock['L'],
                                   replaced=results[key]['methods']['temporal']['observed_clean_R60']
                                            and not results[key]['methods'][m]['observed_clean_R60'])


def data(raw, base, pin, dest):
    report = verified_json(base/'早期对比/expert-summary.json', pin)
    spatial = verified_json(base/'烟羽位置/location-summary.json', trial.SPATIAL)
    labels = {r['key']:r for r in spatial['rows'] if r['first'] and r['retained']}
    check(not report['field_evidence'] and not report['acceptance'] and
          not report['training'] and len(labels)==109, 'Unexpected study')
    folder = dest/'frames'
    packets.private(folder)
    model = base/'早期对比'
    plan, tables, selected = trial.prepare(raw,base/'时序',model)
    index = verified_json(model/'expert-index.json', report['index'])
    check(index['plan']==plan, 'Early index mismatch')
    values = {}
    for key, label in labels.items():
        rec, images, _ = tables[key]
        result = report['results'][key]
        left, right = (rec['human'][k] for k in ('L','R'))
        check(label['time'] == right and left < right and
              set(result['first_boxes']) == set(trial.METHODS), 'Different onset')
        times = [f['epoch'] for f in rec['frames']]
        frames = [photo(raw, folder, images[times.index(t)], t) for t in (left,right)]
        arms = {}
        for m, (trigger, box) in result['first_boxes'].items():
            loc = result['methods'][m]
            check((trigger is None) == loc['missing_first'] and bool(trigger) == bool(box) and
                  bool(trigger) == loc['triggered'] and
                  loc['aligned'] == ((loc['iou'] or 0) >= .50), 'Mismatched evidence')
            arms[m] = dict(hit=trigger, box=box, iou=loc['iou'])
        values[key] = dict(camera=rec['camera'], gap=right-left, frames=frames,
                           methods=arms, refs=label['references'])
    attach_early(raw,model,tables,selected,index,plan,report['results'],values,folder)
    return sorted(values.values(), key=lambda item:(item['frames'][1]['time'], item['camera']))


def render(rows):
    # Neither filenames from the archive nor free-form values become markup.
    payload = json.dumps(rows, ensure_ascii=False, separators=(',',':'), allow_nan=False)
    text = Path(__file__).with_suffix('.html').read_text()
    check(text.count('__ROWS__')==1, 'Missing data block')
    return text.replace('__ROWS__', payload.replace('<',r'\u003c'))


def build(raw, base, pin):
    dest = base/'首烟复核'
    packets.private(dest)
    content = render(data(raw, base, pin, dest)).encode()
    path = dest/'首烟位置对照.html'
    check(not path.is_symlink(), 'Unexpected report link')
    if not path.exists():
        with path.open('xb') as out:
            out.write(content)
    check(path.read_bytes()==content, 'Refusing to replace a different review')
    print('view', digest(content))


if __name__ == '__main__':
    build(Path(sys.argv[1]), Path(sys.argv[2]), sys.argv[3])
