"""Verify additional archived camera directions. The original 113 cases stay sealed."""
from collections import Counter
from hashlib import sha256
import json
from pathlib import Path
import sys

from scripts import fire_archive_groups as archive
from scripts.fire_archive_clips import chronology, decode
from scripts.fire_camera_relief import ARCHIVE, LEVELS, OFFLINE, read, require
from scripts.fire_incident_units import canonical, exposure
from scripts.fire_occurrence_source import publish
from scripts.fire_relief_views import SITES

VIEWS = 'b8fbe4dd6239eeb9aeea79bc1f76cc131b8972049957e1301f5ad0dea2a600cf'
PLAN = 'c897b909d0af33308ad45dcdc1772c9cda68d7b950ab6f012b1882b525ebcd04'
RECEIPTS = '5caf8e3ed3e33e7ab1cf7373ed6dd5f105bae94a7a0dbf3f9b023705cdbc8911'
AUDIT = 'c86418e41ddd60a84390f09d3d00e1e7472559c5bb87bef6058a584967b06158'


def supplemental_views(root, pack, records):
    """Bind each secondary view to its parent without folding the two fields of view."""
    path = root/'机位通视与同期核验-0212/同期机位'
    report = json.loads(read(path/'audit.json',AUDIT))
    plan = json.loads(read(path/'plan.json',PLAN))
    views = json.loads(read(path.parent/'通视/views.json',VIEWS))
    first = root/'新火情留出-1221'
    sites = json.loads(read(first/'sites.js',SITES).decode().split('=',1)[1].strip().rstrip(';'))
    additions = []
    for item,proof,(i,opt,levels) in zip(plan['rows'],report['additions'],options(views['rows']),strict=True):
        require(item['index']==proof['parent']==i and item['camera']==opt['instrument']
                and levels==proof['levels'])
        event = pack['events'][i]
        q = int(event['stem'][-1])
        stem = f"{event['day']}_{item['camera']}_Q{q}"
        require(item['stem']==stem and item['q']==q and item['date']==event['day']
                and item['clock']==event['reported'])
        r = json.loads(read(path/(stem+'.json'),proof['receipt']))
        times = chronology(read(path/(stem+'.txt'),r['clock']),item['date'],item['q'],item['clock'])
        require(r['frames']==len(times) and all(r[k] is False for k in OFFLINE))
        linked = link(event,opt,sites)
        context = archive.context(linked,times,records)
        require(len(context['other'])==proof['other'] and len(context['unplaced'])==proof['unplaced'])
        additions.append((linked,times,r['digest'],context))
    blocks,_ = regroup(pack,[(e['irwin'],c) for e,_,_,c in additions])
    require([blocks[row['irwin']] for row in pack['events']]==report['groups'])
    require(len(additions)==13 and len(set(blocks.values()))==40)
    return blocks,additions


def dependency_index(root):
    """Read only locked orientation, time, and content identifiers."""
    pack = json.loads(read(root/'林区远景细节-1222/同视场分组/holdout.json',ARCHIVE))
    records = archive.registry(root/'新火情留出-1221',root/'新火情补充-1222')
    blocks,additions = supplemental_views(root,pack,records)
    parents, extras = {}, []
    for row in pack['events']:
        uid = row['irwin']
        context = pack['contexts'][uid]
        parents[row['sha256']] = dict(old=pack['blocks'][uid],block=blocks[uid],
            identity=canonical(uid),station=row['instrument'].casefold(),
            others={canonical(v['id']) for v in context['other']},
            unplaced={canonical(v) for v in context['unplaced']})
    for event,times,clip,context in additions:
        days = {exposure(dict(camera=event['instrument'],epoch=t)) for t in times}
        parent = parents[event['sha256']]
        parent['others'].update(canonical(v['id']) for v in context['other'])
        parent['unplaced'].update(canonical(v) for v in context['unplaced'])
        extras.append((event['sha256'],clip,days))
    require(len(parents)==113 and len(extras)==13 and len({p['block'] for p in parents.values()})==40)
    return parents,extras


def options(views):
    for row in views:
        for v in row['others']:
            levels = [m for m in LEVELS if v['high']<=m<row['low']]
            if levels:
                yield row['index'],v,levels


def exposures(keys,cam,times,days):
    available = {(cam,t) for t in times}
    require(len(times)==len(available)==180 and not available.intersection(keys))
    keys.update(available)
    return any(exposure(dict(camera=cam,epoch=t)) in days for t in times)


def link(event,option,sites):
    s = sites[option['site']]
    camera = s['cams'][option['instrument']]
    anchor = dict(lat=s['lat'],lon=s['long'])
    require([anchor['lon'],anchor['lat']]==option['point'] and event['station']!=option['site'])
    return dict(event,station_lat=anchor['lat'],station_lon=anchor['lon'],
                station=option['site'],instrument=option['instrument'],center_deg=camera['azimuth'],
                hfov=camera['horizontalView'],distance_km=archive.distance(anchor,event),
                bearing=archive.bearing(anchor,event))


def regroup(pack,extras):
    # Each extra angle inherits its original event's complete block. A newly
    # seen third incident can join two old blocks, never split one in two.
    contexts = {k:{'other':list(v['other'])} for k,v in pack['contexts'].items()}
    for k,item in extras:
        contexts[k]['other'].extend(item['other'])
    links = archive.context_pairs(contexts)
    flags = pack['flags']+pack['linked']
    require(archive.groups(pack['events'],flags)==pack['blocks'])
    now = archive.groups(pack['events'],flags+links)
    transfer = {}
    for k,old in pack['blocks'].items():
        require(now[k]==transfer.setdefault(old,now[k]))
    return now,links


def check_media(path,stem,camera,quarter,entry,seen,redecode):
    clip = path/(stem+'.mp4')
    require(entry['frames']==180 and entry['digest'] not in seen
            and all(entry[k] is False for k in OFFLINE))
    require(clip.stat().st_size==entry['bytes'] and 0<entry['bytes']<120_000_000)
    raw = read(clip,entry['digest'])
    require(raw[4:8]==b'ftyp' and f'HPWREN {camera} Q{quarter}'.encode() in raw[-20480:])
    seen.add(entry['digest'])
    if redecode:
        decode(clip)


def run(root,folder,redecode=False):
    from scripts.fire_opened_crosscheck import build
    first,second = root/'新火情留出-1221',root/'新火情补充-1222'
    records = archive.registry(first,second)
    pack = json.loads(read(root/'林区远景细节-1222/同视场分组/holdout.json',ARCHIVE))
    rows = pack['events']
    views = json.loads(read(folder/'通视/views.json',VIEWS))
    sites = json.loads(read(first/'sites.js',SITES).decode().split('=',1)[1].strip().rstrip(';'))
    path = folder/'同期机位'
    require(path.resolve()==path.absolute() and not path.stat().st_mode&0o077)
    plan = json.loads(read(path/'plan.json',PLAN))
    require(all(not obj[k] for k in OFFLINE for obj in (views,plan)))
    names = sorted(path/(v['stem']+'.json') for v in plan['rows'])
    require(len(names)==len(set(names))==13 and all(f.resolve()==f.absolute() for f in names))
    receipts = {f.stem:f.read_bytes() for f in names}
    require(sha256(b''.join(receipts.values())).hexdigest()==RECEIPTS)
    (ids,_,days),opened = build(root)
    keys,seen,totals = set(),set(),Counter()
    original = {}
    for row in rows:
        require(row['visible_smoke'] is None and row['first_visible'] is None)
        stem = row['stem']
        base = first if (first/'clocks'/(stem+'.txt')).is_file() else second
        data = read(base/'clocks'/(stem+'.txt'),row['clock'])
        times = chronology(data,row['day'],int(stem[-1]),row['reported'])
        totals['original_days_seen'] += exposures(keys,row['instrument'],times,days)
        totals['original_ids_seen'] += canonical(row['irwin']) in ids
        original[row['irwin']] = times
        seen.add(row['sha256'])
    require(len(rows)==len(original)==len(seen)==113)
    additions,extras = [],[]
    for (i,opt,levels),planned in zip(options(views['rows']),plan['rows'],strict=True):
        event = rows[i]
        uid = event['irwin']
        q,cam = int(event['stem'][-1]),opt['instrument']
        stem = f"{event['day']}_{cam}_Q{q}"
        require(planned==dict(index=i,stem=stem,date=event['day'],camera=cam,q=q,clock=event['reported']))
        receipt = json.loads(receipts[stem])
        check_media(path,stem,cam,q,receipt,seen,redecode)
        raw = read(path/(stem+'.txt'),receipt['clock'])
        times = chronology(raw,event['day'],q,event['reported'])
        day_seen = exposures(keys,cam,times,days)
        item = archive.context(link(event,opt,sites),times,records)
        extras.append((uid,item))
        # The timing overlap is a comparison opportunity. The cameras are
        # never interleaved into a fictional higher-rate observation stream.
        window = [t for t in times if abs(t-event['reported'])<=600]
        near = sum(min(abs(a-t) for a in original[uid])<=5 for t in window)
        additions.append(dict(parent=i,receipt=sha256(receipts[stem]).hexdigest(),levels=levels,
            full_seconds=times[-1]-times[0],over_minute=item['over_minute'],max_gap=item['max_gap'],
            within_5s=near,in_window=len(window),day_seen=day_seen,
            id_seen=canonical(uid) in ids,other=len(item['other']),unplaced=len(item['unplaced'])))
    blocks,links = regroup(pack,extras)
    totals.update(dict(events=len({v['parent'] for v in additions}),angles=len(additions),
        frames=len(keys)-len(rows)*180,bytes=sum(json.loads(r)['bytes'] for r in receipts.values()),
        days_seen=sum(x['day_seen'] for x in additions),other=sum(bool(x['other']) for x in additions),
        unplaced=sum(bool(x['unplaced']) for x in additions),gap=sum(x['over_minute']>0 for x in additions),
        close=sum(x['within_5s'] for x in additions),window=sum(x['in_window'] for x in additions),
        links=len(links),groups=len(set(blocks.values()))))
    summary = dict(original=ARCHIVE,views=VIEWS,plan=PLAN,receipts=RECEIPTS,
                   excluded=opened['exclusions_sha256'],summary=totals,additions=additions,
                   groups=[blocks[r['irwin']] for r in rows],eligibility=False,**OFFLINE)
    publish(path/'audit.json',summary)
    print(json.dumps(totals,sort_keys=True))
    print(sha256((path/'audit.json').read_bytes()).hexdigest())


if __name__=='__main__':
    run(Path(sys.argv[1]),Path(sys.argv[2]),sys.argv[3:]==['--decode'])
