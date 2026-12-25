"""Plan from registrations. Optional separate, private research archive with no model or review access."""
from argparse import ArgumentParser
from collections import Counter
from pathlib import Path

from scripts import fire_summer_intake as intake, fire_summer_audit as audit
from scripts.fire_archive_groups import conflicts
from scripts.fire_blind_infer import check, digest, freeze
from scripts.fire_blind_server import private_folder

PLAN = '8b365abdba5ff7f8fa5d174bc022a4657663f098944c2c75c4cf6f48b58fd215'
INITIAL = '6d0b8eb9768af3900b0ba18bc9dc4eabbfa309791c277926eaaf54d398c89ffb'


def exposure(row, registry):
    t = row['reported']
    context = audit.lookback(row, dict(epochs=[t-1860,t+1860]), registry, set(), ongoing=True)
    return {row['uid'], *context['unplaced'], *(f['uid'] for f in context['candidates'])}


def overlap(row, others):
    event = intake.event(row)
    return any(abs(row['reported']-r['reported']) <= 3720 or
               conflicts([event,intake.event(r)]) for r in others)


def choose(previous, rest, media, registry, prior):
    """Keep competing views fixed. Exclude reservations even if recordings are missing."""
    cameras = {r['view']['camera'] for r in previous}
    occupied = set(prior)
    for r in previous:
        occupied.update(exposure(r,registry))
    def rank(r):
        return (r['view']['camera'] in cameras,
                not r['initial_cover']==r['mapped_cover']=='10',
                len(r['view']['parts']), intake.rank(r))
    rows, reserved, selected, excluded = [], set(), [], []
    for row in sorted(rest,key=rank):
        parts = [v['stem'] for v in row['view']['parts']]
        if any(media.get(p,{}).get('status')=='mp4_403' for p in parts):
            reason = 'refused'
        elif any(p in media for p in parts):
            reason = 'previous_media'
        elif overlap(row,previous):
            reason = 'previous_window_or_proximity'
        elif (ids := exposure(row,registry)) & occupied:
            reason = 'previous_identity_or_context'
        elif ids & reserved or overlap(row,rows):
            reason = 'followup_conflict'
        else:
            rows.append(row)
            reserved.update(ids)
            selected.append(dict(row=row, new_camera=row['view']['camera'] not in cameras,
                                 tree_both=row['initial_cover']==row['mapped_cover']=='10',
                                 related=sorted(ids-{row['uid']}), access='unknown',
                                 original_coverage='unverified', executable=False))
            continue
        excluded.append(dict(uid=row['uid'],reason=reason))
    return dict(shortlist=selected, excluded=excluded, executable=[], accepted_events=0,
                reasons=dict(Counter(x['reason'] for x in excluded)), **intake.old.OFFLINE)


def build(root, folder):
    plan, archive = audit.pinned(folder/'archive',audit.INVENTORY,audit.RECEIPT)
    all_rows = []
    rebuilt = intake.make_plan(root,folder/'registry',alternates=all_rows)
    check(digest(rebuilt)==intake.PLAN and rebuilt==plan,'First-round selection changed')
    media = archive['media']
    check(set(media)==set(intake.old.sources(plan)) and
          Counter(x['status'] for x in media.values())=={'mp4_403':43,'complete':3})
    selected = {r['uid'] for r in plan['rows']}
    rest = [r for r in all_rows if r['uid'] not in selected]
    check(len(set(r['uid'] for r in all_rows))==len(all_rows)==265 and
          len(rest)==plan['exclusions']['same_day']==234)
    registry = intake.source.records(folder/'registry',intake.source.REGISTRY)
    result = choose(plan['rows'],rest,media,registry,intake.exclusions(root)[2])
    check(len(result['shortlist'])+len(result['excluded'])==len(rest))
    return dict(phase='planning_only',registry=plan['registry'],plan=intake.PLAN,
                inventory=audit.INVENTORY, original_exclusions=plan['exclusions'],
                registry_size=len(registry), previous=len(selected), alternatives=len(rest),
                first_choice_hash=digest(all_rows), **result)


def checked_window(folder,part,receipt):
    """Only permit clock errors outside the selected span. No changes to the sampling window."""
    if receipt['status']!='clock_rejected':
        return False
    key = part['stem']
    path = folder/(key+'.txt')
    check(not path.is_symlink())
    stamps = intake.old.times(key,intake.old.read(path,receipt['files']['txt']),full=False)
    return intake.old.locate(part,stamps) is not None


def acquire(folder,rows,*,window=False):
    """Single pass. Stop an incomplete window at its first missing part. Never retry refusals."""
    seen = set()
    for row in rows:
        for part in row['view']['parts']:
            key = part['stem']
            check(key not in seen)
            seen.add(key)
            receipt = intake.old.fetch_part(folder,key)
            if window and checked_window(folder,part,receipt):
                receipt = intake.old.fetch_part(folder,key,recovery=True)
            if receipt['status']!='complete':
                break
    return seen


def research(root,batch,folder,plan,*,fetch,window=False):
    from scripts.fire_archive_clips import read
    check(digest(plan)==PLAN,'Different follow-up cohort')
    read(folder/'planning.json',PLAN)
    rows = [s['row'] for s in plan['shortlist']]
    _,previous = audit.pinned(batch/'archive',audit.INVENTORY,audit.RECEIPT)
    keys = intake.old.sources(dict(rows=rows))
    check(not set(keys).intersection(previous['media']) and len(keys)==12)
    target = folder/'archive'
    if fetch:
        target.mkdir(mode=0o700,exist_ok=True)
    private_folder(target)
    freeze(target/'cohort.json',dict(plan=PLAN,stems=keys,**intake.old.OFFLINE))
    if window:
        read(target/'inventory.json',INITIAL)
    if fetch:
        acquire(target,rows,window=window)
    # Only a preceding refusal or invalid clock can excuse a missing second receipt.
    partial = []
    for row in rows:
        parts = []
        for part in row['view']['parts']:
            parts.append(part)
            receipt = intake.old.validated(target,part['stem'])
            if window and checked_window(target,part,receipt):
                receipt = intake.old.validated(target,part['stem'],recovery=True)
            if receipt['status']!='complete':
                break
        partial.append(dict(view=dict(parts=parts)))
    _,_,used,hashes,exposed,_ = intake.exclusions(root)
    hashes.update(r['files']['mp4'] for r in previous['media'].values() if r['status']=='complete')
    receipts,clips,recovered = intake.old.media_inventory(target,dict(rows=partial),hashes,
                                                         include_recovery=window)
    if window:
        check(len(recovered)==1 and all(
            checked_window(target,part,recovered[part['stem']])
            for row in rows for part in row['view']['parts'] if part['stem'] in recovered))
    else:
        check(not recovered)
    windows,missing = [],[]
    for row in rows:
        clip = intake.source.select(row,clips)
        if clip is None:
            missing.append(row['uid'])
            continue
        gaps = [b-a for a,b in zip(clip['epochs'],clip['epochs'][1:])]
        windows.append(dict(uid=row['uid'],max_gap_s=max(gaps),gaps_over_60_s=sum(t>60 for t in gaps),
                            visible_smoke=None,first_visible=None,eligible=False,**clip))
    registry = intake.source.records(batch/'registry',intake.source.REGISTRY)
    for w in windows:
        row = next(r for r in rows if r['uid']==w['uid'])
        ctx = audit.lookback(row,w,registry,used,ongoing=True)
        w['related'] = sorted({*ctx['unplaced'],*(e['uid'] for e in ctx['candidates'])})
        w['previous_camera_day'] = any((row['view']['camera'].casefold(),intake.units.utc_day(t)) in exposed
                                       for t in w['epochs'])
    result = dict(plan=PLAN,media=receipts,not_requested=sorted(set(keys)-set(receipts)),
                  missing=missing,windows=windows,accepted_events=0,**intake.old.OFFLINE)
    if window:
        result.update(initial=INITIAL,original_rejections=recovered)
        return freeze(target/'checked.json',result),result
    return freeze(target/'inventory.json',result),result


if __name__=='__main__':
    cli = ArgumentParser(description=__doc__)
    for name in ('root','batch','out'):
        cli.add_argument(name,type=Path)
    mode = cli.add_mutually_exclusive_group()
    mode.add_argument('--fetch-archive',action='store_true')
    mode.add_argument('--check-archive',action='store_true')
    cli.add_argument('--window',action='store_true',help='Recheck only a complete, exact selected minute span')
    args = cli.parse_args()
    args.out.mkdir(mode=0o700,exist_ok=True)
    private_folder(args.out)
    result = build(args.root.resolve(),args.batch.resolve())
    print(freeze(args.out/'planning.json',result))
    rows = result['shortlist']
    print(result['reasons'],len(rows),sum(r['new_camera'] for r in rows),sum(r['tree_both'] for r in rows))
    if args.fetch_archive or args.check_archive:
        pin,data = research(args.root.resolve(),args.batch.resolve(),args.out,result,
                            fetch=args.fetch_archive,window=args.window)
        print(pin,dict(Counter(r['status'] for r in data['media'].values())),
              len(data['not_requested']),len(data['windows']))
