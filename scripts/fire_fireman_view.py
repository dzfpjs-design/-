"""Build a private, portable frame viewer from the verified FireMan transition comparison."""
from argparse import ArgumentParser
import base64
import json
from pathlib import Path

from scripts import fire_fireman_bench as bench, fire_fireman_source as archive
from scripts.fire_blind_server import publish, private_folder

SCORES = '80e263e6819687099779d646475615dbfa378ff89cc0e88fdc0a8b3a7239ed80'


def build(root,receipt=SCORES):
    root = root.resolve()
    private_folder(root)
    raw = root/'fireman'
    out = root/'transitions'
    private_folder(out)
    get = bench.rt.verified
    result = json.loads(get(out/'score.json',receipt))
    plan = json.loads(get(out/'plan.json',result['plan']))
    predictions = json.loads(get(out/'predictions.json',result['outputs']))
    bench.check(plan['source']==archive.REPORT and plan['limits']==bench.LIMIT and plan['rt']==bench.rt.MODEL
                and plan['clock']=='frame_only' and all(plan[k] is False for k in ('training','acceptance','field_evidence'))
                and predictions['plan']==result['plan'] and result['acceptance'] is False)
    source = json.loads(get(raw/'frames.json',archive.REPORT))
    rows = bench.ordered(source['rows'])
    items = predictions['items']
    bench.check(bench.report(rows,items)==result['results'],'Different model decisions')
    clips = {s:[] for s in bench.FIRST}
    for row,item in zip(rows,items,strict=True):
        path = raw/row['file']
        bench.check(path.resolve().is_relative_to(raw))
        photo = get(path,row['sha256'])
        clips[row['stream']].append(dict(n=row['frame'],smoke=row['smoke'],boxes=row['boxes'],
             fire=row['fire'],heads=item['heads'],jpeg=base64.b64encode(photo).decode('ascii')))
    template = Path(__file__).with_suffix('.html').read_text()
    bench.check(template.count('/*CLIPS*/')==1)
    payload = json.dumps(dict(clips=list(clips.values()),limits=bench.LIMIT),
                         allow_nan=False,separators=(',',':')).replace('<',r'\u003c')
    page = template.replace('/*CLIPS*/',payload).encode()
    dest = root/'无人机初烟逐帧对照.html'
    if dest.exists():
        bench.check(not dest.is_symlink() and dest.read_bytes()==page,'Changed report, choose a new output')
    else:
        publish(dest,page)
    print(archive.pin(page))


if __name__=='__main__':
    parser = ArgumentParser(description=__doc__)
    parser.add_argument('root',type=Path)
    parser.add_argument('--score',default=SCORES,help='SHA-256 printed by the comparison run')
    args = parser.parse_args()
    build(args.root,args.score)
