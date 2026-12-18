"""Validate experiment progress before resuming only the unfinished training steps."""
import argparse
from contextlib import contextmanager
import fcntl
import os
from pathlib import Path

from scripts import fire_motion_frames as clips,fire_motion_train as fit
from scripts.fire_onset import read,require


@contextmanager
def exclusive(home):
    home.mkdir(exist_ok=True,parents=True)
    with (home/'.resume').open('a') as lock:
        fcntl.flock(lock.fileno(),fcntl.LOCK_EX|fcntl.LOCK_NB)
        yield


def prepared(root):
    tags=clips.maps.manifest(root,'valid',True)
    include=fit.prior.eligible(tags)
    lookup={r['digest']:r for r in tags}
    series=[lookup[r['key']] for r in clips.read(root,'valid')[1] if r['key'] in include and r['state']=='ok']
    return [(None,r['box'],r['t']) for r in series]+[
        (None,None,None) for r in clips.read(root,'ridge')[1] if r['state']=='ok']


def verify(home,plan,validation):
    records=[]
    for epoch in range(1,fit.EPOCHS+1):
        commit=home/(str(epoch)+'.json')
        if not commit.exists():
            continue
        require(epoch==len(records)+1,'Training ledger has a gap')
        row=read(commit)
        require(row['epoch']==epoch and row['plan']==plan,'Unexpected checkpoint')
        require(clips.source.file_sha(home/(str(epoch)+'.pt'))==row['checkpoint'],'Damaged weights')
        if epoch in fit.CHECKS:
            scores=read(home/(str(epoch)+'-calibration.json'),row['scores'])
            require(fit.calibrate(validation,scores)==row['calibration'],'Changed threshold or rank')
        else:
            require(not {'scores','calibration'}.intersection(row),'Unexpected tuning step')
        records.append(row)
    winner=home/'selected.json'
    if winner.exists():
        require(len(records)==fit.EPOCHS,'Cannot select an unfinished fit')
        require(read(winner)==max([r for r in records if 'calibration' in r],
                                  key=lambda r:r['calibration']['rank']),'Changed winner')
    return len(records)


def preserve(home,current):
    """Quarantine only incomplete files of the immediately following step."""
    require(0<=current<=fit.EPOCHS,'Bad resume step')
    if current==fit.EPOCHS:
        return
    name=str(current+1)
    require(not (home/(name+'.json')).exists(),'Refusing to move a committed checkpoint')
    for suffix in ('.pt','-calibration.json'):
        path=home/(name+suffix)
        if path.exists():
            require(path.is_file() and not path.is_symlink(),'Invalid training object')
            recovered=home/'incomplete'
            recovered.mkdir(exist_ok=True)
            dest=recovered/(path.name+'.'+clips.source.file_sha(path))
            require(not dest.exists(),'Identical partial checkpoint already exists')
            path.rename(dest)


def run(root,device):
    folder=root/clips.HOME/'fit'
    with exclusive(folder):
        plan=clips.maps.seal(folder/'plan.json',fit.plan(root,device))
        validation=prepared(root)
        current=verify(folder,plan,validation)
        preserve(folder,current)
        print('verified epochs',current,flush=True)
        fit.train(root,device)
        require(verify(folder,plan,validation)==fit.EPOCHS,'Incomplete fit')


if __name__=='__main__':
    os.umask(0o077)
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('root',type=Path)
    parser.add_argument('--device',default='mps',choices=('cpu','mps'))
    args=parser.parse_args()
    run(args.root.resolve(),args.device)
