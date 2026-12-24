"""Compare fixed stream partitions on one machine, using the real local inference workers."""
import argparse
from concurrent.futures import ProcessPoolExecutor, ThreadPoolExecutor
from contextlib import ExitStack
import json
from multiprocessing import get_context
import os
from pathlib import Path
from time import perf_counter

from scripts import fire_backdrop_capacity as baseline
from scripts.fire_onset import fingerprint, read, require

REFERENCE = '8433de97e9a094f7be98e883b463e1414b7989902c8dc8610dd6aa605c376932'


def owners(slots, count, index):
    require(1 <= count <= slots and 0 <= index < count, 'Invalid partition')
    return range(index, slots, count)


def _prepare(samples, pin, config, count, index):
    global measure, assigned
    baseline.check.cv2.setNumThreads(1)
    assigned = owners(baseline.SLOTS,count,index)
    measure = baseline.measurements(samples,pin,config,assigned)
    return os.getpid()


def _wave(wave, schedule, start):
    jobs = [(n,t) for t,n in schedule if n in assigned]
    with ThreadPoolExecutor(baseline.WORKERS) as pool:
        runs = [pool.submit(measure,n,wave,t,start) for n,t in jobs]
        return os.getpid(), [f.result() for f in runs]


def checked(records, expected, slots):
    fields = ('slot','wave','clip','ready','changed','alerts','decisions','alarm_times')
    def identity(r):
        return tuple(r[k] for k in fields)
    require(len(records)==len(expected)==len(slots), 'Wrong partition size')
    require(sorted(r['slot'] for r in records)==sorted(slots), 'Incomplete or repeated stream')
    require(sorted(map(identity, records))==sorted(map(identity, expected)), 'Replay diverged')
    for r in records:
        require(0 <= r['ready'] <= r['started'] <= r['done'] < float('inf'), 'Invalid clock')
        require(r['differences']==r['recovered']==0, 'Decision changed or provider recovered')


def summary(records):
    result = baseline.summarize(records)
    late = [r for r in records if r['done']-r['ready'] > 60]
    result.update(late=len(late),late_alert_frames=sum(r['alerts'] for r in late))
    if all('alarm_times' in r for r in records):
        for r in records:
            require(len(r['alarm_times']) == r['alerts'] and
                    all(0 <= t <= r['ready'] for t in r['alarm_times']), 'Bad alarm clock')
        result['alarm_frames_over_30s'] = sum(r['done']-t > 30 for r in records for t in r['alarm_times'])
        result['batches_over_30s'] = sum(r['done']-r['ready'] > 30 for r in records)
    return result


def run(root, out, count):
    require(count in (1,2,3), 'Use one to three local partitions')
    config = baseline.processor('coreml')
    samples = baseline.archive(root)
    prior = root/baseline.check.DIRECTORY/baseline.REFERENCE_DIR/'连续五批'
    ref = read(prior/'summary.json', REFERENCE)
    protocol = read(prior/'protocol.json',ref['protocol'])
    require(protocol['index']==baseline.INDEX and protocol['inference']==baseline.inference_files()
            and protocol['processor']=='coreml', 'Reference is from a different pipeline')
    timing = (prior/'timing.jsonl').read_bytes()
    require(fingerprint(timing)==ref['timing'],'Reference changed')
    rows = [json.loads(line) for line in timing.splitlines()]
    require(len(rows)==baseline.SLOTS*baseline.WAVES,'Wrong reference size')
    out.mkdir(mode=0o700,parents=True,exist_ok=False)
    seal = baseline.check.seal
    from generic_agents import smoke_detector, smoke_fixed_view, fire_compute, fire_visibility
    pin = seal(out/'protocol.json',dict(partitions=count, workers=baseline.WORKERS,
        pipeline={m.__name__:fingerprint(Path(m.__file__).read_bytes())
                  for m in (smoke_detector, smoke_fixed_view, fire_compute, fire_visibility)},
        models=[baseline.check.PRIMARY,baseline.check.SECONDARY],
        code=[fingerprint(Path(p).read_bytes()) for p in (__file__,baseline.__file__)],
        processor='coreml',slots=baseline.SLOTS,waves=baseline.WAVES,reference=REFERENCE,
        inference=baseline.inference_files(),
        sources=[s[0] for s in samples]))
    records = []
    with ExitStack() as stack, (out/'timing.jsonl').open('x') as log:
        pools = [stack.enter_context(ProcessPoolExecutor(1,mp_context=get_context('spawn')))
                 for _ in range(count)]
        prepared = [p.submit(_prepare,samples,pin,config,count,i) for i,p in enumerate(pools)]
        pids = [f.result() for f in prepared]
        require(len(set(pids))==count, 'Worker identities collided')
        # No model has been loaded yet. All child processes share the monotonic time base.
        start = perf_counter()
        try:
            for wave in range(baseline.WAVES):
                expected = [r for r in rows if r['wave']==wave+1]
                schedule = sorted((samples[n%len(samples)][1][5*wave+4][1], n)
                                  for n in range(baseline.SLOTS))
                jobs = [p.submit(_wave,wave,schedule,start) for p in pools]
                for i,f in enumerate(jobs):
                    pid, reply = f.result()
                    require(pid==pids[i], 'Lost worker history')
                    partition = owners(baseline.SLOTS,count,i)
                    checked(reply,[r for r in expected if r['slot'] in partition],partition)
                    for row in reply:
                        log.write(json.dumps({**row,'partition':i})+'\n')
                    records.extend(reply)
                log.flush()
                current = records[-baseline.SLOTS:]
                checked(current,expected,range(baseline.SLOTS))
                wave_result = summary(current)
                seal(out/f'wave-{wave+1}.json',wave_result)
                print(wave+1,round(wave_result['last'],2),wave_result['within_minute'],
                      wave_result['late'],flush=True)
        finally:
            for f in [p.submit(baseline.check.worker.close_workers) for p in pools]:
                f.result()
    result = summary(records)
    result.update(protocol=pin, timing=fingerprint((out/'timing.jsonl').read_bytes()))
    print(seal(out/'summary.json',result))


if __name__ == '__main__':
    os.umask(0o077)
    baseline.check.cv2.setNumThreads(1)
    cli = argparse.ArgumentParser()
    cli.add_argument('root',type=Path)
    cli.add_argument('out',type=Path)
    cli.add_argument('--partitions',type=int,choices=[1,2,3],required=True)
    args = cli.parse_args()
    run(args.root.resolve(),args.out.resolve(),args.partitions)
