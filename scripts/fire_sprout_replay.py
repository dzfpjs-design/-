"""Apply the frozen operating points, then score in a separate pass with an explicit seal."""
import argparse
from collections import Counter
import os
from pathlib import Path
import re

import torch

from scripts import fire_sprout_select as select
from scripts.fire_onset import read, require, fingerprint
from scripts.fire_plume_calibrate import extent

data = select.data
DECISION = 'f1e7c4d115226f1c53c714af0272b2f22bb8d30c16f3490058c04d7a320e99e6'
PRIMARY = select.PRIMARY
REPLAY = {
    'timeline':'6b9d21c97748a7e088ed5555a3ce0e5a30a5e86c9078d9de93706c6c17d23f41',
    'fresh':'55cafac0e89e1b9fdbcb9c726f4eb56b0d3bf2550cb3fb17866bd94ebf654074',
    'extra':'de7f69a8202bd68b12f419f2f606b3644518e4be70d06b43cb185dfed5238338',
    'clear':'06b056ede644376fe723f16c96d06005093ba88b128fb021389341d08a2c84ba',
    'watch':'6c3eb00ff6ab757b2213e41c2027f3f661c0a2ad755b52bfa14a8ba0c0bbb8bb',
    'ihvy-n':'9caa4e99752326be5cec23b5d85cb6fbc90cbb3839db124eebf869af4ad1dd7a',
    'chino-n':'4c1018643a79342e4e83910bfa3c5fafc5761fcc89d7d2601c14aa9ee18a06f5',
    'sedgwick-n':'c35673c35ea5ff55d9f17de044470cd230552dd05bfa2a075d040fde268f80ec',
    'signal-n':'a9914447c9a70a59e3a53de7b614e8f7caa64aca2148fa8f5cd0d4262f3f417c',
    'near':'4ebdc34d674f8d7e6475bf00ada067f26fb22a515f80e8a98ae38dd5420d4439',
    'coast':'d9a4c5a261e501dfb0945bd1367e38f69ee561f4ae0b336b5332f6eafdea3e4f',
    'reserved':'0b9dd4b55b18b229aa2eb6de66472131876ae730dbff04fc281cdf35f9047f8e',
}


def checked_policy(root):
    folder = root/data.HOME/'select'
    record = read(folder/'decision.json',DECISION)
    require(read(folder/'protocol.json',record['protocol'])==select.config(),'Changed operating points')
    item = record['choices'][str(record['selected'])]
    require(item==max(record['choices'].values(),key=lambda c:(select.priority(c['settings']),-c['epoch'])),
            'Wrong checkpoint selection')
    read(folder/f"round-{item['epoch']}.json",item['source'])
    require(set(REPLAY)==set(data.REPLAY),'Missing camera parts')
    return item


def protocol():
    return dict(decision=DECISION,inputs=REPLAY,primary=PRIMARY,code=fingerprint(Path(__file__).read_bytes()))


def predictions(scores,settings):
    outputs = select.apply(scores,settings)
    for name in ('guided_quiet','guided_review'):
        outputs[name+'_wide'] = extent(outputs[name],2.) if outputs[name] else None
    return outputs


def gather(results,output,states,settings):
    for r in results:
        key = r['key']
        require(key not in output,'Repeated camera exposure')
        states[r['state']] += 1
        output[key] = predictions(r['scores'],settings)


def run(root):
    data.clips.init()
    torch.set_num_threads(2)
    target = root/data.HOME/'replay'
    chosen = checked_policy(root)
    spec = select.fit.metadata(root)
    net = select.network(root,chosen['epoch'])
    plan = data.seal(target/'protocol.json',protocol())
    output,states,parts = {},Counter(),{}
    for part in data.REPLAY:
        name = target/(part+'.json')
        if name.exists():
            saved = read(name)
            require(saved['part']==part and saved['protocol']==plan,'Unrelated saved results')
            results = saved['rows']
        else:
            results = []
            for rows,tiles in data.read_batches(root,part,spec,select.fit.PLAN,REPLAY[part]):
                results.extend(select.batch(net,rows,tiles))
        source,_ = data.clips.read(root,part)
        require([r['key'] for r in results]==[r['digest'] for r in source],'Exposure or order changed')
        parts[part] = data.seal(name,dict(protocol=plan,part=part,rows=results))
        gather(results,output,states,chosen['settings'])
        print(part,len(results),flush=True)
    print(data.seal(target/'predictions.json',dict(protocol=plan,parts=parts,states=dict(states),
                                                   predictions=output)))


def verify(root,pin):
    require(isinstance(pin,str) and re.fullmatch('[a-f0-9]{64}',pin),'Sealed predictions required')
    folder = root/data.HOME/'replay'
    record = read(folder/'predictions.json',pin)
    require(read(folder/'protocol.json',record['protocol'])==protocol(),'Wrong experiment')
    chosen = checked_policy(root)
    require(set(record['parts'])==set(REPLAY),'Incomplete camera set')
    output,states = {},Counter()
    for part,sha in record['parts'].items():
        rec = read(folder/(part+'.json'),sha)
        require(rec['part']==part and rec['protocol']==record['protocol'],'Different camera outputs')
        gather(rec['rows'],output,states,chosen['settings'])
    require(record['predictions']==output and record['states']==states,'Changed summarized locations')
    return output,dict(states)


def score(root,pin):
    from scripts import fire_sprout_sizes as sizes, fire_plume_metrics as metrics
    output,states = verify(root,pin)
    assessment = dict(primary=PRIMARY,predictions=pin,states=states,metrics=metrics.score(root,output),
                      sizes=sizes.score(root,output),
                      evaluators=[fingerprint(Path(m.__file__).read_bytes()) for m in (metrics,sizes)])
    print(data.seal(root/data.HOME/'replay'/'assessment.json',assessment))


if __name__=='__main__':
    os.umask(0o077)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('root',type=Path)
    parser.add_argument('--score',metavar='SHA256')
    args = parser.parse_args()
    if args.score is None:
        run(args.root.resolve())
    else:
        score(args.root.resolve(),args.score)
