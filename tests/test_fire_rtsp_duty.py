"""Closed loopback only. Real RTSP, local inference, job polling and native display receipts."""
from contextlib import ExitStack
from datetime import datetime
from itertools import islice
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
import time
from uuid import uuid4


def observe():
    from playwright.sync_api import expect, sync_playwright
    url, user, password, root, _, _ = json.load(sys.stdin)
    folder = Path(root)
    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        page = browser.new_page(viewport={'width':1280, 'height':840},locale='zh-CN')
        errors = []
        page.on('pageerror',lambda exc:errors.append(type(exc).__name__))
        page.goto(url)
        page.locator('input[autocomplete=username]').fill(user)
        page.locator('input[type=password]').fill(password)
        with page.expect_response(lambda r:r.url.endswith('/alerts') and r.ok) as initial:
            page.locator('form button').first.click()
        assert initial.value.json()['total'] == 0
        expect(page.locator('.ia-alert-toggle')).to_have_attribute('aria-expanded','false')
        (folder/'ready').touch()
        cards = page.locator('.ia-inbox button.ia-alert-item')
        end = time.monotonic()+180
        while not (folder/'stop').exists():
            assert time.monotonic()<end and not errors
            page.wait_for_timeout(250)
        expect(cards.first).to_be_visible(timeout=12000)
        total = int((folder/'stop').read_text())
        expect(page.locator('.ia-alert-toggle')).to_contain_text('待签收 '+str(total),timeout=8000)
        if os.getenv('GA_FIRE_SINGLE_SMOKE'):
            times = cards.locator('small').filter(has_text='同机位')
            (folder/'same-camera').write_text(str(times.count()))
        page.locator('.ia-inbox').screenshot(path=folder/'delivery.png')
        # No clicks, artificial scrolling or acknowledgements before this snapshot.
        (folder/'visible').write_text(str(cards.count()))
        assert not errors
        browser.close()


if __name__ == '__main__':
    observe()
    sys.exit(0)


import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from generic_agents.config import settings
from generic_agents.db import engine
from generic_agents.fire_review import FireFrame
from generic_agents.industry_alert_display import shown_at
from generic_agents.industry_automation import IndustryAlarm
from generic_agents.industry_task_models import IndustryTask
from generic_agents.industry_video import IndustryVideoWatch
from generic_agents.models import Audit, Observation, VideoReadReservation, now
from scripts.fire_alert_stream import inputs, spawn
from scripts.fire_alert_video import MANIFEST, checked
from tests.test_fire_alert_arrival_browser import _duty_browser
from tests.test_fire_gateway_burst import devices, runner
from tests.test_industry_video import _station
from tests.test_setup_trial import _ok


def sources(root, extended=False):
    clips = inputs(root)
    manifest = {r['file']:r for r in json.loads(checked(root/'manifest.json',MANIFEST))}
    extras = ['neg/testneg01.807.avi','neg/testneg06.812.avi']
    if extended:
        extras.extend(['pos/testpos13.829.avi','neg/testneg07.813.avi'])
    for key in extras:
        f = (root/key).resolve()
        assert f.is_relative_to(root)
        checked(f,manifest[key]['sha256'])
        clips.append(f)
    return [clips[i] for i in (0,3,1,4,2,5)] + clips[6:]


def gateway(stack, clips, directory, *, encoded=False, passthrough=False, verified_inputs=None,
            repeat=True):
    media = list(clips)
    if encoded:
        from scripts.fire_wire_probe import encode
        for i,clip in enumerate(clips):
            media[i] = directory/f'wire-{i}.mkv'
            encode(os.environ['GA_FIRE_ENCODER'],clip,media[i])
    # This legacy AVI cannot seek back at EOF. Remux without re-encoding
    # and verify the decoded frames before permitting continuous playback.
    for i,src in enumerate(media):
        if src.name != 'testpos13.829.avi':
            continue
        exe = [os.environ['GA_FIRE_ENCODER'],'-nostdin','-loglevel','error']
        dest = directory/'clocked.mkv'
        subprocess.run([*exe,'-i',str(src),'-map','0:v:0','-c:v','copy',str(dest)],check=True,timeout=25)
        def digest(path):
            return subprocess.check_output([*exe,'-i',str(path),'-an','-f','hash','-'],timeout=25)
        assert digest(dest)==digest(src)
        media[i] = dest
        if verified_inputs is not None:
            verified_inputs[dest] = src
    with socket.socket() as first, socket.socket() as second:
        for sock in (first,second):
            sock.bind(('127.0.0.1',0))
        http = '127.0.0.1:'+str(first.getsockname()[1])
        tcp = '127.0.0.1:'+str(second.getsockname()[1])
    api, rtsp = 'http://'+http, 'rtsp://'+tcp
    names = ['cam'+uuid4().hex for _ in clips]
    config = directory/'relay.yml'
    config.write_text(f'api: yes\napiAddress: {http}\nrtspAddress: {tcp}\nrtspTransports: [tcp]\nwriteQueueSize: 2048\n'
                      'rtmp: no\nsrt: no\nwebrtc: no\nhls: no\nmoq: no\npaths:\n'
                      +''.join(f'  {name}:\n' for name in names))
    def launch(cmd):
        return spawn(stack,cmd,stdout=subprocess.DEVNULL,stdin=subprocess.DEVNULL)
    relay = launch([os.environ['GA_FIRE_RELAY'],str(config)])
    for _ in range(80):
        assert relay.poll() is None
        try:
            with socket.create_connection(('127.0.0.1',int(http.split(':')[1])),.1):
                break
        except OSError:
            time.sleep(.1)
    else:
        raise TimeoutError('Loopback relay not ready')
    from scripts.fire_wire_probe import ENCODER
    codec = ('-an','-c:v','copy') if encoded or passthrough else ENCODER
    senders = [launch([os.environ['GA_FIRE_ENCODER'],'-nostdin','-loglevel','error','-re',
        *(['-stream_loop','-1'] if repeat else []),'-i',str(source),*codec,'-f','rtsp',
        '-rtsp_transport','tcp',rtsp+'/'+name]) for name,source in zip(names,media,strict=True)]
    time.sleep(1.8)
    assert all(p.poll() is None for p in senders)
    return api,rtsp,names,senders


def connect(client, app, subjects, names, api, rtsp, *, already=(), keep_open=False):
    gateway_id = '/api/media/gateways'
    gate = _ok(client.post(gateway_id,json=dict(name='林区观测',api_origin=api,rtsp_origin=rtsp)))
    for _ in range(20):
        gate = _ok(client.post(gateway_id+'/'+gate['id']+'/discover',json=dict(version=gate['version'])))
        assert gate['status']=='ready'
        ready = {c['path'] for c in gate['inventory']['channels'] if c['ready'] and 'H264' in c['tracks']}
        if set(names)==ready:
            break
        time.sleep(.4)
    assert set(names)==ready
    channels = {}
    for subject,key in zip(subjects,names,strict=True):
        ch = _ok(client.post('/api/media/channels',json=dict(gateway_id=gate['id'],
            gateway_version=gate['version'],path=key,name=subject+'瞭望台',read_authorized=True)))
        channels[subject] = ch['id']
    endpoint = app+'/video-watch'
    for subject,channel in channels.items():
        row, = [r for r in _ok(client.get(endpoint))['rows'] if r['subject']==subject]
        option, = [c for c in row['channels'] if c['id']==channel]
        command = {key:row[key] for key in ('grant_id','version','grant_version')}
        _ok(client.put(endpoint,json=dict(command,action='start',channel_id=channel,continuous=True,
                                        keep_open=keep_open,
                                        monitoring_consent=(option['keep_open'] if keep_open else option)['continuous_consent'])))
    active = _ok(client.get(endpoint))['rows']
    assert {r['channel_id'] for r in active if r['current'] and r['continuous']}==set(channels.values()) | set(already)
    return channels


def records(wid, channels, sources_by_subject, start):
    def elapsed(t):
        return round((t-start).total_seconds(),4) if t else None
    with Session(engine()) as db:
        def rows(model):
            return db.scalars(select(model).filter_by(workspace_id=wid).order_by(model.created_at)).all()
        selected = {w.channel_id:w for w in rows(IndustryVideoWatch)}
        reservations = rows(VideoReadReservation)
        receipts = {r.id:r for r in reservations}
        captures = db.scalars(select(Audit).filter_by(workspace_id=wid,action='industry.video.captured')
                              .order_by(Audit.created_at)).all()
        traces = []
        alerts = rows(IndustryAlarm)
        proofs = {a.object_id: a.data for a in db.scalars(select(Audit).filter_by(
            workspace_id=wid, action='industry.video.frame'))}
        hints = db.execute(select(FireFrame, Observation.source_id)
            .join(Observation,Observation.id==FireFrame.signal)
            .where(FireFrame.workspace_id==wid,Observation.workspace_id==wid,
                   FireFrame.data['hint'].as_string().is_not(None))).all()
        created = {a.data['signal_id']:a.object_id for a in db.scalars(select(Audit)
                       .filter_by(workspace_id=wid,action='industry.alert.created'))}
        for subject,channel in channels.items():
            watch = selected[channel]
            series = []
            for record in captures:
                if record.object_id != watch.id:
                    continue
                data = record.data
                receipt = receipts[data['receipt']]
                assert receipt.channel_id == channel
                first, last = (datetime.fromisoformat(data[k]) for k in ('first','last'))
                assert receipt.created_at <= first <= last <= record.created_at
                assert data['decode_samples'] == data['samples']
                assert last <= datetime.fromisoformat(data["last_received_at"]) <= record.created_at
                series.append(dict(request=elapsed(receipt.created_at),first=elapsed(first),last=elapsed(last),
                                   complete=elapsed(record.created_at),samples=data['samples'],
                                   worst_pipe_ms=data['max_decode_wait_us']/1000,
                                   internal_gaps=data['gaps'],resets=data['resets'],missing=data['missing']))
            alarms = []
            for alarm in alerts:
                obs = db.get(Observation, alarm.signal_id)
                if obs.source_id != sources_by_subject[subject]['source_id']:
                    continue
                task = db.get(IndustryTask,alarm.task_id)
                assert task.urgent and task.subject == subject and obs.entity_id==sources_by_subject[subject]['entity_id']
                opened = created.get(obs.id) == task.id
                shown = shown_at(db,wid,task.id,obs.id) if opened else None
                assert obs.observed_at <= obs.created_at <= alarm.created_at
                proof = proofs[obs.id]
                delivery = datetime.fromisoformat(proof['reader_received_at'])
                assert obs.observed_at <= delivery <= obs.created_at
                if shown:
                    assert opened and task.created_at <= shown
                alarms.append(dict(captured=elapsed(obs.observed_at),received=elapsed(delivery),
                                   persisted=elapsed(obs.created_at),
                                   alarm=elapsed(alarm.created_at),new=opened,shown=elapsed(shown)))
            leads = [f for f,source in hints if source==sources_by_subject[subject]['source_id']]
            traces.append(dict(segments=series,requests=sum(r.channel_id==channel for r in reservations),
                               hints=len(leads),locations=sum('review_cue' in f.data for f in leads),
                               alarms=alarms,issue=watch.data.get('issue')))
        assert sum(len(t['alarms']) for t in traces)==len(alerts)
        return traces


def stop(client, url, channel):
    item, = [r for r in _ok(client.get(url))['rows'] if r['channel_id']==channel and r['active']]
    _ok(client.put(url,json=dict(action='stop',**{k:item[k] for k in ('grant_id','grant_version','version')})))


@pytest.mark.skipif(os.getenv('GA_FIRE_RTSP_TRIAL') not in ('1','extended','trace'),reason='Opt in to local camera fleet')
def test_loopback_rotation_to_signed_display(client,account,monkeypatch,tmp_path):
    trace = os.environ['GA_FIRE_RTSP_TRIAL']=='trace'
    extended = trace or os.environ['GA_FIRE_RTSP_TRIAL']=='extended'
    clips = sources((Path(os.environ['GA_FIRE_TEMPORAL'])/'FIRESENSE').resolve(),extended)
    expanded = 4 < len(clips) <= settings().video_watch_readers
    # Cover at least the same amount of authorized reading time as seven
    # short rotations (84 s). Verify the actual committed capture spans too.
    minimum = (3 if extended else 2) if expanded else (7 if extended else 2)
    folder = Path(os.environ['GA_FIRE_RTSP_OUTPUT'])
    folder.mkdir(parents=True,exist_ok=False,mode=0o700)
    for station in _station(client,account):
        wid,url,_,change,_ = station
        _ok(change('stop'))
        endpoint = url+'/video-watch'
        mapping = dict(islice(devices(client,url),len(clips)))
        assert len(mapping)==len(clips)
        with ExitStack() as stack:
            api,rtsp,names,pubs = gateway(stack,clips,tmp_path,encoded=trace)
            monkeypatch.setenv('GA_MEDIA_ALLOWED_ORIGINS',api+','+rtsp)
            monkeypatch.setattr(settings(),'media_allowed_origins',api+','+rtsp)
            channels = connect(client,url,mapping,names,api,rtsp)
            with _duty_browser(client,account,station,monkeypatch,tmp_path,viewer=__file__) as (_,browser):
                with runner(wid,tmp_path,trace=trace) as worker:
                    began = now()
                    end = time.monotonic()+(136 if extended else 83)
                    while time.monotonic()<end:
                        assert worker.poll() is None and browser.poll() is None and all(p.poll() is None for p in pubs)
                        traces = records(wid,channels,mapping,began)
                        (folder/'last.json').write_text(json.dumps(traces,ensure_ascii=False))
                        if min(len(t['segments']) for t in traces)>=minimum:
                            break
                        time.sleep(1)
                    if trace and os.getenv('GA_FIRE_VERIFY_PAIRS') == '1':
                        from tests.fire_wire_trace import verify_pairs
                        verify_pairs(client, wid, url, channels, folder)
                    # Stop a live read by its original watch, leaving the others enabled.
                    state = _ok(client.get(endpoint))['rows']
                    for item in state:
                        if item['pending_hints']:
                            ref = endpoint+'/'+item['grant_id']+'/review'
                            hint = _ok(client.get(ref+'?view=hints'))['frames'][0]
                            image = client.get(ref+'/hint/'+hint['id'])
                            assert image.status_code==200 and image.content[:2]==b'\xff\xd8'
                    live = [r for r in state if r['streaming']]
                    assert live, 'Expected at least one active receiver'
                    first = live[0]['channel_id']
                    stop(client,endpoint,first)
                    stopped = now()
                    time.sleep(4)
                    assert not any(r['active'] and r['channel_id']==first for r in _ok(client.get(endpoint))['rows'])
                    with Session(engine()) as db:
                        assert not db.scalar(select(VideoReadReservation.id).filter_by(workspace_id=wid,channel_id=first)
                                             .where(VideoReadReservation.created_at>stopped))
                        source = mapping[live[0]['subject']]['source_id']
                        assert not db.scalar(select(Observation.id).filter_by(workspace_id=wid,source_id=source)
                                             .where(Observation.created_at>stopped))
                    for ch in channels.values():
                        if ch!=first:
                            stop(client,endpoint,ch)
                    assert all(not r['active'] for r in _ok(client.get(endpoint))['rows'])
                    time.sleep(4)
                # A worker may open another task just before shutdown. Freeze
                # the producer first, then allow normal visibility polls only.
                end = time.monotonic()+20
                while True:
                    traces = records(wid,channels,mapping,began)
                    opened = [a for t in traces for a in t['alarms'] if a['new']]
                    if all(a['shown'] is not None for a in opened) or time.monotonic()>=end:
                        break
                    assert browser.poll() is None
                    time.sleep(.5)
                (tmp_path/'total').write_text(str(len(opened)))
                (tmp_path/'total').rename(tmp_path/'stop')
            engine().dispose()
            with Session(engine()) as db:
                assert not db.scalar(select(IndustryVideoWatch.id).filter_by(workspace_id=wid,enabled=True))
            (folder/'delivery.png').write_bytes((tmp_path/'delivery.png').read_bytes())
            payload = dict(source=MANIFEST,files=[c.name for c in clips], provider=os.getenv('GA_SMOKE_PROVIDER','cpu'),
                           readers=settings().video_watch_readers,
                           traces=traces,received_cards=int((tmp_path/'visible').read_text()),revoked=True)
            (folder/'delivery.json').write_text(json.dumps(payload,ensure_ascii=False,allow_nan=False))
            if trace:
                from tests.fire_wire_trace import verify
                verify(wid,channels,clips,tmp_path,folder,payload)
            assert all(len(t['segments'])>=minimum for t in traces)
            if expanded:
                assert all(sum(s['last']-s['first'] for s in t['segments']) >= 28*minimum
                           for t in traces)
            assert opened, 'No new alarm reached the workbench'
            if len(opened)<=20:
                assert payload['received_cards']==len(opened)
            assert all(a['shown'] is not None and a['shown'] >= a['alarm'] for a in opened), (
                'At least one new alarm lacks a valid visible-card receipt')
            assert all(not t['issue'] for t in traces)
