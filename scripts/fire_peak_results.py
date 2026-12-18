"""Open pinned ALERTWildfire annotations only after both prediction files are locked."""
from collections import Counter
from pathlib import Path
import argparse
import os

from scripts import fire_peak_transfer as transfer
from scripts import fire_peak_eval as scoring
from scripts.fire_onset import read, require
from scripts.fire_onset_rank import iou

MANIFEST = 'e3801e30807c8dd8ccbb76c5d1f3efab48a6e556cd23dc5bdc00ffb88a3989a0'
PROVENANCE = 'b626eb31118522298b457c10013acae3efc8c6029dbfde44061030dd0726e7ea'
REFERENCE = '5a85f25d3449def4a3b52d11456cf9fbdf0047c5b17e78640502bc8588e96335'
REVIEW = 'a19de71f5c0657184974de10bd00e996a0145182167e710cd173ccb469bcde9e'
HISTORICAL = 'e8733bad71444bf43cc82cd414cf368caa2be9007cfbf4967ba827ab60f857d2'
METHODS = ('alarm', *scoring.METHODS, 'secondary_only')


def validate(seq, index, detector, proposal, label, source, policy):
    photo = seq[index]
    require(photo['digest']==detector['key']==proposal['key']==label['digest']==source['digest']
            and all(label[key]==value for key,value in photo.items()), 'Misaligned original')
    require(label['annotation_state']==('annotated' if label['truth'] else 'missing'), 'Bad annotation')
    require((detector['score']>=.5)==detector['alarm'] and
            (not detector['alarm'] or detector['base']), 'Changed alarm policy')
    refs = transfer.inputs(seq,index)
    require(proposal['refs']==[seq[j]['digest'] for j in refs[:-1]],'Non-causal history')
    state = proposal['state']
    require(state in (('ok','unstable') if refs else ('history',)), 'Bad eligibility')
    require(set(proposal['decisions'])==(set(policy) if state=='ok' else set()),'Incomplete review')
    for key,output in proposal['decisions'].items():
        require(output['send']==(output['score']>policy[key]['cutoff']) and
                output['adjusted']==scoring.train.adjust(output['box'],policy[key]['scale']),
                'Changed review rule')


def join(root):
    dest = root/transfer.OUTPUT
    raw = root/transfer.COLLECTION
    reference = read(dest/'base.json',REFERENCE)
    review = read(dest/'review.json',REVIEW)
    for task,data in (('base',reference),('review',review)):
        plan = read(dest/(task+'-plan.json'),data['plan'])
        require(plan['inputs']==transfer.INPUTS,'Different sample')
        if task=='review':
            require(plan['frozen']==transfer.FROZEN,'Changed model')
    policy = read(dest.parent/'ranker/selected.json',transfer.FROZEN)['models']
    labels = read(raw/'manifest.json',MANIFEST)
    metadata = read(raw/'provenance.json',PROVENANCE)
    sequences = transfer.records(root)
    require(sum(map(len,sequences))==len(reference['rows'])==len(review['rows'])==len(labels)==len(metadata),
            'Missing or extra records')
    output = []
    for seq in sequences:
        require(len({x['site'] for x in seq})==1,'Mixed cameras')
        onset = next((labels[k]['stamp'] for k in range(len(output),len(output)+len(seq))
                      if labels[k]['truth']),None)
        for i in range(len(seq)):
            k = len(output)
            ref = reference['rows'][k]
            candidate = review['rows'][k]
            mark, source = labels[k], metadata[k]
            validate(seq,i,ref,candidate,mark,source,policy)
            output.append(dict(**mark,**ref,state=candidate['state'],decisions=candidate['decisions'],
                               static=bool(source['static_listing']), length=len(seq),
                               offset=None if onset is None else mark['stamp']-onset))
    return output


def signal(item,method):
    # The auxiliary detector is a separate diagnostic. It is never an automatic alarm.
    if method=='alarm':
        return item['base'] if item['alarm'] else None
    if method=='secondary_only':
        return item['secondary'] if item['aux']>=.5 else None
    return scoring.report_signal(item,method)


def quality(box,truth):
    return (max((iou(box,t) for t in truth),default=0.),
            bool(box and any(scoring.train.inside(box,t) for t in truth)))


def stats(rows,method):
    marked = [r for r in rows if r['truth']]
    counts = Counter()
    hits, seen = set(),set()
    for row in marked:
        report = signal(row,method)
        if not report:
            continue
        group = row['group']
        seen.add(group)
        overlap,center = quality(report,row['truth'])
        counts['sent']+=1
        counts['center']+=int(center)
        counts['overlap']+=int(overlap>=.5)
        if overlap>=.5:
            hits.add(group)
        if not row['base']:
            counts['extra']+=1
            counts['extra_center']+=int(center)
            counts['extra_overlap']+=int(overlap>=.5)
    return dict(**{k:counts[k] for k in ('sent','center','overlap','extra','extra_center','extra_overlap')},
                segments_sent=len(seen),segments_hit=len(hits),
                unscored_signals=sum(bool(signal(r,method)) for r in rows if not r['truth']))


def summarize(rows):
    marked = [r for r in rows if r['truth']]
    return dict(images=len(rows),marked=len(marked),segments=len({r['group'] for r in marked}),
                sites=len({r['site'] for r in marked}),states=dict(Counter(r['state'] for r in marked)),
                methods={name:stats(rows,name) for name in METHODS})


def priority(rows):
    # A counterfactual on overlapping adjacent pairs. No real polling or cooldown is inferred.
    lost = set()
    groups = set()
    counts = Counter()
    for first,second in zip(rows,rows[1:]):
        if first['group']!=second['group']:
            continue
        counts['adjacent']+=1
        weak,quiet = sorted((first,second),key=lambda r:r['kind'],reverse=True)
        if weak['kind']!='weak' or quiet['kind']!='insufficient' or quiet['score']<=weak['score']:
            continue
        counts['pairs']+=1
        if weak['digest'] in lost:
            continue
        lost.add(weak['digest'])
        groups.add(weak['group'])
        if weak['truth']:
            counts['annotated']+=1
            overlap,center = quality(signal(weak,'secondary_only'),weak['truth'])
            counts['center']+=int(center)
            counts['overlap']+=int(overlap>=.5)
    return dict(counts,photos=len(lost),segments=len(groups))


def analyze(rows):
    first = [r for r in rows if r['length']>6 and r['offset'] is not None and 0<=r['offset']<=60]
    return dict(all=summarize(rows),long=summarize([r for r in rows if r['length']>6]),
                first_label=summarize(first),eligible=summarize([r for r in rows if r['state']=='ok']),
                test=summarize([r for r in rows if r['split']=='test']),
                no_static=summarize([r for r in rows if not r['static']]),
                aux_weak=summarize([r for r in rows if r['kind']=='weak' and r['score']<.2 and r['aux']>=.5]),
                priority=priority(rows))


if __name__=='__main__':
    os.umask(0o077)
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument('root',type=Path)
    root = cli.parse_args().root.resolve()
    rows = join(root)
    read((root/transfer.OUTPUT).parent/'verified.json',HISTORICAL)
    result = analyze(rows)
    checksum = transfer.maps.seal(root/transfer.OUTPUT/'measured.json',
                  dict(reference=REFERENCE,review=REVIEW,manifest=MANIFEST,provenance=PROVENANCE,
                       historical=HISTORICAL,results=result))
    print(len(rows),result['priority'],checksum)
