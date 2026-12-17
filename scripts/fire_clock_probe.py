"""Frame-complete primary detection and PTS sampling phase diagnostics, offline only."""
import argparse
from concurrent.futures import ProcessPoolExecutor
from fractions import Fraction
from hashlib import sha256
from io import BytesIO
import json
from pathlib import Path

from scripts.fire_alert_video import MANIFEST, checked, save
from scripts.fire_alert_windows import PLAN, RESPONSES
from scripts.fire_clip_probe import archive_inputs

FILES = ('pos/testpos07.823.avi', 'neg/testneg07.813.avi')
RATES = (1, 2, 4)
THRESHOLD = .5
BLOCK = 50


def sample_sets(clock, time_base, rate):
    """All distinct starting-frame classes for a regular clock, with minimum intervals."""
    scale = Fraction(time_base)
    if (len(clock)<2 or scale<=0 or type(rate) is not int or rate<1
            or any(type(t) is not int for t in clock)):
        raise ValueError('Expected exact exposure times')
    step = clock[1]-clock[0]
    if step<=0 or any(b-a!=step for a,b in zip(clock,clock[1:])):
        raise ValueError('Phase classes require a uniform media clock')
    stride = next((n for n in range(1,len(clock)) if n*step*scale*rate>=1), len(clock))
    return [range(offset,len(clock),stride) for offset in range(stride)]


def evaluate(clock, time_base, rows):
    if len(rows)!=len(clock) or any(
            type(r['frame']) is not int or r['frame']!=i or r['pts']!=clock[i]
            or type(r['primary']) is not float or not 0<=r['primary']<=1
            for i,r in enumerate(rows)):
        raise ValueError('Invalid frame ledger')
    hits = {r['frame'] for r in rows if r['primary']>=THRESHOLD}
    data = dict(frames=len(rows), peak=max(r['primary'] for r in rows), hits=sorted(hits), rates={})
    for hz in RATES:
        classes = sample_sets(clock,time_base,hz)
        counts = [sum(i in hits for i in seq) for seq in classes]
        data['rates'][str(hz)] = dict(offset_hits=counts, seen=sum(n>0 for n in counts),
            missed=counts.count(0), stride=classes[0].step)
    return data


def record(entry, clock, previous, video, dest, pin):
    import cv2
    import os
    from PIL import Image
    from generic_agents.smoke_detector import _Detector, _decode
    from scripts.fire_bench import PRIMARY

    cv2.setNumThreads(1)
    key = entry['sha256']
    checked(video,key)
    model = None
    cap = cv2.VideoCapture(str(video))
    rows = []
    reference = {r['frame']:r for r in previous}
    try:
        for start in range(0,len(clock),BLOCK):
            target = dest/f'{key}-{start:05d}.json'
            receipt = target.with_suffix('.sha')
            end = min(start+BLOCK,len(clock))
            saved = None
            if receipt.exists():
                chunk = json.loads(checked(target,receipt.read_text()))
                if (chunk['key']!=key or chunk['plan']!=pin or len(chunk['rows'])!=end-start):
                    raise ValueError('Invalid checkpoint')
                saved = chunk['rows']
            for i in range(start,end):
                ok,bgr = cap.read()
                if not ok or bgr.shape[:2]!=(entry['height'],entry['width']):
                    raise ValueError('Unexpected frame')
                image = Image.fromarray(cv2.cvtColor(bgr,cv2.COLOR_BGR2RGB))
                image.thumbnail((1280,720))
                stream = BytesIO()
                image.save(stream,format='JPEG',quality=72,optimize=False)
                jpeg = stream.getvalue()
                tag = sha256(jpeg).hexdigest()
                if saved is None:
                    if model is None:
                        model = _Detector(os.environ['GA_SMOKE_PRIMARY_ONNX'],1280,PRIMARY)
                    score,box = model(_decode(jpeg))
                    row = dict(frame=i, pts=clock[i], sha=tag, primary=float(score), box=box)
                else:
                    row = saved[i-start]
                    if (row['frame'],row['pts'],row['sha'])!=(i,clock[i],tag):
                        raise ValueError('Mismatched checkpoint frame')
                if i in reference and (reference[i]['sha']!=tag or reference[i]['primary']!=row['primary']):
                    raise ValueError('Previous inference mismatch')
                rows.append(row)
            if saved is None:
                signature = save(target,dict(key=key,plan=pin,rows=rows[start:end]))
                save_receipt(receipt,signature)
            print(entry['file'],end,flush=True)
        if cap.read()[0]:
            raise ValueError('Unexpected extra frames')
    finally:
        cap.release()
    if set(reference)!=set(sample_sets(clock,entry['time_base'],2)[0]):
        raise ValueError('Reference timestamps changed')
    return evaluate(clock,entry['time_base'],rows)


def save_receipt(path, signature):
    pending = path.with_suffix('.partial')
    pending.write_text(signature)
    pending.replace(path)


def fixed_grid(times, origin, period):
    """First available exposure at or after each deadline, dropping skipped ticks."""
    if period <= 0 or origin < 0 or origin >= period:
        raise ValueError('Invalid grid')
    due = origin
    for index, stamp in enumerate(times):
        if stamp >= due:
            yield index
            due = origin + ((stamp - origin) // period + 1) * period


def compare(clock, time_base, result):
    """Pair by requested starting time, before quantizing it to an exposure."""
    stride = sample_sets(clock, time_base, 4)[0].step
    times = [(t - clock[0]) * Fraction(time_base) for t in clock]
    period = Fraction(1, 4)
    ratio = times[1] / period
    phases = ratio.denominator
    hits = set(result['hits'])
    rows = []
    for i in range(phases):
        origin = period * i / phases
        grid = list(fixed_grid(times, origin, period))
        if not grid:
            raise ValueError('Missing initial frame')
        minimum = range(grid[0], len(clock), stride)
        # Offline equal-count sensitivity check, requiring the finished clip length.
        matched = [grid[k * len(grid) // len(minimum)] for k in range(len(minimum))]
        rows.append(dict(start_ms=str(origin * 1000), first=grid[0],
                         minimum_frames=len(minimum), grid_frames=len(grid),
                         minimum=sorted(hits.intersection(minimum)),
                         grid=sorted(hits.intersection(grid)),
                         matched=sorted(hits.intersection(matched))))
    return dict(phases=rows, seen={mode: sum(bool(r[mode]) for r in rows)
                                   for mode in ('minimum', 'grid', 'matched')})


def compare_archive(archive, reference, dest, pin, report_pin, frozen=False):
    checked(dest / 'plan.json', pin)
    report = json.loads(checked(dest / 'report.json', report_pin))
    if report['plan'] != pin:
        raise ValueError('Unexpected inference plan')
    clips = {e['file']: (e, v) for e, v, _ in archive_inputs(archive, reference)}
    results = {}
    chain = sha256()
    for name in FILES:
        entry, video = clips[name]
        key = entry['sha256']
        checked(video, key)
        clock = json.loads(checked(archive / entry['pts_file'], entry['pts_sha256']))
        rows = []
        for start in range(0, len(clock), BLOCK):
            path = dest / f'{key}-{start:05d}.json'
            raw = checked(path, path.with_suffix('.sha').read_text())
            chain.update(sha256(raw).digest())
            chunk = json.loads(raw)
            if chunk['plan'] != pin or chunk['key'] != key:
                raise ValueError('Wrong checkpoint')
            rows.extend(chunk['rows'])
        result = evaluate(clock, entry['time_base'], rows)
        if report['results'][name] != result:
            raise ValueError('Inconsistent inference report')
        results[name] = compare(clock, entry['time_base'], result)
    if frozen and chain.hexdigest() != '284843cda234bfd74e8fb5a3f96dc97c6eeea8116127aa4d19086f5857a3c84f':
        raise ValueError('Unexpected frozen scores')
    return save(dest / 'cadence.json', dict(report=report_pin, ledger=chain.hexdigest(),
                                            period_ms=250, results=results))


def run(archive, reference, dest):
    import cv2
    import PIL
    import onnxruntime
    from generic_agents import smoke_detector
    from scripts.fire_bench import PRIMARY
    data = [(e,v,r) for e,v,r in archive_inputs(archive,reference) if e['file'] in FILES]
    if sorted(e['file'] for e,_,_ in data)!=sorted(FILES):
        raise ValueError('Missing archived videos')
    dest.mkdir(mode=0o700,parents=True,exist_ok=True)
    pin = save(dest/'plan.json',dict(manifest=MANIFEST,plan=PLAN,reference=RESPONSES,files=FILES,
        model=PRIMARY,threshold=THRESHOLD,rates=RATES,versions=[cv2.__version__,PIL.__version__,onnxruntime.__version__],
        code=[sha256(Path(name).read_bytes()).hexdigest() for name in (__file__,smoke_detector.__file__)]))
    jobs = {}
    with ProcessPoolExecutor(max_workers=2) as pool:
        for entry,video,old in data:
            pts = (archive/entry['pts_file']).resolve()
            if not pts.is_relative_to(archive):
                raise ValueError('Invalid timestamp file')
            clock = json.loads(checked(pts,entry['pts_sha256']))
            if len(clock)!=entry['decoded_frames']:
                raise ValueError('Incomplete timestamps')
            sample_sets(clock,entry['time_base'],1)
            jobs[entry['file']] = pool.submit(record,entry,clock,old,video,dest,pin)
        result = {name:job.result() for name,job in jobs.items()}
    report_pin = save(dest/'report.json',dict(plan=pin,results=result))
    print(report_pin)
    print(compare_archive(archive, reference, dest, pin, report_pin))


if __name__=='__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ('archive','reference','output'):
        parser.add_argument(name,type=Path)
    parser.add_argument('--compare', action='store_true', help='Read the sealed original scores only')
    args = parser.parse_args()
    paths = args.archive.resolve(), args.reference.resolve(), args.output.resolve()
    if args.compare:
        print(compare_archive(*paths,
                             'fba4cd555adfdb53060b112e4745adc2187db5e3a026aab027c5feeb7ca63037',
                             '8160cd72d02f3104d210a329fc0fbd58a7e22c0ef854786f91db98bce9feda57',
                             frozen=True))
    else:
        run(*paths)
