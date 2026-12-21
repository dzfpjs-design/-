"""Daily camera reconciliation against the persisted alarm, review and display records."""
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from uuid import uuid4

from sqlalchemy import select
from sqlalchemy.orm import Session

from generic_agents import fire_alarm_daily as daily
from generic_agents.db import engine
from generic_agents.fire_review import FireFrame
from generic_agents.industry_automation import IndustryAlarm
from generic_agents.industry_task_models import IndustryTask
from generic_agents.models import Audit
from tests.test_fire_alert_display import _first
from tests.test_fire_continuity import stream  # noqa: F401
from tests.test_fire_review import _archive, _change, _endpoint
from tests.test_industry_video import station  # noqa: F401
from tests.test_setup_trial import _ok


def _close(workspace, signals, times=None):
    with Session(engine()) as db, db.begin():
        rows = {a.signal_id: a for a in db.scalars(select(IndustryAlarm).filter_by(workspace_id=workspace))}
        assert set(rows) == set(signals)
        for task_id in {a.task_id for a in rows.values()}:
            _archive(db.get(IndustryTask, task_id))
        for i, signal in enumerate(signals):
            # Pin registration separately from capture. Always exercise one local day unless specified.
            rows[signal].created_at = (times[i] if times else
                datetime(2030, 1, 2, 2, i, tzinfo=timezone.utc))
        return {f.signal: f.id for f in db.scalars(select(FireFrame).where(FireFrame.signal.in_(signals)))}


def test_archive_admin_display_and_label_correction(client, station, stream):  # noqa: F811
    wid, url, current, change, _ = station
    _, observe = stream
    review = _endpoint(url, current)
    path = review + '/alarms/daily'
    assert current.staff.get(path).status_code == 403
    for suffix in ('?day=2027-02-29','?day=20270102','?offset=-1','?filter=raw'):
        assert client.get(path + suffix).status_code == 422
    first = observe(0)
    _ok(client.post(url + '/alerts/shown', json=_first(client, url)))
    other = observe(190)
    assert _ok(client.get(path))['counts']['all'] == 0
    ids = _close(wid, [first,other])
    engine().dispose()
    result = client.get(path)
    assert 'no-store' in result.headers['Cache-Control']
    data = _ok(result)
    assert data['counts'] == dict(all=2, opening=1, merged=1, unknown=0, pending=2,
                                 clear=0, smoke=0, uncertain=0, unseen=1)
    merged, opened = data['items']
    assert opened['opening'] is True and opened['admin_at'] and opened['assigned_at'] is None
    assert opened['position'] == 1 and opened['id'] == ids[first]
    assert merged['opening'] is False and merged['admin_at'] is merged['assigned_at'] is None
    assert set(opened)=={'id','at','opening','label','assigned_at','admin_at','position'}
    assert datetime.fromisoformat(merged['at']).utcoffset() is not None
    for category, expected in [('merged', merged), ('opening', opened), ('unseen', opened)]:
        assert _ok(client.get(path, params={'filter':category}))['items'] == [expected]
    assert _ok(client.get(path+'?offset=1'))['items'] == [opened]
    assert _ok(client.get(path+'?offset=2'))['items'] == []
    assert _ok(client.get(review))['frames'][opened['position']]['id'] == opened['id']
    _change(client, review, 'label', frame_id=opened['id'], label='clear')
    engine().dispose()
    corrected = _ok(client.get(path+'?filter=clear'))
    assert corrected['counts']['pending'] == corrected['total'] == 1
    item, = corrected['items']
    assert item['position'] == 0 and item['label']=='clear'
    assert _ok(client.get(review+'?view=reviewed'))['frames'][0]['id']==item['id']
    _change(client, review, 'label', frame_id=item['id'], label='uncertain')
    after = _ok(client.get(path+'?filter=clear'))
    assert after['counts']['uncertain']==1 and after['counts']['clear']==after['total']==0
    _ok(change('stop'))
    assert client.get(path).status_code == 409
    _ok(change('start'))
    assert _ok(client.get(path+'?filter=clear')) == after


def test_registration_day_and_conflicting_audits(client, station, stream):  # noqa: F811
    wid, url, current, _, _ = station
    _, observe = stream
    path = _endpoint(url, current) + '/alarms/daily'
    s1 = observe(0)
    _ok(current.staff.post(url + '/alerts/shown', json=_first(current.staff, url)))
    s2, s3 = observe(190), observe(380)
    start = datetime(2030, 1, 2, 16, tzinfo=timezone.utc)
    ids = _close(wid,[s1,s2,s3],[start-timedelta(microseconds=1),start,start+timedelta(days=3)])
    last = _ok(client.get(path))
    assert (last['day'],last['previous'],last['next']) == ('2030-01-06','2030-01-03',None)
    assert last['items'][0]['position']==0 and last['items'][0]['assigned_at'] is None
    first = _ok(client.get(path+'?day=2030-01-02'))
    assert first['previous'] is None and first['next']=='2030-01-03'
    assert first['items'][0]['assigned_at'] and first['counts']['unseen']==0
    assert first['items'][0]['position']==2 and first['items'][0]['id']==ids[s1]
    gap = _ok(client.get(path+'?day=2030-01-04'))
    assert (gap['previous'],gap['next'],gap['items'])==('2030-01-03','2030-01-06',[])
    with Session(engine()) as db, db.begin():
        a, b = [db.scalar(select(Audit).filter_by(workspace_id=wid,action='industry.alert.linked')
                   .where(Audit.data['signal_id'].as_string()==key)) for key in (s2,s3)]
        a.data = {**a.data,'app_id':str(uuid4())}
        db.add(Audit(workspace_id=wid,object_id=b.object_id,actor_id=b.actor_id,
                     action='industry.alert.created',data=dict(b.data)))
    for when in ('2030-01-03','2030-01-06'):
        uncertain = _ok(client.get(path,params={'day':when}))
        assert uncertain['items'][0]['opening'] is None and uncertain['counts']['unknown']==1
        assert uncertain['counts']['merged']==uncertain['counts']['unseen']==0


def test_supplements_wrong_marker_and_delayed_frames_are_not_alarms(client, station, stream):  # noqa: F811
    wid, url, current, _, _ = station
    _, observe = stream
    review = _endpoint(url, current)
    path = review+'/alarms/daily'
    primary, extra, wrong, late = signals = [observe(i*190) for i in range(4)]
    ids = _close(wid,signals)
    with Session(engine()) as db, db.begin():
        alarm = db.scalar(select(IndustryAlarm).filter_by(workspace_id=wid,signal_id=extra))
        db.get(FireFrame,ids[extra]).task_id = alarm.task_id
        video = db.scalar(select(Audit).filter_by(workspace_id=wid,object_id=wrong,action='industry.video.frame'))
        video.data = {**video.data,'alarm_watch':'1'*64}
        db.add(Audit(workspace_id=wid,object_id=alarm.task_id,actor_id=video.actor_id,
                     action='industry.alert.delayed',data=dict(signal_id=late)))
    rows = _ok(client.get(review))['frames']
    data = _ok(client.get(path))
    assert data['counts']['all']==1
    first, = data['items']
    assert first['id'] == ids[primary] == rows[first['position']]['id']
    assert first['position']==2


def test_pages_apply_filters_before_slicing(monkeypatch):
    stamp = datetime(2030, 1, 2, tzinfo=timezone.utc)
    records = {str(i):(SimpleNamespace(id=str(i),label=None if i%2 else 'smoke',
               task_id=str(i),position=i//2,at=stamp),False) for i in range(45)}
    monkeypatch.setattr(daily,'_read',lambda *args:(stamp.date(), None,None,records))
    def page(offset):
        return daily.daily(None,SimpleNamespace(workspace_id='a'),SimpleNamespace(app_id='b'),
                           None,None,'pending',offset)
    first, second, end = page(0), page(20), page(22)
    assert first['total']==second['total']==22 and len(first['items'])==20
    assert [v['id'] for v in second['items']]==['41','43']
    assert end['items']==[] and end['counts']['all']==45
