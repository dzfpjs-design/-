"""Join labels only to a complete frozen Sage forecast. Intended for offline research."""
import argparse
from hashlib import sha256
import json
import os
from pathlib import Path

import numpy as np

from scripts.fire_sage import PIN, THRESHOLD, box, check, evaluate_inputs, fingerprint, save


LABELS = '94e3b5a8b510ae61634e03507f6320dabebd8f5296727a3b277e61a9ccc0a6cc'


def verify(row, now, before):
    dt = now['stamp']-before['stamp'] if before else None
    timing = 'missing' if dt is None else 'exact' if dt == 60 else 'approximate'
    check(row['dt'] == dt and row['timing'] == timing and row['key'] == now['digest']
          and row['previous'] == (before['digest'] if before else None)
          and all(row[k] == now[k] for k in ('site','group','stamp')), 'Image pair mismatch')
    if dt is None:
        check(row['response'] is None and not row['regions'] and row.get('scores') is None
              and row['peak'] is None and row['best'] is None, 'Unpaired response')
        return
    scores = np.asarray(row['scores'], dtype=np.float32)
    check(scores.shape == (45,) and ((0 <= scores) & (scores <= 1)).all(), 'Bad scores')
    regions = [box(i) for i in np.flatnonzero(scores > THRESHOLD)]
    check(row['response'] is bool(regions) and row['regions'] == regions
          and row['peak'] == float(scores.max())
          and row['best'] == (box(scores.argmax()) if regions else None), 'Tile decision mismatch')


def contains_center(regions, gt):
    if not gt:
        return False
    x1,y1,x2,y2 = gt
    return any(l <= (x1+x2)/2 <= r and t <= (y1+y2)/2 <= b for l,t,r,b in regions)


def summary(rows):
    def count(key, subset):
        return len({r[key] for r in subset})
    valid = [r for r in rows if r['response'] is not None]
    alarms = [r for r in valid if r['response']]
    located = [r for r in alarms if r['center']]
    return dict(frames=len(rows), eligible=len(valid), responses=len(alarms), centers=len(located),
                views=count('group',rows), valid_views=count('group',valid),
                responding_views=count('group',alarms), centered_views=count('group',located),
                days=count('day',rows), valid_days=count('day',valid), responding_days=count('day',alarms),
                centered_days=count('day',located))


def score(output, inputs, mode):
    frozen = json.loads((output/(mode+'.forecast.json')).read_bytes())
    rows = frozen['outputs']
    check(fingerprint(rows) == frozen['checksum'], 'Forecast checksum mismatch')
    digest,pairs = evaluate_inputs(inputs,mode)
    expected = dict(model=PIN,cutoff=THRESHOLD,nominal=60,exploratory=[48,72],
                    input_digest=digest,mode=mode,targets=len(pairs))
    check(frozen['plan'] == expected == json.loads((output/(mode+'.plan.json')).read_bytes()),
          'Plan mismatch')
    for item,(now,before) in zip(rows,pairs,strict=True):
        verify(item,now,before)
    raw = inputs.read_bytes()
    check(sha256(raw).hexdigest()==digest,'Changed inputs')
    records = json.loads(raw)
    if mode == 'france50':
        labels = (inputs.parent/'labels.json').read_bytes()
        check(sha256(labels).hexdigest() == LABELS, 'Label mismatch')
        for row,label in zip(records,json.loads(labels),strict=True):
            check(row['digest']==label['digest'],'Label order')
            if row['target']:
                check(len(label['boxes'])==1,'Unexpected French region count')
                row.update(box=label['boxes'][0],box_status='annotated',
                           event=row['group'][-10:])
    index = {(r['group'],r['stamp']):r for r in records}
    joined = []
    for item in rows:
        ref = index[(item['group'],item['stamp'])]
        status = ref['box_status']
        match = status=='annotated' and contains_center(item['regions'],ref['box'])
        joined.append(dict(key=item['key'],group=item['group'],day=ref['event'],stamp=item['stamp'],
                           t=ref.get('t'),dt=item['dt'],timing=item['timing'],response=item['response'],
                           status=status,center=match))
    cases = {'positive':[r for r in joined if r['status']=='annotated']}
    if mode != 'france50':
        cases.update(first=[r for r in cases['positive'] if 0 <= r['t'] <= 60],
                     pre=[r for r in joined if r['status']=='pre_onset'],
                     unknown=[r for r in joined if r['status'] not in ('annotated','pre_onset')])
        check(all(r['t']>=0 for r in cases['positive']) and all(r['t']<0 for r in cases['pre']),
              'Onset definition')
    result = {k:dict(all=summary(v),exact=summary([r for r in v if r['dt']==60]))
              for k,v in cases.items()}
    save(output/(mode+'.score.json'),dict(forecast=frozen['checksum'],summary=result,
                                         labels=LABELS if mode=='france50' else digest,
                                         details=joined),True)
    for k,value in result.items():
        print(mode,k,*[[a['frames'],a['eligible'],a['responses'],a['centers'],a['views'],
                        a['responding_views'],a['centered_views'],a['days'],a['responding_days'],
                        a['centered_days']] for a in value.values()])


if __name__=='__main__':
    os.umask(0o077)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('output',type=Path)
    parser.add_argument('inputs',type=Path)
    parser.add_argument('mode',choices=['first','window','france50'])
    score(**vars(parser.parse_args()))
