"""Replay pinned scores on opened French stills. No feedback, model selection or site access."""
from collections import Counter, OrderedDict
from datetime import datetime, timezone
import json
from pathlib import Path
import sys
from threading import Lock

import cv2

from generic_agents import fire_rapid_review as rapid, fire_watch_coverage as coverage
from generic_agents.fire_inference_worker import _score
from generic_agents.smoke_detector import SmokeDetector, _decode
from generic_agents.smoke_fixed_view import CameraView, landmarks, same_background
from scripts import fire_cite_france as cite, fire_french_opening as source, fire_skyline_replay as sky
from scripts.fire_occurrence_source import digest, publish
from scripts.fire_shift_match import estimate, prepare
from scripts.fire_stream_gaps import load, match, require
from scripts.fire_watch_alignment import stationary
from scripts.fire_watch_timed import OFFLINE, private
from scripts.fire_watch_unseen_pairs import PAIR_RULE


def point_in(box, marks):
    """Retrospective only. Never use a later mark as a label on an earlier photo."""
    if not box:
        return False
    x, y, u, v = box
    return any(a <= (x+u)/2 <= c and b <= (y+v)/2 <= d for a,b,c,d in marks)


def boundary(rows, ref):
    left, right = ref['left'], ref['right']
    a, = [r for r in rows if r['stamp']==left]
    b, = [r for r in rows if r['stamp']==right]
    require(0 < right-left <= 60 and b['index']==a['index']+1)
    early = any(r['alarm'] for r in rows if r['stamp']<=left)
    found = next((r['stamp'] for r in rows if right <= r['stamp'] <= left+60
                  and r['alarm'] and r['iou']>=.5), None)
    return dict(short=right-left<=2, matched=b['fast'], early=early, left_alarm=a['alarm'],
                early_center_in_later_mark=bool(a['alarm'] and point_in(a['box'],b['marks'])),
                early_later_iou=match(a['box'],b['marks']) if a['alarm'] else None,
                primary=b['alarm'] and b['iou']>=.5, secondary=b['aux'] and b['aux_iou']>=.5,
                seconds_from_left=found-left if found is not None else None,
                timely=found is not None and not early)


def replay(item, records, images, predictions, index):
    detector = SmokeDetector.__new__(SmokeDetector)
    detector._history, detector._lock = OrderedDict(), Lock()
    rows, previous = [], None
    for j,(frame, record) in enumerate(zip(item['frames'],records,strict=True)):
        stamp, sha = frame['stamp'], frame['sha256']
        raw = sky.read(images/frame['file'],sha)
        require(sha==record['image'] and stamp==record['stamp'])
        packet = load(predictions/(sha+'.json'),index['ids'][sha])
        require(packet['key']==sha and packet['plan']==index['plan'])
        s = packet['row']
        gap = stamp-rows[-1]['stamp'] if rows else None
        require(gap is None or gap>0)
        if gap is None or gap>2:
            window = dict(segment=item['key']+'-'+str(j),batch=0)
        window['batch'] += 1
        detector.primary = lambda img, score=s: (score['primary'], score['box'])
        detector.secondary = lambda img, score=s: (score['secondary'], score['secondary_box'])
        result, = _score(detector,[(datetime.fromtimestamp(stamp,timezone.utc),raw)],
                         dict(scope_id='offline',source_id=item['key'],view_id='fixed',
                              threshold=.5,_segment=window))
        require(not result.get('comparison_failed') and result['secondary_score']==s['secondary']
                and result['alarm']==record['alarm']==(s['primary']>=.5))
        window['history'] = json.loads(json.dumps(result.pop('_next_window')))
        detail = (result['visibility']=='detail' and not result.get('view_changed')
                  and not result.get('signal_missing') and result.get('view_stable') is not False
                  and result.get('observation_issue') not in ('stale','frozen','auxiliary_unavailable'))
        stable = coverage._state(result)==coverage._CLEAR
        image = _decode(raw)
        view = CameraView(None,**landmarks(image),details=())
        gray = cv2.cvtColor(image,cv2.COLOR_BGR2GRAY)
        pair = gap is not None and gap<=2
        fast = bool(pair and detail and rows[-1]['detail'] and same_background(view,previous[0])
                    and estimate(prepare(image),prepare(previous[1])) is not None
                    and stationary(previous[2],gray)[0])
        rows.append(dict(index=j, stamp=stamp, sha=sha, alarm=result['alarm'], box=s['box'],
                         aux=s['secondary']>=.5, aux_box=s['secondary_box'], detail=detail, stable=stable,
                         pair=pair, continuous=pair and rows[-1]['stable'] and stable, fast=fast))
        previous = (view,image,gray)
    return rows


def main(images, panel, predictions, prior, out):
    cv2.setNumThreads(1)
    private(out)
    require(digest(Path(__file__).with_name('fire_watch_alignment.py').read_bytes())==PAIR_RULE)
    items = source.read(images,'inputs',source.INPUTS)
    index = load(predictions/'index.json',sky.PINS['双模型'])
    plan = load(predictions/'plan.json',index['plan'])
    require((plan['primary'],plan['secondary'])==rapid.PINS and not plan['acceptance']
            and not plan['field_evidence'])
    history = load(prior,sky.HISTORY)['groups']
    results = {v['key']:replay(v,history[v['key']],images,predictions,index) for v in items}
    # Only now open the human boundaries and the independent box file.
    labels = source.labels(images)
    panels = cite.align(cite.manual(panel),items)
    total, packets = Counter(), {}
    for key,rows in results.items():
        manual, times = panels[key]
        marks = labels[key]['frames']
        ref = cite.classify(manual,times,set(marks))
        for row in rows:
            _, boxes, sha = marks[row['stamp']]
            require(row['sha']==sha)
            row.update(marks=boxes, iou=match(row['box'],boxes), aux_iou=match(row['aux_box'],boxes))
            total.update(dict(photos=1,pairs=row['pair'],continuous=row['continuous'],fast=row['fast']))
            if ref['kind']=='no_visible_smoke' and row['stamp'] in times:
                label = 'conflict' if boxes else 'unmarked'
                total[label] += 1
                total[label+'_alarm'] += int(row['alarm'])
        packet = dict(reference=ref,frames=rows)
        if ref['kind']=='primary':
            require(manual['confidence']=='high')
            packet['timing'] = finding = boundary(rows,ref)
            total['groups'] += 1
            total.update({k:int(v) for k,v in finding.items() if isinstance(v,bool)})
        packets[key] = packet
    report = dict(summary=total, records=packets, models=rapid.PINS, images=source.INPUTS,
                  labels=source.LABELS, manual=cite.ZIP, scores=sky.PINS['双模型'],
                  history=sky.HISTORY, rule=PAIR_RULE, **OFFLINE)
    publish(out/'onset.json',report)
    print(json.dumps(total,sort_keys=True))


if __name__=='__main__':
    main(*map(Path,sys.argv[1:]))
