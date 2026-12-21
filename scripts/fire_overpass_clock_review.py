"""Recheck the frozen choices against the same primary and repeated-heat rules."""
from collections import Counter
from pathlib import Path
import sys

from scripts import fire_overpass_clock as clock
from scripts.fire_nsw_archive import require
from scripts.fire_occurrence_source import digest, publish, verified_json

study = clock.study


def score(frame, before, polar, pixel):
    """Unknown persistence stays distinct from a negative repeated-heat test."""
    if not frame or not study.aligned(polar,frame) or not study.eligible(frame):
        return dict(eligible=False, paired=False, primary=None, repeat=None)
    require(frame['pixel'] == pixel, 'Moved pixel')
    paired = bool(before and study.eligible(before) and before['pixel']==pixel
                  and before['daylight']==frame['daylight'] and all(
                      540 <= (clock.parse(frame[k])-clock.parse(before[k])).total_seconds() <= 660
                      for k in clock.CLOCKS))
    verdict = study.screen(frame, before if paired else {})
    return dict(eligible=True, paired=paired, primary=verdict['primary'],
                repeat=verdict['repeat'] if paired or verdict['primary'] else None)


def lookback(folder, pins, plan):
    if plan['extra'] is None:
        return {}
    time = clock.parse(plan['extra'])
    require(time == clock.parse(plan['slot'])-2*clock.STEP, 'Wrong predecessor')
    point = clock.fire_hsd._coordinates(*plan['pixel'])
    if plan['satellite']=='Himawari-8':
        return clock.h08.frame(folder, pins, time, point)
    return study.service.score(folder,time,*point)


def trace(plan, raw, ref, folder, pins):
    require(ref['polar']==plan['polar'] and ref['slot']==plan['slot'], 'Changed overpass')
    old = score(raw['current'],raw['previous'],plan['polar'],plan['pixel'])
    require(all(old[k]==ref[k] for k in ('eligible','primary','paired'))
            and (old['repeat'] is None or old['repeat']==ref['repeat']), 'Baseline drift')
    chosen = plan['selected']
    if chosen == 'previous':
        before = lookback(folder,pins,plan)
        new = score(raw['previous'],before,plan['polar'],plan['pixel'])
        support = before.get('quality','missing')
    else:
        new = old if chosen else score(None,None,None,None)
        support = None
    return dict(event=ref['event'], tag=ref['tag'], selected=chosen,
                current_missing=plan['current'] is None, prior_quality=support, old=old, new=new)


def stats(rows):
    out = dict(total=len(rows), missing_clock=sum(r['current_missing'] for r in rows),
               from_gap=sum(r['current_missing'] and r['selected']=='previous' for r in rows),
               moved=sum(not r['current_missing'] and r['selected']=='previous' for r in rows))
    for version in ('old','new'):
        data = [r[version] for r in rows]
        out[version] = {k:sum(d[k] is True for d in data) for k in ('eligible','paired','primary','repeat')}
        out[version]['repeat_unknown'] = sum(d['eligible'] and d['repeat'] is None for d in data)
    both = [r for r in rows if r['old']['eligible'] and r['new']['eligible']]
    out['common'] = len(both)
    for method in ('primary','repeat'):
        out[method] = dict(Counter(str(r['old'][method])+'->'+str(r['new'][method])
                                  for r in both if r['old'][method] != r['new'][method]))
    return out


def run(nsw,tasmania,output,pin,scans):
    require(pin == clock.freeze(nsw,tasmania,output), 'Wrong clock selection')
    plan = verified_json(output/'clocks.json',pin)
    folder = output/'scans'
    pins = clock.tas.checked(folder,plan['files'],scans)
    protocol = dict(selection=pin, scans=scans, code=digest(Path(__file__).read_bytes()), **clock.FLAGS)
    publish(output/'review-plan.json',protocol)
    panels = {}
    for part, _, refs, raw, _ in clock.catalog(nsw,tasmania):
        choices = plan['choices'][part]
        rows = {key:trace(choices[key], raw[key], refs[key], folder, pins) for key in choices}
        summary = {}
        for tag in study.TAGS:
            sample = [r for r in rows.values() if r['tag']==tag]
            if not sample:
                continue
            present = [r for r in sample if not r['current_missing']]
            summary[tag] = dict(all=stats(sample), with_current=stats(present),
                                missing=stats([r for r in sample if r['current_missing']]))
            print(part,tag,summary[tag]['all'])
        panels[part] = dict(summary=summary,rows=rows)
    publish(output/'clock-review.json',dict(panels=panels,**protocol))
    print('review',digest((output/'clock-review.json').read_bytes()))


if __name__=='__main__':
    run(*map(Path,sys.argv[1:4]),*sys.argv[4:])
