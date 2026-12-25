"""Two-frame policy comparison on already opened stills. No fitting, field writes or sealed cases."""
from collections import Counter,defaultdict
from pathlib import Path
import sys

from generic_agents.smoke_sequence import _aligned, _box, _unit

US_FRAMES = 'e48c3379e7a454b32ac1cf3221358a72023069093b5f46b95f8fb66550841f55'


def candidates(row,previous):
    """Use the prior available picture in the same stream only. Never backdate a pair."""
    def route(r):
        if not _unit(r['primary']) or not _unit(r['secondary']):
            raise ValueError('Missing score')
        if r['primary']>=.5:
            label,box = 'primary',r['primary_box']
        elif r['secondary']>=.5:
            label,box = 'secondary',r['anchor']
        else:
            return None,None
        if not _box(box):
            raise ValueError('Missing location')
        return label,box
    label,box = route(row)
    primary = box if label=='primary' else None
    paired,extra,gap = None,None,None
    if previous is not None:
        gap = row['stamp']-previous['stamp']
        if previous['stream']!=row['stream'] or gap<=0:
            raise ValueError('Ambiguous sequence')
        old,area = route(previous)
        if box and gap<=65 and old==label and _aligned(box,area,.4):
            if label=='primary':
                paired = box
            else:
                # Both primary scores below threshold. No inference about a
                # missing auxiliary box on an already positive primary frame.
                extra = box
    return dict(primary=primary,pair10=paired if paired and gap<=10 else None,pair65=paired,
                primary_plus_secondary_pair65=primary or extra)


def measure(rows):
    streams = defaultdict(list)
    totals = defaultdict(Counter)
    groups = defaultdict(set)
    for row in rows:
        streams[row['stream']].append(row)
    def count(r,target):
        pools = [r['population']]
        if r.get('t') is not None and 0<=r['t']<=60 and r['truth']:
            pools.append('us_first_minute')
        for pool in pools:
            totals[pool][target]+=1
            groups[pool,target].add(r['stream'])
    for items in streams.values():
        last = None
        for row in sorted(items,key=lambda item:item['stamp']):
            choices = candidates(row,last)
            count(row,'frames')
            if last and row['stamp']-last['stamp']<=10:
                count(row,'preceded_within_10s')
            if last and row['stamp']-last['stamp']<=65:
                count(row,'preceded_within_65s')
            for mode,area in choices.items():
                if area:
                    count(row,mode)
                    if any(_aligned(area,y,.5) for y in row['truth']):
                        count(row,mode+'_located')
            last = row
    return {pool:dict(frames=dict(counts),streams={k:len(groups[pool,k]) for k in counts})
            for pool,counts in sorted(totals.items())}


def run(root,out):
    from scripts import fire_cue_external as opened, fire_cue_history_sdis as archive
    from scripts.fire_blind_infer import freeze
    from scripts.fire_blind_server import private_folder
    from scripts.fire_onset import require,read,fingerprint

    out.mkdir(mode=0o700,exist_ok=True)
    private_folder(out)
    root = root.resolve()
    _,labels,us_pin = opened.american(root)
    require(us_pin==US_FRAMES,'Changed reference set')
    pred = read(archive.locked_file(root,archive.EXTERNAL+'/predictions.json'),archive.PREDICTIONS)
    indexed = {p['key']:p for p in pred['rows']}
    require(len(indexed)==len(pred['rows'])==5997 and pred['plan']==archive.PLAN,'Changed predictions')
    rows = []
    for r in archive.records(root):
        rows.append(dict(**indexed[r['key']],stamp=r['timestamp'],truth=r['truth'],
                         population='fr_'+r['label'],stream=(r['partner'],r['view'],r['date'])))
    for key,r in labels.items():
        population = ('us_days' if r['kind']=='watchday' else
                      'us_marked' if r['truth'] else 'us_'+r['kind'])
        rows.append(dict(**indexed[key],stamp=r['stamp'],truth=r['truth'],population=population,
                         stream=(r['part'],r['group']),t=r['t']))
    require(len(rows)==len({r['key'] for r in rows})==5876,'Different image population')
    output = measure(rows)
    require(output['us_first_minute']['streams']['frames']==28
            and output['us_days']['frames']['frames']==2880,'Timing coverage changed')
    return freeze(out/'two_frames.json',dict(acceptance=False,field_evidence=False,training=False,
        selection='opened_stills',predictions=archive.PREDICTIONS,fr=archive.FILES,us=us_pin,
        code=fingerprint(Path(__file__).read_bytes()),result=output))


if __name__=='__main__':
    print(run(*map(Path,sys.argv[1:])))
