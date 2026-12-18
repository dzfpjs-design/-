"""Post-score error attribution. Truth can inspect cached proposals only after the trial is sealed."""
import argparse
from collections import Counter
import os
from pathlib import Path

from scripts import fire_plume_trial as trial
from scripts.fire_auxiliary_score import join
from scripts.fire_feature_maps import seal
from scripts.fire_onset import read, require, fingerprint
from scripts.fire_onset_rank import iou
from scripts.fire_plume_review import ASSESSMENT

# These are mutually nested diagnostics. Only the first is an observed decision.
LEVELS = ('observed', 'without_cutoff', 'reranked', 'other_extents', 'detector', 'center')
LABELS = (*LEVELS, 'outside')


def coverage(truth, base, candidate, peaks, detector, setting):
    """Respect base priority, then relax ranking, size, and proposal source one at a time."""
    require(truth and setting['method']=='joint','Missing target or wrong policy')
    def matches(box):
        return bool(box) and any(iou(box,target)>=.5 for target in truth)

    top = max(peaks, key=lambda item:item['joint'], default=None)
    ranked = trial.fit.extent(top['box'],setting['scale']) if top else None
    sent = ranked if top and top['joint']>setting['cutoff'] else None
    require(candidate==sent,'Selected location disagrees with frozen output')
    actual = base or candidate
    fixed = [trial.fit.extent(p['box'],setting['scale']) for p in peaks]
    sizes = [trial.fit.extent(p['box'],s) for p in peaks for s in trial.fit.SCALES]
    raw = [box for _,box in detector]
    all_boxes = fixed+sizes+raw+([base] if base else [])
    options = dict(
        observed=matches(actual),
        without_cutoff=matches(base or ranked),
        reranked=any(matches(b) for b in ([base] if base else fixed)),
        other_extents=any(matches(b) for b in fixed+sizes+([base] if base else [])),
        detector=any(matches(b) for b in all_boxes),
        center=any(trial.fit.inside(b,t) for b in all_boxes for t in truth))
    # The center test is separate geometry, and never a successful localization.
    category = next((name for name in LEVELS if options[name]),'outside')
    return dict(category=category,checks=options,peaks=len(peaks),boxes=len(raw),
                best_iou=max((iou(b,t) for b in all_boxes for t in truth),default=0.),
                base_blocked=bool(base and not matches(base) and any(map(matches,fixed))))


def summarize(rows):
    best = {}
    for row in rows:
        group,level = row['group'],LABELS.index(row['category'])
        best[group] = min(level,best.get(group,level))
    return dict(frames=len(rows),groups=len(best),by_frame=dict(Counter(r['category'] for r in rows)),
                by_group=dict(Counter(LABELS[i] for i in best.values())))


def inspect(root, folder):
    result = read(folder/'assessment.json', ASSESSMENT)
    snapshot = read(folder/'predictions.json',result['predictions'])
    spec,cal = trial.setup(root,folder)
    require(spec==read(folder/'protocol.json',snapshot['protocol']) and result['primary']==trial.PRIMARY,
            'Trial provenance differs')
    index = read(folder/'detector/index.json',trial.source.DETECTOR)
    events,_ = join(root)
    early = {r['key']:r for r in events if r['truth'] and 0<=r['t']<=60}
    denominators = result['metrics']['denominators']
    require(len(early)==denominators['early_frames'],'Changed early labels')
    silent = set(denominators['silent_keys'])
    rows = []
    for part in ('timeline','fresh','extra'):
        sensors = read(folder/'detector'/(part+'.json'),index['files'][part])['rows']
        local = trial.source.load(folder,part,spec['local'][part])
        for camera,obs in zip(sensors,local,strict=True):
            key = obs['key']
            require(camera['digest']==key,'Wrong detector order')
            if key not in early:
                continue
            row = early.pop(key)
            require((row['group'],row['stamp'])==(camera['group'],camera['stamp']),'Wrong frame time')
            info = coverage(row['truth'],row['base'],snapshot['predictions'][key][trial.PRIMARY],
                            obs['peaks'],camera['boxes'],cal['settings'][trial.PRIMARY])
            rows.append(dict(group=row['group'],key=key,t=row['t'],state=obs['state'],**info))
    require(not early,'Incomplete first minute')
    totals = dict(all=summarize(rows),silent=summarize([r for r in rows if r['group'] in silent]),
                  before_60=summarize([r for r in rows if r['t']<60]))
    actual = result['metrics']['combined'][trial.PRIMARY]
    require({r['group'] for r in rows if r['category']=='observed'}==set(actual['early_seconds']),
            'First minute attribution changed observed results')
    return dict(assessment=ASSESSMENT,code=fingerprint(Path(__file__).read_bytes()),totals=totals,rows=rows)


if __name__=='__main__':
    os.umask(0o077)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('root',type=Path)
    parser.add_argument('folder',type=Path)
    args = parser.parse_args()
    report = inspect(args.root.resolve(),args.folder.resolve())
    print(seal(args.folder/'coverage.json',report))
    for key,summary in report['totals'].items():
        print(key,summary['groups'],summary['by_group'])
