"""Check the workbench background matcher on opened SDIS stills, independently of alarm delivery."""
from collections import Counter, defaultdict
from io import BytesIO
from pathlib import Path
import sys

from PIL import Image, ImageChops

from generic_agents import fire_history_scene as scene
from generic_agents.fire_watch_focus import auxiliary,compact
from generic_agents.smoke_sequence import _aligned
from scripts import fire_cue_history_sdis as archive
from scripts.fire_blind_infer import freeze
from scripts.fire_onset import fingerprint,require


def box(frame):
    # Use the actual primary/secondary detection, never a reprocessed crop proposal.
    if frame['primary'] >= .5:
        return compact(frame['primary_box'])
    return auxiliary(frame['secondary'],frame['anchor'],.5)


def displaced(raw,axis):
    with Image.open(BytesIO(raw)) as image:
        w,h = image.size
        moved = ImageChops.offset(image,round(w*.02) if axis=='horizontal' else 0,
                                  round(h*.02) if axis=='vertical' else 0)
        buf = BytesIO()
        moved.save(buf,'JPEG',quality=92)
    return scene.descriptor(buf.getvalue())


def earlier(frame,past):
    return [p for p in reversed(past) if p['label']=='clear' and p['date']<frame['date']
            and 0 < frame['timestamp']-p['timestamp'] <= 30*86400]


def run(root,out):
    from scripts.fire_blind_server import private_folder
    out.mkdir(mode=0o700,parents=True,exist_ok=False)
    private_folder(out)
    frames = archive.records(root.resolve())
    seen,cases,counts = defaultdict(list),[],defaultdict(Counter)
    for row in sorted(frames,key=lambda r:(r['timestamp'],r['key'])):
        past = seen[row['partner'],row['site'],row['view']]
        require(not past or past[-1]['timestamp'] < row['timestamp'],'Ambiguous time')
        area = box(row)
        total = counts[row['label']]
        total['frames'] += 1
        if area:
            total['small_raw_detection'] += 1
            history = earlier(row,past)[:64]
            hits = [p for p in history if box(p) and _aligned(area,box(p),.4)]
            total['prior_clear'] += bool(history)
            total['aligned_boxes'] += bool(hits)
            raw = archive.original(root,row)
            current = scene.descriptor(raw)
            require(current is not None,'Unsupported photograph')
            matched = []
            dates,backgrounds = set(),set()
            for item in hits[:8]:
                if item['date'] in dates:
                    continue
                old = scene.descriptor(archive.original(root,item))
                if scene.comparable(current,old,area,box(item)) and old[2] not in backgrounds:
                    dates.add(item['date'])
                    backgrounds.add(old[2])
                    matched.append(item['key'])
                    if len(matched)==2:
                        break
            total['one_or_more'] += bool(matched)
            total['two'] += len(matched)==2
            # Shift the scene, keeping the coordinates fixed. These are synthetic probes.
            shifted = []
            for axis in ('horizontal','vertical'):
                if scene.comparable(current,displaced(raw,axis),area,area):
                    shifted.append(axis)
                total['shift_trials'] += 1
            total['shift_accepted'] += len(shifted)
            cases.append(dict(key=row['key'],matches=matched,accepted_shifts=shifted))
        past.append(row)
    pin = freeze(out/'cases.json',dict(cases=cases))
    report = dict(cases=pin,counts=dict(counts),predictions=archive.PREDICTIONS,
                  sources={f.name:fingerprint(f.read_bytes()) for f in
                           (Path(__file__),Path(scene.__file__),Path(archive.__file__))},
                  known_disposition_times=False,actual_dispatch=False,training=False,acceptance=False)
    print(freeze(out/'report.json',report))
    print(report['counts'])


if __name__=='__main__':
    run(*map(Path,sys.argv[1:]))
