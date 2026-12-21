"""Compare all local smoke proposals with the same model seeing only the best proposal."""
from concurrent.futures import ProcessPoolExecutor, as_completed
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import sys
from unittest.mock import patch

from scripts import fire_bench_report as seq, fire_tube_boxes as detector
from scripts.fire_cite_archive import check
from scripts.fire_occurrence_source import digest, publish, verified_json

PLAN = '4ad2db8b0dba60b3c572c8062033e5bb35b9978c373b3cb439dc1325ed4bebf0'
INPUTS = '36cbdd91a449db9abc95f0be32805f9a944829096cc481931c5fefa9572e809a'
BOXES = '598230f41ad415175cc7d49631fb65d7c6743aa5194bd0713541a24294026f78'
WINDOW = 20


def init(weight):
    import temporal_model.core
    import onnxruntime as ort
    from temporal_model.core.onnx_model import OnnxTemporalModel
    tree = hashlib.sha256()
    for path in sorted(Path(temporal_model.core.__file__).parent.glob('*.py')):
        tree.update(path.name.encode())
        tree.update(hashlib.sha256(path.read_bytes()).digest())
    check(tree.hexdigest()==seq.TEMPORAL_CODE and digest(weight.read_bytes())==seq.TEMPORAL_MODEL,
          'Unverified temporal runtime')
    session = ort.InferenceSession
    settings = ort.SessionOptions()
    settings.intra_op_num_threads = 2
    settings.inter_op_num_threads = 1
    settings.add_session_config_entry('session.intra_op.allow_spinning','0')
    def cpu(*args,**kwargs):
        return session(*args,sess_options=settings,**kwargs)
    global model
    with patch.object(ort,'InferenceSession',cpu):
        model = OnnxTemporalModel.from_package(weight,embedding_cache_size=200)
    check(model._cfg['infer']==detector.INFER and model._cfg['classifier']['max_frames']==WINDOW,
          'Different box protocol')


def boxes_for(row, mode):
    if mode=='all':
        return row['boxes']
    check(mode=='peak','Unexpected candidate policy')
    if row['score']>=detector.INFER['confidence_threshold'] and row['peak']:
        return [dict(score=row['score'],box=row['peak'])]
    return []


def support(raw, frames, entries):
    """Map padded slots back to unique real evidence. Never treat padding as a second sighting."""
    meta = raw['preprocessing']
    check(not meta['num_truncated'] and meta['num_frames_input']==len(frames), 'Window changed')
    pad = set(meta['padded_frame_indices'])
    valid = [i for i in range(len(frames)+len(pad)) if i not in pad]
    check(len(valid)==len(frames), 'Invalid synthetic slots')
    records = {v['frame_idx']:v for v in entries if not v['is_gap'] and v['bbox']}
    seen = set()
    latest = None
    for index,slot in enumerate(valid):
        if slot not in records:
            continue
        seen.add(frames[index]['sha'])
        if index==len(frames)-1:
            x,y,w,h = records[slot]['bbox']
            latest = [max(0,x-w/2),max(0,y-h/2),min(1,x+w/2),min(1,y+h/2)]
    return len(seen),latest


def evaluate(frames, rows, mode):
    from temporal_model.core import Detection, FrameDetections
    candidates = {}
    for i,(frame,row) in enumerate(zip(frames,rows,strict=True)):
        found = []
        for item in boxes_for(row,mode):
            x,y,r,b = item['box']
            found.append(Detection(class_id=0,cx=(x+r)/2,cy=(y+b)/2,w=r-x,h=b-y,confidence=item['score']))
        candidates[frame.frame_id] = FrameDetections(frame_idx=i,frame_id=frame.frame_id,
                                                     timestamp=frame.timestamp,detections=found)
    check(len(candidates)==len(rows), 'Frame identifier reused')
    out = model.predict(frames,frame_detections=candidates)
    detail = out.details
    threshold = detail['decision']['threshold']
    check(detail['decision']['aggregation']=='logistic' and threshold==model.logistic_threshold,
          'Classifier rule changed')
    positives = []
    for tube in detail['tubes']['kept']:
        if tube['probability']>=threshold:
            count,box = support(detail,rows,tube['entries'])
            positives.append(dict(probability=tube['probability'],distinct=count,current=box))
    check(bool(positives)==bool(out.is_positive), 'Inconsistent temporal decision')
    return sorted(positives,key=lambda hit:-hit['probability'])


def packet(folder, view, key, locations, destination, run):
    from temporal_model.core.protocol import Frame
    path = destination/(key+'.json')
    rows = locations['rows']
    check(key==locations['key'] and locations['plan']==PLAN,'Merged streams')
    for meta,row in zip(view['frames'],rows,strict=True):
        check(meta['sha']==row['sha'] and meta['t']==row['t'],'Prediction clock mismatch')
    if path.exists():
        saved = json.loads(path.read_bytes())
        check(digest(detector.bench.encode(saved['value']))==saved['digest']
              and saved['value']['run']==run and saved['value']['key']==key
              and len(saved['value']['rows'])==len(rows),'Invalid checkpoint')
        for meta in view['frames']:
            detector.read(folder,meta)
    else:
        results,history = [],[]
        for i,meta in enumerate(view['frames']):
            history.append(Frame(frame_id=meta['file'],image_bytes=detector.read(folder,meta),
                                 timestamp=datetime.fromtimestamp(meta['t'],timezone.utc)))
            history = history[-WINDOW:]
            recent = rows[i+1-len(history):i+1]
            peak = evaluate(history,recent,'peak')
            multi = (peak if all(boxes_for(r,'peak')==r['boxes'] for r in recent)
                     else evaluate(history,recent,'all'))
            results.append(dict(t=meta['t'],peak=peak,all=multi))
        value = dict(key=key,run=run,rows=results)
        publish(path,dict(value=value,digest=digest(detector.bench.encode(value))))
    return key,detector.dict_digest(path)


def verified(root):
    base = root/'boxes'
    meta = verified_json(base/'plan.json',PLAN)
    check(meta['input']==INPUTS and meta['code']==detector.dict_digest(Path(detector.__file__))
          and meta['benchmark']==detector.bench._pin(),'Detector changed')
    inputs = verified_json(base/'inputs.json',INPUTS)
    index = verified_json(base/'index.json',BOXES)
    check(index['plan']==PLAN and index['views'].keys()==inputs.keys(),'Missing views')
    return inputs,{k:verified_json(base/(k+'.json'),sha) for k,sha in index['views'].items()}


def replay(weight, short_dir, long_dir, root, workers):
    check(1<=workers<=4 and digest(weight.read_bytes())==seq.TEMPORAL_MODEL, 'Invalid model')
    inputs,locations = verified(root)
    dest = root/'temporal'
    dest.mkdir(mode=0o700,exist_ok=True)
    check(dest.resolve()==dest.absolute() and not dest.stat().st_mode&0o077,'Private directory required')
    publish(dest/'plan.json',dict(boxes=BOXES,engine=seq.TEMPORAL_CODE,weight=seq.TEMPORAL_MODEL,
                                  script=detector.dict_digest(Path(__file__)),history=WINDOW,
                                  modes=['peak','all'],same_frame_support=[1,2],acceptance=False,
                                  training=False,field_evidence=False))
    plan = detector.dict_digest(dest/'plan.json')
    views = {}
    with ProcessPoolExecutor(max_workers=workers,initializer=init,initargs=(weight,)) as pool:
        todo = [pool.submit(packet,(short_dir,long_dir)[v['slot']],v,key,locations[key],dest,plan)
                for key,v in inputs.items()]
        for task in as_completed(todo):
            key,sha = task.result()
            views[key] = sha
            if len(views)%10==0:
                print(len(views),flush=True)
    publish(dest/'index.json',dict(views=views,plan=plan))
    print('index',detector.dict_digest(dest/'index.json'))


if __name__=='__main__':
    os.umask(0o077)
    replay(*map(Path,sys.argv[1:5]),int(sys.argv[5]))
