"""Check the *already opened* no-smoke controls against exact public archive annotations."""
import argparse
import os
from pathlib import Path
from urllib.parse import unquote
from zipfile import crc32

from scripts import fire_external_fetch as archive, fire_pair_data as meta, fire_peak_score as score
from scripts.fire_cite_localize import annotation
from scripts.fire_semantic_inputs import digest,load,require,store

REPLAY = '5744f4c37fa76ee13217e2e79d955a0c6e2d1a90a5180b21e910f112a4454c91'


def inventory(root,old):
    frozen = load(old/'results.json',REPLAY)['results']
    facts = load(root/'样本库/labels/all_boxes.json',meta.LABELS['all_boxes.json'])
    raw = root/'首烟与连续值守实测-0130/人工核验'
    roster = {}
    for k,(record,pics,votes,_) in score.clock.opened(raw).items():
        if record['role']!='no_smoke':
            continue
        for j,(f,p,v) in enumerate(zip(record['frames'],pics,votes,strict=True)):
            frame = Path(f['frame'])
            name = 'pyronear2025/data/'+str(frame.parent/'labels'/frame.with_suffix('.txt').name)
            original = unquote(f['original'])
            require(len(frame.parts)==3 and frame.parts[0] in ('train','val')
                    and frame.parts[1]==record['name'] and name not in roster
                    and frame.suffix=='.jpg' and Path(original).name==original
                    and int(original[:10])==f['epoch'] and p['sha256']==v['sha256'],
                    'Unexpected control exposure')
            ref = record['name']+'/'+Path(original).stem
            source = v['temporal']
            picks = {}
            for tag in ('existing','early','first_change'):
                extra = frozen[tag]['extra'].get(f'camera/{k}/{j}')
                require(not (source['response'] and extra),'Duplicate trigger')
                if source['response'] or extra:
                    picks[tag] = (source if source['response'] else extra)['box']
            roster[name] = dict(scene=k,at=f['epoch'],image=p['sha256'],file=p['file'],
                                original=ref,source_box=bool(facts.get(ref)),picks=picks)
    require(len(roster)==806 and len({r['scene'] for r in roster.values()})==10
            and len({r['original'] for r in roster.values()})==806,'Wrong control set')
    return raw,roster


def runs(directory,targets):
    """Use a single range for adjacent selected ZIP entries, never skip across other members."""
    members = sorted(directory,key=lambda m:m.header_offset)
    seen = set()
    spans = []
    for j,m in enumerate(members):
        if m.filename not in targets:
            continue
        require(m.filename not in seen and 0<m.file_size<=32768 and m.compress_type in (0,8)
                and 0<m.compress_size<=32768 and not m.flag_bits&1,'Invalid annotation member')
        seen.add(m.filename)
        end = members[j+1].header_offset if j+1<len(members) else archive.DIRECTORY
        require(0<end-m.header_offset<=m.compress_size+512,'Ambiguous member range')
        if not spans or m.header_offset!=spans[-1][1]:
            spans.append([m.header_offset,end,[m]])
        else:
            spans[-1][1] = end
            spans[-1][2].append(m)
    return spans


def acquire(raw,folder,targets,download):
    folder.mkdir(mode=0o700,exist_ok=True)
    require(not folder.is_symlink() and (raw/'archive-central.zip.tail').is_file(),'Local archive missing')
    labels = {}
    with archive.archive(raw) as src:
        spans = runs(src.infolist(),targets)
        for i,(start,end,items) in enumerate(spans):
            path = folder/f'{start}-{end}.partzip'
            require(not path.is_symlink(),'Unexpected link')
            if path.is_file():
                blob = path.read_bytes()
            else:
                require(download,'Missing local label segment')
                blob = archive.request(raw,start,end)
            require(len(blob)==end-start,'Truncated annotation range')
            original = src.fp
            try:
                src.fp = archive.Segment(start,blob)
                for m in items:
                    buf = src.read(m)
                    require(len(buf)==m.file_size and crc32(buf)==m.CRC,'Changed annotation')
                    boxes = [annotation(line) for line in buf.splitlines() if line.strip()]
                    require(boxes,'Empty annotation file')
                    labels[m.filename] = dict(sha=digest(buf),boxes=boxes)
            finally:
                src.fp = original
            if not path.exists():
                archive.save(path,blob)
            print('segment',i+1,'of',len(spans),'labels',len(labels),flush=True)
    return labels


def classify(row,boxes):
    # Empty is unknown. A coarse interval or a missing annotation is never a verified negative.
    return dict(archive=bool(boxes),reference=row['source_box'],
                overlaps={k:max((score.iou(b,r) for r in boxes),default=None)
                          for k,b in row['picks'].items()})


def summarize(rows):
    methods = {}
    for method in ('existing','early','first_change'):
        chosen = [r for r in rows if method in r['overlaps']]
        known = [x['overlaps'][method] for x in chosen if x['archive']]
        methods[method] = dict(prompts=len(chosen),annotated=len(known),
            aligned=sum(x>=.50 for x in known),overlapping=sum(x>0 for x in known),
            reference=sum(x['reference'] for x in chosen),
            unknown=sum(not x['reference'] and not x['archive'] for x in chosen))
    return dict(frames=len(rows),archive=sum(x['archive'] for x in rows),
                reference=sum(x['reference'] for x in rows),
                any_source=sum(x['archive'] or x['reference'] for x in rows),methods=methods)


def run(root,old,out,download):
    raw,targets = inventory(root,old)
    labels = acquire(raw,out/'labels',targets,download)
    rows = {k:classify(v,labels[k]['boxes'] if k in labels else []) for k,v in targets.items()}
    groups = {k:summarize([rows[m] for m,v in targets.items() if v['scene']==k])
              for k in sorted({r['scene'] for r in targets.values()})}
    totals = summarize(list(rows.values()))
    require([totals['methods'][m]['prompts'] for m in ('existing','early','first_change')]==[43,56,50],
            'Prompt counts changed')
    print('counts',totals,flush=True)
    return store(out/'controls.json',dict(replay=REPLAY,source=meta.LABELS['all_boxes.json'],
        archive=archive.CENTRAL_SHA,code=digest(Path(__file__).read_bytes()),targets=targets,
        labels=labels,rows=rows,groups=groups,totals=totals,training=False,release=False,
        field_evidence=False,labels_changed=False,acceptance=False))


if __name__=='__main__':
    p = argparse.ArgumentParser()
    for key in ('root','old','out'):
        p.add_argument(key,type=Path)
    p.add_argument('--download',action='store_true')
    a = p.parse_args()
    os.umask(0o077)
    print('controls',run(a.root.resolve(),a.old.resolve(),a.out.resolve(),a.download))
