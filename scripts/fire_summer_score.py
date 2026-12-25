"""Offline scoring for an independently reviewed registry collection. No model reruns."""
import argparse
from hashlib import sha256
import json
import os
from pathlib import Path

from scripts import fire_blind_commit as seal, fire_blind_compare as compare
from scripts import fire_blind_intervals as intervals, fire_blind_release as release
from scripts import fire_summer_review as review
from scripts.fire_blind_infer import check, digest, freeze


def completed(archive, store):
    report = compare.closed(archive,store)
    ids = archive.manifest['cases']
    review.units.validate_review_records(report,archive.binding,(len(ids),len({v['group'] for v in ids})))
    seqs = sorted((intervals._sequence(case) for case in report['cases']),key=lambda s:s.key)
    check({s.key:(s.hashes[0],s.epochs) for s in seqs}==
          {k:(v.digest,v.epochs) for k,v in archive.clips.items()},'Different reviewed frames')
    return report,seqs


def score(root, inventory, state, sealed, receipt, custody, target):
    from scripts.fire_summer_audit import pinned
    pinned(root,inventory,receipt)
    return _compare(root,inventory,state,sealed,receipt,custody,target)


def _compare(root, inventory, state, sealed, receipt, custody, target):
    review._isolated(root,state,sealed,custody,target)
    for directory in (root,state,sealed):
        seal.private(directory)
    key = seal.read(review._regular(state/'mapping'))
    archive = review.load_windows(root,key,inventory)
    tag = json.loads(seal.read(review._regular(state/'collection')))
    check(tag==['summer-v1',inventory,archive.binding],'Review belongs to another collection')
    review._regular(state/'review.sqlite')
    store = review.server.reopen(state,archive)
    report,seqs = completed(archive,store)
    # Decline partial reviews and disputes before attempting to read the custody key.
    review.verify(archive,sealed,receipt)
    index = json.loads(seal.read(sealed/'index.json'))
    plan = json.loads(seal.read(sealed/'plan.json'))
    check(digest(index)==receipt and digest(plan)==index['run'])
    seal.private(custody)
    review._regular(custody/'private.key')
    packets = release._restore(sealed,custody,archive,plan,index)
    labels = compare.review_labels(report)
    result = compare.score(packets,labels,'reviewed')
    check(completed(archive,store)[0]==report,'Review changed during comparison')

    # Keep the same frame and interval readers as the previous collections.
    target.mkdir(mode=0o700,exist_ok=True)
    seal.private(target)
    freeze(target/'commitment.json',dict(index=receipt,run=index['run'],reviews=digest(report),
                                         inventory=inventory,binding=archive.binding))
    freeze(target/'export.json',report)
    run = freeze(target/'plan.json',dict(
        binding=dict(mode='reviewed',manifest=report['seal'],reviews=digest(report)),
        inputs=[s.identity() for s in seqs],recipe=plan['recipe'],field_evidence=False,acceptance=False))
    for key,rows in packets.items():
        pin = freeze(target/(key+'.json'),dict(id=key,run=run,rows=rows))
        freeze(target/(key+'.sha256'),pin)
    views = {k:digest(v) for k,v in packets.items()}
    files = (Path(m.__file__) for m in (compare,intervals,release,review))
    scorer = {p.name:sha256(p.read_bytes()).hexdigest() for p in (*files,Path(__file__))}
    result.update(index=freeze(target/'index.json',dict(run=run,views=views)),labels=digest(labels),
                  commitment=receipt,scorer=scorer)
    pin = freeze(target/'comparison.json',result)
    summary = intervals.summarize(target,report)
    check(summary['comparison']==pin)
    freeze(target/'intervals.json',summary)
    return pin


if __name__=='__main__':
    os.umask(0o077)
    cli = argparse.ArgumentParser(description=__doc__)
    for name in ('root','state','sealed','custody','target'):
        cli.add_argument('--'+name,type=Path,required=True)
    cli.add_argument('--inventory-sha256',dest='inventory',required=True)
    cli.add_argument('--receipt',required=True)
    print(score(**vars(cli.parse_args())))
