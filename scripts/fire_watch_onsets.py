"""Recover same-view onset windows from ten previously opened development clocks.

The primary clips never cross a repeated time. A separate comparison retains
the first exposure at each time and leaves all CVAT offsets on native indices.
All pictures are historical, including those without a smoke annotation.
"""
from hashlib import sha256
from pathlib import Path
import sys

from scripts import fire_watch_clips as prior
from scripts.fire_blind_infer import check, digest, freeze
from scripts.fire_projectx_clock import CLOCK_PIN, INDEX, prepare, read, save, ticks

FIXED = '7ab01ed788b0fde370b9457fd6d5961d71f1d0239ad0ceb0e0018f6d5e6182b2'
SPAN = 60_000
RULES = dict(before_ms=SPAN, after_ms=SPAN, step_ms=6000, reset_ms=2000,
             shifts='native-minus-offset', require_all_offsets=True, clips='strict',
             supplemental='first_at_same_time', right_edge='first_at_or_after_limit',
             prior_images_only=True, mask_bottom=26)


def interval(item, *, deduplicate=False):
    """Find one segment bracketing every possible first label, with context on both sides."""
    rows = item['frames']
    first, delta = item['first'], item['delta']
    last = first + delta
    check(0 <= delta <= 7 and first == min(item['labels']) and 0 < first <= last < len(rows),
          'Inconsistent first annotation')

    def boundary(i, j):
        if i < delta or j >= item['count']:
            return 'outside_labels'
        if not rows[i][2] or not rows[j][2]:
            return 'outside_opened_window'
        a, b = rows[i][1], rows[j][1]
        if not a or not b:
            return 'missing_clock'
        if a[1] != b[1]:
            return 'pose_changed'
        gap = 10*(ticks(b[0])-ticks(a[0]))
        if gap <= 0:
            return 'clock_reversed' if gap < 0 else 'same_time'
        if gap > RULES['step_ms']:
            return 'gap_over_limit'
        return None

    def elapsed(i, j):
        return 10*(ticks(rows[j][1][0])-ticks(rows[i][1][0]))

    for j in range(first+1, last+1):
        reason = boundary(j-1, j)
        if reason:
            return dict(indices=[], reason='onset_'+reason, at=j)
    # Do not displace a possible onset onto a different native frame.
    if deduplicate and boundary(first-1, first)=='same_time':
        return dict(indices=[], reason='onset_same_time', at=first)
    start, end = first, last
    while True:
        left = boundary(start-1, start)
        if left and not (deduplicate and left=='same_time'):
            break
        if elapsed(start-1, first) > SPAN:
            left = 'window'
            break
        start -= 1
    while elapsed(last, end) < SPAN:
        right = boundary(end, end+1)
        if right and not (deduplicate and right=='same_time'):
            break
        end += 1
    else:
        right = 'window'
    indices = [start]
    repeated = []
    for j in range(start+1, end+1):
        if deduplicate and boundary(indices[-1], j)=='same_time':
            repeated.append(j)
        else:
            check(not boundary(indices[-1], j), 'Invalid step after same-time exclusion')
            indices.append(j)
    if indices[0] >= first or indices[-1] <= last:
        return dict(indices=[], reason='no_bracketing_context', left=left, right=right)
    before, after = elapsed(start, first), elapsed(last, indices[-1])
    return dict(indices=indices, repeated=repeated, left=left, right=right,
                before_ms=before, after_ms=after, full_minute=after >= SPAN)


def make_plan(items, fixed):
    check(all(fixed[k] is False for k in prior.OFFLINE), 'Unexpected comparison')
    fixed_pixels = {f['sha256'] for clip in fixed['clips'].values() for f in clip['frames']}
    fixed_indices = {(clip['source'],f['i']) for clip in fixed['clips'].values() for f in clip['frames']}
    windows = {}
    for item in items:
        name = item['name']
        strict = interval(item)
        extra = interval(item, deduplicate=True)
        for window in (strict, extra):
            indices = window['indices']
            window['overlap'] = dict(opened_clock=len(indices), thumbnail_frame=item['thumb'] in indices,
                                     fixed_frames=sum((name,i) in fixed_indices for i in indices),
                                     fixed_pixels=sum(item['frames'][i][2] in fixed_pixels for i in indices))
        windows[name] = dict(source=item['key'], video=item['raw'], clock=item['clock'], xml=item['xml'],
                             first=item['first'], delta=item['delta'], clips=strict, supplemental=extra)
    return dict(rules=RULES, windows=windows, fixed=FIXED, clocks=CLOCK_PIN, originals=INDEX,
                opened=prior.OPENED, independent_fires_added=0, **prior.OFFLINE)


def collect(items, clocks, out, plan, pin, *, write=False):
    groups = dict(clips={}, supplemental={})
    photos = {}
    for item in items:
        name = item['name']
        selections = plan['windows'][name]
        strict = selections['clips']['indices']
        for group, records in groups.items():
            selected = selections[group]
            indices = selected['indices']
            if not indices:
                continue
            frames = []
            start = ticks(item['frames'][indices[0]][1][0])
            for i in indices:
                frame = prior.exposure(item,i,start,frames[-1]['t_ms'] if frames else None)
                file = f'{name}-{i}.jpg'
                expected = item['frames'][i][2]
                if file not in photos:
                    src = clocks/item['key']/f'{i}.jpg'
                    dest = out/file
                    for path in (src,) if write else (src,dest):
                        check(path.resolve()==path.absolute() and path.is_file() and
                              0 < path.stat().st_size <= 1024*1024, 'Invalid photograph')
                        data = path.read_bytes()
                        check(sha256(data).hexdigest()==expected, 'Photograph changed')
                    if write:
                        check(not dest.is_symlink(), 'Invalid output')
                        save(dest,data)
                    photos[file] = expected
                frames.append(dict(**frame, file=file, sha256=expected))
            check(len({f['pose'] for f in frames})==1 and len({f['sha256'] for f in frames})==len(frames),
                  'View change or repeated photograph')
            records[name+'-onset'] = dict(source=name, kind='onset', frames=frames,
                                          pose=frames[0]['pose'], delta=item['delta'], first=item['first'],
                                          strict_start=strict[0] if strict else None,
                                          strict_end=strict[-1] if strict else None,
                                          **{k:v for k,v in selected.items() if k!='indices'})
    check(photos and len(set(photos.values()))==len(photos), 'Missing or duplicated source pixels')
    return dict(plan=pin, **groups, independent_fires_added=0, **prior.OFFLINE)


def main(root, out, mode, *pins):
    raw = root/'固定分区内的高清定位-0109/SmokeNet'
    clocks = root/'档案时钟与首烟-0110/原片'
    previous = root/'连续摄像补查与排队-0208/固定机位'
    check(out.resolve()==out.absolute() and not any(out.is_relative_to(p.resolve())
          for p in (raw,clocks,previous)), 'Unsafe output')
    items, _ = prior.sources(raw,clocks)
    plan = make_plan(items, read(previous/'index.json',FIXED))
    if mode=='plan' and not pins:
        out.mkdir(mode=0o700,parents=True,exist_ok=True)
        prepare(out)
        print('plan',freeze(out/'plan.json',plan))
        return
    check(pins and digest(plan)==pins[0] and read(out/'plan.json',pins[0])==plan,
          'Replayed plan changed')
    prepare(out)
    if mode=='export' and len(pins)==1:
        data = collect(items,clocks,out,plan,pins[0],write=True)
        print('index',freeze(out/'index.json',data))
    elif mode=='verify' and len(pins)==2:
        data = read(out/'index.json',pins[1])
        check(data==collect(items,clocks,out,plan,pins[0]), 'Changed clips')
        for group in ('clips','supplemental'):
            print(group, len(data[group]),sum(len(c['frames']) for c in data[group].values()))
    else:
        raise ValueError('Expected plan, export PLAN or verify PLAN INDEX')


if __name__=='__main__':
    main(Path(sys.argv[1]),Path(sys.argv[2]),*sys.argv[3:])
