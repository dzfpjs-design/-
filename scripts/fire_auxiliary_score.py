"""Pair the exact auxiliary locations with public annotations and continuous camera controls."""
from collections import Counter,defaultdict
from pathlib import Path
import argparse
import os

from generic_agents.fire_watch_focus import auxiliary
from generic_agents.smoke_sequence import _aligned
from scripts import fire_auxiliary_inputs as archive
from scripts.fire_onset import read, require, fingerprint, serialize
from scripts.fire_onset_rank import iou

FRAMES = 'e48c3379e7a454b32ac1cf3221358a72023069093b5f46b95f8fb66550841f55'
MOVIES = 'ec2d72c0e4018efd138420d6070bb8ce71331129fc4c791fe8a3177985ac2829'
VIDEO_PLAN = 'efb1f1c763c296133e0677955aa5b5f8b064371941abfd86f74024348e96746e'
PACKETS = 'b1c4280c6486cd43db56ba13fbd9ce53ca6e257ee67a60aefb6bb3f6c2698d14'


def proposal(row):
    if row['base']:
        return None
    score = row['aux']
    if score is None or score>=.5:
        require('restored' in row and (score is None or score==row['restored']), 'Different model output')
        return auxiliary(row['restored'],row.get('aux_box'),.5)


def join(root):
    source = read(root/archive.HOME/'frames.json',FRAMES)
    plan = read(root/archive.HOME/'plan.json',source['plan'])
    require(plan['net']==archive.timing.SECONDARY and plan['threshold']==.5,'Wrong reference model')
    data = source['rows']
    require(fingerprint(serialize([{k:v for k,v in r.items() if k not in ('restored','aux_box')}
            for r in data]))==plan['input'],'Changed source')
    targets = read(root/'告警时刻复核/frames.json',archive.TIMELINE)
    for i,row in enumerate(data):
        row['cue'] = proposal(row)
        if i<len(targets):
            other = targets[i]
            require(all(other[k]==row[k] for k in ('key','group','part','stamp','alarm','score','aux'))
                    and other['box']==row['base'],'Mixed time or location')
            row.update(t=other['t'],kind=other['kind'],truth=other['truth'])
        else:
            require(row['part'] not in archive.timing.PARTS,'Missing time annotation')
    return data[:len(targets)],data[len(targets):]


def measure(rows,mode):
    """Keep unknown location, absent alarm, and early unmatched alert distinct."""
    def signal(r):
        if mode=='alarm':
            return r['base'] if r['alarm'] else None
        if mode=='combined':
            return r['base'] or r['cue']
        return r[mode]
    marked = [r for r in rows if r['truth']]
    early = [r for r in marked if 0<=r['t']<=60]
    def first(items,metric):
        found = {}
        for r in items:
            box = signal(r)
            if not box:
                continue
            x,y,u,v = box
            if metric=='center' and not any(l<=(x+u)/2<=w and t<=(y+v)/2<=h for l,t,w,h in r['truth']):
                continue
            if metric=='iou' and not any(iou(box,t)>=.5 for t in r['truth']):
                continue
            found[r['group']]=min(found.get(r['group'],r['t']),r['t'])
        return found
    prior = [r for r in rows if r['kind']=='pre_onset' and signal(r)]
    existing = {r['group'] for r in prior}
    within = first(early,'iou')
    return dict(first=first(marked,'iou'),early=within,center=first(early,'center'),
                prior=len(prior),prior_groups=len(existing),
                strict=sum(t<60 and g not in existing for g,t in within.items()),
                frames=sum(bool(signal(r)) for r in marked),
                correct=sum(any(iou(signal(r),t)>=.5 for t in r['truth']) for r in marked),
                missing=sum(bool(signal(r)) for r in rows if r['kind']=='missing_annotation'))


def timing(rows):
    results = {k:measure(rows,k) for k in ('alarm','base','cue','combined')}
    stats = {}
    for comparison in ('alarm','base'):
        reference = results[comparison]['first']
        cues = results['cue']['first']
        stats[comparison] = dict(earlier={g:reference[g]-t for g,t in cues.items()
                                       if g in reference and t<reference[g]},
                                 added={g:t for g,t in cues.items() if g not in reference})
    return dict(frames=len(rows),annotated=sum(bool(r['truth']) for r in rows),
                early=len({r['group'] for r in rows if r['truth'] and 0<=r['t']<=60}),
                results=results,leads=stats)


def controls(rows):
    raw = [r for r in rows if not r['base'] and r['aux']>=.5]
    small = [r for r in raw if r['cue']]
    runs = []
    for r in small:
        # Diagnostic only. Cap both the gap and drift from the first photo.
        if (not runs or r['group']!=runs[-1][-1]['group'] or
                not 0<r['stamp']-runs[-1][-1]['stamp']<=300 or not all(
                    _aligned(r['cue'],runs[-1][i]['cue'],.5) for i in (0,-1))):
            runs.append([])
        runs[-1].append(r)
    return dict(images=len(rows),base=sum(bool(r['base']) for r in rows),raw=len(raw),
                local=len(small),runs=len(runs),longest=max(map(len,runs),default=0),
                near_first=sum(_aligned(small[0]['cue'],r['cue'],.5) for r in small))


def videos(root):
    source = root/'连续视频'
    folder = source/'跨批复核二'
    files = read(source/'FIRESENSE/manifest.json',MOVIES)
    plan = read(folder/'plan.json',VIDEO_PLAN)
    require(plan['source']==MOVIES and plan['models']==[archive.timing.PRIMARY,archive.timing.SECONDARY]
            and plan['threshold']==.5,'Unexpected clip policy')
    packets = [(folder/(v['sha256']+'.json')).read_bytes() for v in files]
    hashes = [fingerprint(p) for p in packets]
    require(fingerprint(''.join(hashes).encode())==PACKETS,'Changed clip decisions')
    records = {}
    for v,pin in zip(files,hashes,strict=True):
        key = v['sha256']
        bundle = read(folder/(key+'.json'),pin)
        require(bundle['key']==key and bundle['plan']==VIDEO_PLAN,'Wrong source or cadence')
        rows = bundle['rows']
        require(all(x['at']<y['at'] for x,y in zip(rows,rows[1:])),'Clock changed')
        proposed = [r for r in rows if not r['follow'] and r['secondary']>=.5]
        locations = [r for r in proposed if auxiliary(r['secondary'],r['secondary_box'],.5)]
        records[v['file']] = dict(category=v['category'],frames=len(rows),
            alarm=any(r['alarm'] for r in rows),raw=len(proposed),local=len(locations),
            temporal=sum(bool(r['review']) for r in locations),
            first=next((r['at'] for r in locations),None))
    return records


def external(root):
    from scripts.fire_peak_transfer import OUTPUT,COLLECTION
    from scripts.fire_peak_results import REFERENCE,MANIFEST
    photos = read(root/COLLECTION/'manifest.json',MANIFEST)
    output = read(root/OUTPUT/'base.json',REFERENCE)['rows']
    seen = Counter()
    for r,p in zip(photos,output,strict=True):
        require(r['digest']==p['key'],'Different photograph')
        if p['base'] or p['aux']<.5:
            continue
        box=auxiliary(p['aux'],p['secondary'],.5)
        if not r['truth']:
            seen['unknown']+=1
            continue
        seen['proposals']+=1
        if box:
            seen['small']+=1
            seen['small_correct']+=int(any(iou(box,t)>=.5 for t in r['truth']))
        elif any(iou(p['secondary'],t)>=.5 for t in r['truth']):
            seen['broad_correct']+=1
    return dict(seen)


def analyze(root):
    events,days = join(root)
    grouped = defaultdict(list)
    for x in days:
        grouped[x['part']].append(x)
    return dict(source=FRAMES,policy=fingerprint(Path(auxiliary.__code__.co_filename).read_bytes()),
                event=timing(events),controls={part:controls(seq) for part,seq in grouped.items()},
                clips=videos(root),external=external(root))


if __name__=='__main__':
    os.umask(0o077)
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument('root',type=Path)
    root = cli.parse_args().root.resolve()
    result = analyze(root)
    print(archive.clips.maps.seal(root/archive.HOME/'score.json',result))
