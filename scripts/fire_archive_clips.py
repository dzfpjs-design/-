"""Verify the private HPWREN / WFIGS holdout without showing images or running a model."""
from collections import Counter
from datetime import datetime
from hashlib import sha256
from pathlib import Path
from zoneinfo import ZoneInfo
import argparse
import json
import re
import subprocess

CLIPS = '4c7e38d348bb308c2afc1617b356a12c5709a8798708c2f8cde49d43d024c95b'
LINKS = '41c3ace0af4bdeb6f92d9d34dc6c1a04857050ce40a43f2dd2a13aa25202999e'
VIDEOS = '34669f513829529cb4546f60a802b42482edfcf14a49e35b6fc8b7529c03b815'
ZONE = ZoneInfo('America/Los_Angeles')


def require(ok):
    if not ok:
        raise ValueError('Camera archive failed identity, chronology, separation or media checks')


def read(path,pin):
    data = path.read_bytes()
    require(sha256(data).hexdigest()==pin)
    return data


def chronology(raw,day,quarter,reported):
    lines = raw.decode('ascii').splitlines()
    require(len(lines)==180 and all(re.fullmatch(r'[0-9]{10}[.]jpg',s) for s in lines))
    stamps = [int(line[:-4]) for line in lines]
    require(stamps==sorted(set(stamps)))
    local = [datetime.fromtimestamp(s,ZONE) for s in stamps]
    require(all(v.strftime('%Y%m%d')==day and v.hour//3+1==quarter for v in local))
    require(stamps[0]<=reported-600 and stamps[-1]>=reported+600)
    require(min(abs(s-reported) for s in stamps)<=31)
    return stamps


def decode(path, *, expected_frames=180):
    require(type(expected_frames) is int and expected_frames > 0)
    proc = subprocess.run(['ffmpeg','-nostdin','-v','error','-xerror','-threads','2','-protocol_whitelist','file',
        '-f','mov','-i',str(path),'-map','0:v:0','-fps_mode','passthrough','-progress','pipe:1','-f','null','-'],
        capture_output=True,timeout=100,check=True)
    require(b'progress=end' in proc.stdout and
            re.findall(rb'(?m)^frame=(\d+)',proc.stdout)[-1:]==[str(expected_frames).encode()])


def verify(source,archive,redecode):
    plan = json.loads(read(source/'links.json',LINKS))
    clips = json.loads(read(archive/'index.json',CLIPS))
    videos = {v['stem']:v for v in json.loads(read(source/'videos.json',VIDEOS))}
    rows = [row for row in plan if not row['hold']]
    require(len(rows)==len(clips)==86)
    for key in ('irwin','official_id','stem'):
        require(len({r[key] for r in rows})==len(rows))
    require(len({item['sha256'] for item in clips})==len(rows))
    seen = set()
    intervals = Counter()
    total = 0
    for r,item in zip(rows,clips,strict=True):
        stem = r['stem']
        v = videos[stem]
        require(stem==item['stem']==f"{r['day']}_{r['instrument']}_Q{v['quarter']}")
        require(r['irwin']==item['irwin'] and item['prior']==bool(r['video']))
        require(item['eligible'] is False and r['acceptance'] is False and not r['field_evidence']
                and not item['field_evidence'] and r['visible_smoke'] is None and r['first_visible'] is None)
        require(v['clock']==item['clock'] and v['etag']==item['etag'] and v['frames']==item['decoded']==180)
        raw = read(source/'clocks'/(stem+'.txt'),v['clock'])
        when = datetime.fromisoformat(r['discovery_utc']).timestamp()
        stamps = chronology(raw,r['day'],v['quarter'],when)
        require(stamps[r['nearest_index0']]-when==r['nearest_seconds'])
        slots = {(r['instrument'],s) for s in stamps}
        require(seen.isdisjoint(slots))
        seen.update(slots)
        gaps = [b-a for a,b in zip(stamps,stamps[1:])]
        require(max(gaps)==v['max_gap'])
        local = [b-a for a,b in zip(stamps,stamps[1:]) if a<=when+600 and b>=when-600]
        require(max(local)==r['gap'] and max(local)<=90)
        intervals.update(gaps)
        path = (source/'mp4' if item['prior'] else archive)/(stem+'.mp4')
        payload = read(path,item['sha256'])
        require(len(payload)==v['bytes']==item['bytes'])
        require(payload.startswith(read(source/'prefix'/(stem+'.bin'),v['head'])))
        require(payload.endswith(read(source/'footers'/(stem+'.bin'),v['tail'])))
        total += len(payload)
        del payload
        if redecode:
            decode(path)
    return dict(clips=len(rows),bytes=total,station_count=len({r['station'] for r in rows}),
                days=len({r['day'] for r in rows}),new_station=sum(not r['seen_station'] for r in rows),
                samples=len(seen),max_gap=max(intervals),over_minute=sum(n for dt,n in intervals.items() if dt>60),
                visible_confirmed=0)


if __name__=='__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('source',type=Path)
    parser.add_argument('archive',type=Path)
    parser.add_argument('--redecode',action='store_true')
    args = parser.parse_args()
    print(verify(args.source,args.archive,args.redecode))
