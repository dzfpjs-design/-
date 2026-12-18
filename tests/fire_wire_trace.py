"""Join actual committed rows, not simulated camera decisions, to sealed replay bytes."""
from collections import Counter
from hashlib import sha256
import json
import os
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.orm import Session

from generic_agents.db import engine
from generic_agents.industry_automation import IndustryAlarm
from generic_agents.industry_camera_reports import _ACTION
from generic_agents.industry_task_models import IndustryTask
from generic_agents.models import Audit
from scripts.fire_alert_video import checked,save

LOCKS = {
    'lock-6607a138e43c.json':'0e786b105500f3093da3a02e598ff3aa8e8f8fb7ee2a570608f32c734c4cd08f',
    'lock-6a6f57e0e29a.json':'8ece5320977918c534722899a0b8824d4140c4037adc62284c54a75880e4570e',
    'lock-f3ad335103fb.json':'8d31c7320e2ef1f009f769b5d78405a4784c9b4683e0d1b3a31d2d0b47dbcefc',
}


def match(batch,index):
    shots=batch['frames']
    picked,=[v for v in shots if v['at']==batch['selected']]
    assert picked['alarm']==any(v['alarm'] for v in shots)
    for i,v in enumerate(shots):
        if 'adjacent' in v:
            hint = v['adjacent']
            side = hint.get('side')
            assert side in (None,'start','end') and v is picked and v['alarm']
            if side=='start':
                assert i==1 and v['ordinal']==2
                trigger = shots[i-1]
                assert trigger['ordinal']==1 and 0 < v['pts']-trigger['pts'] <= 250000
            else:
                assert i+1 < len(shots)
                trigger = shots[i+1]
                assert 1 <= trigger['ordinal']-v['ordinal'] <= (3 if side=='end' else 1)
                assert 0 < trigger['pts']-v['pts'] <= 250000
            assert not trigger['alarm'] and (.30 if side=='end' else .40) <= trigger['p'] < .5
            assert trigger['ordinal']==hint['trigger_ordinal']
            assert trigger['jpeg'] == hint['trigger_sha'] != v['jpeg']
            assert trigger['pts'] == hint['trigger_pts_us']
            assert hint['trigger_probability'] == trigger['p']
        original=index[v['jpeg']]
        assert abs(original['primary']-v['p'])<=.0001
        assert abs(original['secondary']-v['s'])<=.0001
        assert (original['primary']>=.5)==v['alarm']
        v['frame']=original['frame']
    return picked


def verify_pairs(client, wid, url, subjects, folder):
    """Read a live snapshot before revoking. Never label two loops as the same fire."""
    with Session(engine()) as db:
        created = list(db.execute(select(IndustryTask, Audit.data)
            .join(Audit, Audit.object_id == IndustryTask.id)
            .where(IndustryTask.workspace_id == wid, Audit.workspace_id == wid,
                   Audit.action == 'industry.alert.created')
            .order_by(IndustryTask.created_at)))
        photos = {a.object_id:a.data['sha'] for a in db.scalars(
            select(Audit).filter_by(workspace_id=wid, action=_ACTION))}
    path = url+'/tasks/'
    previous = {}
    checks = []
    for row, entry in created:
        key = row.subject
        signal = entry['signal_id']
        if key in previous:
            peer, origin = previous[key]
            detail = client.get(path+row.id)
            assert detail.status_code == 200
            pairs = detail.json()['incident_evidence']['camera_pairs']
            earlier, = [r for r in pairs if r['direction'] == 'previous']
            assert earlier['peer'] == peer and not earlier['decision']
            comparison = client.get(path+row.id+'/camera-pairs/'+peer)
            assert comparison.status_code == 200
            frames = comparison.json()['items']
            identical = photos[origin] == photos[signal]
            if identical:
                assert not frames
            else:
                assert [(r['task'],r['frame']) for r in frames] == [(peer,origin),(row.id,signal)]
                for item in frames:
                    image = client.get(path+item['task']+'/frames/'+item['frame'])
                    assert image.status_code == 200
                    assert sha256(image.content).hexdigest() == photos[item['frame']]
            checks.append(dict(channel=list(subjects).index(key), first=photos[origin], second=photos[signal],
                               identical=identical, checked=len(frames),
                               view_changed=[r['view_changed'] for r in frames]))
        previous[key] = (row.id, signal)
    assert any(row['checked'] == 2 for row in checks)
    if len(previous) > 1:
        left, right = list(previous.values())[:2]
        assert client.get(path+left[0]+'/camera-pairs/'+right[0]).status_code == 404
    save(folder/'pairs.json',dict(snapshot=len(created), channels=len(previous), pairs=checks))


def verify(wid,channels,clips,tmp_path,folder,payload):
    root=Path(os.environ['GA_FIRE_WIRE_ARCHIVE']).resolve()
    logs=[json.loads(line) for line in (tmp_path/'committed.jsonl').read_text().splitlines()]
    with Session(engine()) as db:
        reports={a.object_id:a.data['sha'] for a in db.scalars(
            select(Audit).filter_by(workspace_id=wid,action=_ACTION))}
        alarms={a.signal_id:a.task_id for a in db.scalars(
            select(IndustryAlarm).filter_by(workspace_id=wid))}
        opened={a.data['signal_id'] for a in db.scalars(
            select(Audit).filter_by(workspace_id=wid,action='industry.alert.created'))}
    save(folder/'trace.json',dict(logs=logs,reports=reports,alarms=alarms,created=sorted(opened),
                                  channels=list(channels.values())))
    assert set(channels.values())=={r['channel'] for r in logs}
    assert set(reports)=={r['signal'] for r in logs if r.get('signal')}
    locks={k:v for f,key in LOCKS.items() for k,v in json.loads(checked(root/f,key)).items()}
    summary={}
    for channel,clip,trace in zip(channels.values(),clips,payload['traces'],strict=True):
        name=clip.name[4:9]
        key=name+'/relay'
        r=json.loads(checked(root/key/'result.json',locks[key]))
        checked(clip,r['key'])
        index={v['jpeg']:v for v in r['rows']}
        assert len(index)==len(r['rows'])
        counts=Counter()
        records=[]
        for batch in logs:
            if batch['channel']!=channel:
                continue
            picked=match(batch,index)
            counts['frames']+=len(batch['frames'])
            counts['hits']+=sum(v['alarm'] for v in batch['frames'])
            counts['recovered']+=sum(v['recovered'] for v in batch['frames'])
            if 'adjacent' in picked:
                counts['adjacent']+=1
            counts['alarm_batches']+=int(picked['alarm'])
            signal=batch['signal']
            if signal:
                assert reports[signal]==picked['jpeg']
                if signal in alarms:
                    outcome='opened' if signal in opened else 'linked'
                else:
                    outcome='reported'
            else:
                outcome='duplicate' if batch['duplicate'] else 'unpublished'
            if picked['alarm']:
                counts[outcome]+=1
            records.append(dict(selected=picked['frame'],clock=picked['at'],outcome=outcome,
                                frames=batch['frames']))
        assert counts['opened']==sum(a['new'] for a in trace['alarms'])
        assert counts['linked']+counts['opened']==len(trace['alarms'])
        summary[name]=dict(counts=counts,batches=records)
    save(folder/'matched.json',summary)
