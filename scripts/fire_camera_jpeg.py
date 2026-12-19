"""Replay identical H.264 keyframes with two fixed JPEG settings. No field connections."""
from datetime import datetime,timezone
from io import BytesIO
from pathlib import Path
from time import perf_counter_ns
import argparse
import json

from PIL import Image

from generic_agents.fire_visibility import inspect_frames
from generic_agents.fire_watch_focus import location,review_cue
from scripts.fire_bench import checksum,PRIMARY,SECONDARY
from scripts.fire_camera_contrast import files
from scripts.fire_codec_views import groups
from scripts.fire_feature_maps import checked,seal
from scripts.fire_prior_cues import require

ARMS = (72,92)
LIMIT = 1024*1024


def encode(image,quality):
    data = BytesIO()
    image.save(data,format='JPEG',quality=quality,optimize=False)
    return data.getvalue()


def probe(model,group,clock,payload,quality):
    when = datetime.fromtimestamp(clock,timezone.utc)
    start = perf_counter_ns()
    pred = model.analyze(payload,captured_at=when,scope_id='offline-'+str(quality),
                         source_id=group,view_id=group,threshold=.5)
    result, = inspect_frames([pred],[(when,payload)])
    require(result['secondary_score'] is not None)
    good = (result['visibility']=='detail' and not result.get('signal_missing') and
            not result.get('view_changed') and result.get('observation_issue') not in ('frozen','stale','low_detail'))
    cue = location(result,.5)
    if not cue and good and result['category']=='weak':
        cue = review_cue(dict(result,threshold=.5))
    return dict(primary=result['smoke_probability'],secondary=result['secondary_score'],good=good,
                cue=cue,alarm=result['alarm'],follow=result['follow_up'],weak=result['category']=='weak',
                elapsed_ns=perf_counter_ns()-start,bytes=len(payload),sha=checksum(payload))


def detector():
    from generic_agents.fire_compute import load_detector
    model = load_detector('coreml')
    require([model.primary.digest,model.secondary.digest]==[PRIMARY,SECONDARY])
    return model


def inputs(pack,i):
    branch,store,rows,items = pack
    row,card = rows[i],items[i]
    data = checked(branch/(card['packet']+'.rgb'),card['rgb'])
    image = Image.frombytes('RGB',tuple(card['size']),data)
    image.thumbnail((1280,720))
    require(tuple(row['size'])==image.size)
    original = checked(store/(row['digest']+'.watch.jpg'),row['watch'])
    require(original==encode(image,72))
    return {72:original,92:encode(image,92)}


def evaluate(model,pack,ids):
    model._history.clear()
    results = []
    last = None
    for i in ids:
        row = pack[2][i]
        require(last is None or row['stamp']>last)
        last = row['stamp']
        data = inputs(pack,i)
        scores = {}
        # Alternate execution order. Each quality has a distinct history key.
        for q in (ARMS if i%2==0 else ARMS[::-1]):
            require(0<len(data[q])<=LIMIT)
            scores[str(q)] = probe(model,row['group'],row['stamp'],data[q],q)
        results.append(dict(index=i,digest=row['digest'],scores=scores))
        if len(results)%240==0:
            print('frames',len(results),flush=True)
    return results


def run(root,encoded,dest):
    model = detector()
    out = dest/'compression'
    fingerprint = seal(out/'policy.json',dict(models=[PRIMARY,SECONDARY],provider='coreml',threshold=.5,
                                             qualities=ARMS,source=checksum(Path(__file__).read_bytes())))
    index = {}
    for name,pack in files(root,encoded,dest):
        if name=='train':
            continue
        mapping = {}
        for j,ids in enumerate(groups(pack[2])):
            path = out/name/f'{j:03}.json'
            if not path.exists():
                seal(path,dict(policy=fingerprint,items=evaluate(model,pack,ids)))
            doc = json.loads(path.read_bytes())
            require(doc['policy']==fingerprint)
            for i,item in zip(ids,doc['items'],strict=True):
                row = pack[2][i]
                require(item['index']==i and item['digest']==row['digest']
                        and item['scores']['72']['sha']==row['watch'])
            mapping[path.name] = checksum(path.read_bytes())
            print(name,j,len(ids),flush=True)
        index[name] = mapping
    print(seal(out/'index.json',dict(policy=fingerprint,parts=index)),flush=True)


if __name__=='__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    for field in ('root','encoded','dest'):
        parser.add_argument(field,type=Path)
    args = parser.parse_args()
    run(args.root.resolve(),args.encoded,args.dest)
