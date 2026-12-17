"""Bind the calibrated verifier to the ordered archive and preserve every base signal."""
import argparse
from pathlib import Path

from scripts import fire_lens_verify as verifier, fire_lens_score as score
from scripts.fire_onset import read, lock, require, fingerprint, serialize
from scripts.fire_plume_inputs import file_sha
from scripts.fire_plume_results import assess, centered

PIN='0ef310e1d25f9d96b87e6e2f5786452b81f0def18186824e4cdc181fac01901a'
POLICIES=(*score.POLICIES,*verifier.METHODS)


def combined(items,cutoff,predictions):
    used=set()
    for r in items:
        key=r['key']
        region=score.series.policy(r['lens'])['paired']
        vote=predictions.get(key)
        require(bool(region)==bool(vote),'Missing or extra vote')
        if vote:
            require(key not in used,'Repeated vote')
            used.add(key)
        for name,min_overlap in zip(verifier.METHODS,(.10,.25),strict=True):
            r[name]=r['base'] or verifier.gate(region,vote,cutoff,min_overlap)
        require(not r['base'] or all(r[k]==r['base'] for k in POLICIES),'Original signal changed')
    require(used==set(predictions),'Unmatched vote')


def review(root,folder):
    plan=read(folder/'check/plan.json')
    require(plan['code']==file_sha(Path(verifier.__file__)) and plan['model']==verifier.MODEL
            and plan['series']==[file_sha(folder/'series'/k/'observed.json') for k in score.series.PARTS],
            'Changed inputs')
    path=folder/'check/predictions.json'
    rows=read(path,PIN)['rows']
    require(rows==score.series.scan.read_packet(path,fingerprint(serialize(plan)))
            and fingerprint(serialize([v['key'] for v in rows]))==plan['keys'],'Changed output')
    model=read(folder/'calibrated/model.json',verifier.MODEL)
    observed={p:score.series_rows(root,folder,p) for p in score.series.PARTS}
    votes={v['key']:v for v in rows}
    require(len(votes)==len(rows),'Repeated prediction')
    combined([r for stream in observed.values() for r in stream],model['cutoff'],votes)
    return observed


def geometry(rows,method):
    report=assess(rows,method)
    inside=[r for r in rows if 0<=r['seconds']<=60 and r[method]
            and any(centered(t,r[method]) for t in r['truth'])]
    return dict(**report,inside_frames=len(inside),inside=len({r['group'] for r in inside}))


def evaluate(root,folder):
    observations=review(root,folder)
    labels=score.load_pairs(folder/'dev')[1]
    sites={v['site'] for v in labels}
    archive=sum([observations[k] for k in ('timeline','fresh','extra')],[])
    independent=[r for r in archive if r['site'] not in sites]
    require(len({r['key'] for r in archive})==len(archive),'Duplicate assessment')
    report={}
    for name in POLICIES:
        days={}
        for k in ('watch','clear'):
            rows=observations[k]
            days[k]=dict(frames=sum(bool(r[name]) for r in rows),
                          periods=len(score.reference.measure.focus.spans(rows,name)),
                          added=sum(bool(r[name]) and not r['base'] for r in rows))
        report[name]=dict(all=geometry(archive,name),held_sites=geometry(independent,name),
                          new_dates=score.reference.measure.timed(observations['unseen'],name),days=days)
    lock(folder/'check/report.json',dict(source=PIN,code=file_sha(Path(__file__)),policies=report))
    return report


if __name__=='__main__':
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('root',type=Path)
    p.add_argument('folder',type=Path)
    a=p.parse_args()
    for method,result in evaluate(a.root,a.folder).items():
        m=result['all']
        print(method,*(m[k] for k in ('early_hit','first_without_prior','inside','hit','prior')),
              result['held_sites']['early_hit'],result['new_dates']['first_minute'],
              sum(d['added'] for d in result['days'].values()))
