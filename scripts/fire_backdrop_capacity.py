"""Cold, five-wave smoke pipeline measurement. No network, task DB or field device."""
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timedelta, timezone
import json
import math
import os
from pathlib import Path
import sys
from time import perf_counter, sleep

from scripts import fire_backdrop_check as check
from scripts.fire_onset import read, require, fingerprint
from generic_agents.fire_media_clock import Capture, Timeline

INDEX = '6f1a45f6aa0e08fb65577243539c3fbe70fad8df1b32598ec5a7069bb93ad98d'
SLOTS = 295
WORKERS = 4
WAVES = 5
PRIOR_VIEW = '3685cf40b3059af9b39100f10ea1a20d0ad61341ec825430644af0b947f72609'
STABLE_VIEW = '5f14e4d582405cb7049d0c538b05f2d3fa3b46f1e69c497cb41155ccc6b29bfa'
PRIOR_WORKER = 'aa7c0a4026a69fb9413203774fbe23c316f0fd4925ae95be4dd6ab839b33d562'
PAIRED_WORKER = '1c062c1c0c89f1e47974c48a60d1d731e8e83beb632c1cb15e7cf8865d467ed5'


def inference_files():
    return [fingerprint(Path(p).read_bytes()) for p in (
        check.__file__,check.fire_backdrop.__file__,check.fire_temporal.__file__,check.worker.__file__)]


def archive(root):
    """Use only FIRESENSE. Match timestamps and encoded bytes to the CPU replay."""
    base = root/check.DIRECTORY
    index = read(base/'results.json', INDEX)
    plan = read(base/'plan.json', index['plan'])
    require(plan['models'] == [check.PRIMARY, check.SECONDARY], 'Model versions differ')
    expected = list(plan['code'])
    code = inference_files()
    # View stability metadata was added for pre-alarm review. Before accepting
    # this exact revision, compare the original four decisions on all samples.
    if expected[1] == PRIOR_VIEW and code[1] == STABLE_VIEW:
        expected[1] = STABLE_VIEW
    # The optional adjacent-frame comparison is off in the five-frame load
    # test. Still require the full CPU replay below for this exact revision.
    if expected[3] == PRIOR_WORKER and code[3] == PAIRED_WORKER:
        expected[3] = PAIRED_WORKER
    require(expected==code, 'Inference versions differ')
    result = []
    for clip in check.clips(root):
        if clip['name'] not in ('vehicle','grass') and not clip['name'].startswith(('testpos','testneg')):
            continue
        check.checked(clip['path'],clip['sha'])
        cpu = read(base/index['plan']/(clip['sha']+'.json'), index['files'][clip['name']])
        require(cpu['source']==clip['sha'] and cpu['plan']==index['plan'], 'Wrong CPU baseline')
        rows = []
        for (i,t,raw), ref in zip(check.frames(clip), cpu['data'], strict=True):
            require(ref['sha']==fingerprint(raw) and ref['frame']==i and ref['at']==round(t*1e6)/1e6,
                    'Invalid sample clock')
            if len(rows)<5*WAVES:
                rows.append((i,t,raw,ref))
        require(len(rows)==5*WAVES, 'Short capture')
        result.append((clip['name'],rows))
    require(len(result)==11, 'Incomplete clip set')
    if code != plan['code']:
        recheck_cpu(result)
    return result


def summarize(records):
    def rank(values, p):
        return sorted(values)[math.ceil(len(values)*p)-1]
    done = [r['done'] for r in records]
    return dict(batches=len(records), within_minute=sum(t<=60 for t in done), last=max(done),
                p95_latency=rank([r['done']-r['ready'] for r in records],.95),
                p95_queue=rank([r['started']-r['ready'] for r in records],.95),
                p95_service=rank([r['done']-r['started'] for r in records],.95),
                changed=sum(r['changed'] for r in records), alerts=sum(r['alerts'] for r in records),
                differences=sum(r['differences'] for r in records),
                recovered=sum(r['recovered'] for r in records))


def processor(provider):
    require(provider in ('cpu','coreml'), 'Unknown processor')
    config = {k:os.environ[k] for k in ('GA_SMOKE_PRIMARY_ONNX','GA_SMOKE_SECONDARY_ONNX')}
    config.update(GA_SMOKE_PROVIDER=provider,GA_SMOKE_PRIMARY_SHA256=check.PRIMARY,
                  GA_SMOKE_SECONDARY_SHA256=check.SECONDARY)
    return config


def decision_hash(predictions, history, context):
    """Exclude only the per-run binding, after independently checking it."""
    binding = check.fire_temporal.signature(context,context['_segment']['segment'])
    require(history.get('binding') == binding, 'Unexpected temporal scope')
    state = {k:v for k,v in history.items() if k!='binding'}
    return fingerprint(json.dumps([predictions,state],sort_keys=True,
                                  separators=(',',':'),allow_nan=False).encode())


def measurements(samples, pin, config, slots):
    windows = {n:dict(segment=f'local-{n}',batch=0) for n in slots}
    clocks = {n:Timeline() for n in windows}
    epoch = datetime(2020,1,1,tzinfo=timezone.utc)

    def measure(slot, wave, ready, start):
        delay = start+ready-perf_counter()
        if delay>0:
            sleep(delay)
        started = perf_counter()-start
        name, rows = samples[slot%len(samples)]
        part = rows[5*wave:5*wave+5]
        window = windows[slot]
        require(window['batch'] == wave, 'Repeated or missing capture batch')
        window['batch'] += 1
        batch = Capture()
        for i,t,raw,_ in part:
            batch.append((epoch+timedelta(seconds=t),raw))
            batch.media.append((round(t*1e6),i+1))
        context = dict(scope_id=pin,source_id=str(slot),view_id='fixed',threshold=.5,_segment=window)
        clocks[slot].before(batch,window)
        predictions = check.worker.analyze(sys.executable,config,batch,context)
        window['history'] = predictions[-1].pop('_next_window',{})
        clocks[slot].after(batch,predictions,window)
        require(not any(clocks[slot].data[k] for k in ('missing','gaps','resets')), 'Clock break')
        diff = 0
        for (_,_,_,ref),pred in zip(part,predictions,strict=True):
            require(not pred.get('comparison_failed') and pred['secondary_score'] is not None,
                    'Incomplete decision')
            diff += (ref['alarm'],ref['changed'],ref['follow'],ref['visibility']) != (
                pred['alarm'],pred.get('view_changed',False),pred['follow_up'],pred['visibility'])
        decisions = decision_hash(predictions,window['history'],context)
        return dict(slot=slot,wave=wave+1,clip=name,ready=ready,started=started,done=perf_counter()-start,
                    decisions=decisions,alarm_times=[item[1] for item,p in zip(part,predictions,strict=True) if p['alarm']],
                    differences=diff,changed=sum(bool(x.get('view_changed')) for x in predictions),
                    alerts=sum(x['alarm'] for x in predictions),
                    recovered=sum(bool(x.get('compute_recovered')) for x in predictions))

    return measure


def recheck_cpu(samples):
    slots = range(len(samples))
    measure = measurements(samples,INDEX,processor('cpu'),slots)
    try:
        with ThreadPoolExecutor(WORKERS) as pool:
            for wave in range(WAVES):
                jobs = [pool.submit(measure,n,wave,0,perf_counter()) for n in slots]
                for job in jobs:
                    row = job.result()
                    require(not row['recovered'] and not row['differences'],'CPU reference changed')
    finally:
        check.worker.close_workers()


def run(root, out, provider):
    config = processor(provider)
    samples = archive(root)
    out.mkdir(mode=0o700,parents=True,exist_ok=False)
    pin = check.seal(out/'protocol.json',dict(index=INDEX,processor=provider,slots=SLOTS,workers=WORKERS,
        waves=WAVES,code=fingerprint(Path(__file__).read_bytes()),inference=inference_files(),
        sources=[s[0] for s in samples]))
    measure = measurements(samples, pin, config, range(SLOTS))
    records = []
    try:
        start = perf_counter()
        with ThreadPoolExecutor(WORKERS) as pool, (out/'timing.jsonl').open('x') as log:
            for wave in range(WAVES):
                order = sorted((samples[n%len(samples)][1][wave*5+4][1],n) for n in range(SLOTS))
                pending = [pool.submit(measure,n,wave,t,start) for t,n in order]
                for future in as_completed(pending):
                    row = future.result()
                    log.write(json.dumps(row)+'\n')
                    log.flush()
                    records.append(row)
                wave_result = summarize(records[-SLOTS:])
                check.seal(out/f'wave-{wave+1}.json',wave_result)
                print(wave+1,round(wave_result['last'],2),wave_result['within_minute'],
                      wave_result['differences'],wave_result['recovered'],flush=True)
    finally:
        check.worker.close_workers()
    result = summarize(records)
    result.update(protocol=pin, timing=fingerprint((out/'timing.jsonl').read_bytes()))
    return check.seal(out/'summary.json',result)


if __name__=='__main__':
    os.umask(0o077)
    check.cv2.setNumThreads(1)
    print(run(Path(sys.argv[1]).resolve(),Path(sys.argv[2]).resolve(),sys.argv[3]))
