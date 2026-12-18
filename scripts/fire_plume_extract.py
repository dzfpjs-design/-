"""Join frozen detector boxes and temporal responses only on the same source frame."""
import argparse
from pathlib import Path
import os

from scripts import fire_plume_maps as maps, fire_plume_local as local
from scripts.fire_onset import read,require,fingerprint

DETECTOR = '77894a517d247dfc6d20cb3bf48c218409f0bfb37f76362748153ddac1396e75'


def signature(folder, part):
    response = folder/'response'
    return dict(part=part,plan=fingerprint((response/'plan.json').read_bytes()),
                index=fingerprint((response/part/'index.json').read_bytes()),
                detector=DETECTOR,code=[fingerprint(Path(f).read_bytes())
                                        for f in (local.__file__,__file__)])


def extract(root,folder,part):
    spec = signature(folder,part)
    index = read(folder/'detector/index.json',DETECTOR)
    fixed = read(folder/'detector'/(part+'.json'),index['files'][part])
    source = {r['digest']:r for r in fixed['rows']}
    require(fixed['part']==part and len(source)==len(fixed['rows']),'Wrong detector stream')
    state = local.Background()
    records = []
    for row,item,matrix in maps.load(root,folder/'response',part,spec['plan'],spec['index']):
        match = source.pop(row['digest'])
        require((match['group'],match['stamp'])==(row['group'],row['stamp']),'Unpaired exposures')
        result = state.step(row,matrix,match['boxes'])
        records.append(dict(key=item['key'],state=item['state'],peaks=result))
    require(not source,'Missing exposures')
    return maps.clips.maps.seal(folder/'local'/(part+'.json'),dict(spec=spec,rows=records))


def load(folder, part, pin):
    doc = read(folder/'local'/(part+'.json'),pin)
    require(doc['spec']==signature(folder,part),'Incompatible feature cache')
    return doc['rows']


def run(root,folder,parts):
    require(maps.plan(root,'mps')==read(folder/'response/plan.json'),'Different source or checkpoint')
    for part in parts:
        path=folder/'local'/(part+'.json')
        if path.exists():
            pin=fingerprint(path.read_bytes())
            load(folder,part,pin)
        else:
            pin=extract(root,folder,part)
        print(part,pin,flush=True)


if __name__=='__main__':
    os.umask(0o077)
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('root',type=Path)
    parser.add_argument('folder',type=Path)
    parser.add_argument('parts',nargs='+',choices=(*maps.DEV,*maps.REPLAY))
    args=parser.parse_args()
    run(args.root.resolve(),args.folder,args.parts)
