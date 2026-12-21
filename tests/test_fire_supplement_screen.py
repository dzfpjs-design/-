"""Isolated mixed-camera replay. Real original photos, synthetic switch, no site claims."""
from datetime import timedelta
from hashlib import sha256
import json
import os
from pathlib import Path
import subprocess
import sys
import time


def browser():
    from playwright.sync_api import expect,sync_playwright
    from urllib.parse import urlsplit
    site,login,password,path,independent,expected = json.load(sys.stdin)
    folder = Path(path)
    def digests(images):
        return images.evaluate_all("""imgs=>Promise.all(imgs.map(async i=>{
            await i.decode()
            const buf = await (await fetch(i.currentSrc)).arrayBuffer()
            const hash = await crypto.subtle.digest('SHA-256',buf)
            return Array.from(new Uint8Array(hash),n=>n.toString(16).padStart(2,'0')).join('')
        }))""")
    with sync_playwright() as pw:
        chrome = pw.chromium.launch()
        for width in (1330,390):
            page = chrome.new_page(viewport=dict(width=width,height=850),locale='zh-CN',
                                   timezone_id='Asia/Shanghai',service_workers='block')
            errors = []
            page.on('pageerror',lambda e:errors.append(type(e).__name__))
            page.set_default_timeout(9500)
            page.route("**/*", lambda r:r.continue_() if urlsplit(r.request.url).netloc==urlsplit(site).netloc
                       else r.abort())
            page.goto(site)
            page.locator("input[autocomplete=username]").fill(login)
            page.locator("input[type=password]").fill(password)
            page.locator("form button").first.click()
            bell = page.locator('.ia-alert-toggle')
            expect(bell).to_contain_text('待签收 2')
            page.reload()
            expect(bell).to_contain_text('待签收 2')
            expect(page.locator('.ia-alert-item b').filter(has_text='单独核查')).to_have_count(1)
            bell.click()
            page.get_by_role('button',name='智能体管理',exact=True).click()
            page.get_by_role('button',name='视频值守',exact=True).click()
            card = page.locator('.iv-camera').filter(has_text='已补查原区域')
            expect(card).to_have_count(1)
            expect(card).to_contain_text('视野待核')
            expect(card.locator('.iv-alarm')).to_contain_text('疑似烟雾')
            image = card.locator('.iv-result .ia-thumb img')
            expect(image).to_be_visible()
            assert digests(image)==[independent]
            assert card.evaluate('e=>e.scrollWidth<=e.clientWidth+1')
            card.screenshot(path=folder/f'watch-{width}.png')
            card.get_by_role('button',name='查看原事件').click()
            for attempt in range(2):
                if attempt:
                    page.reload()
                pair = page.get_by_role('region',name='多机位对照')
                expect(pair).to_contain_text('补拍画面')
                originals = pair.locator('.ia-thumb img')
                expect(originals).to_have_count(2)
                assert digests(originals)==expected and independent not in expected
                assert pair.evaluate('e=>e.scrollWidth<=e.clientWidth+1')
            pair.screenshot(path=folder/f'compared-{width}.png')
            assert not errors
            page.close()
        chrome.close()


def verify_persisted():
    """Read originals through the API from a second process with no capture or detector fixtures."""
    from ipaddress import ip_address
    from fastapi.testclient import TestClient
    from sqlalchemy.engine import make_url
    connection = make_url(os.environ['GA_DATABASE_URL'])
    assert ip_address(connection.host).is_loopback and connection.database.startswith('ga_test_')
    from generic_agents.api import app
    wid, cookies, original, separate = json.load(sys.stdin)
    with TestClient(app,cookies=cookies,headers={'X-Workspace-ID':wid}) as client:
        for (task, signal, digest), other in ((original,separate),(separate,original)):
            detail = client.get(task)
            assert detail.status_code==200
            items = detail.json()['incident_evidence']['items']
            assert not any(it.get('frame')==other[1] for it in items)
            if task==original[0]:
                assert [it['frame'] for it in items if it.get('supplement')]==[signal]
            image = client.get(task+'/frames/'+signal)
            assert image.status_code==200 and sha256(image.content).hexdigest()==digest
            assert client.get(task+'/frames/'+other[1]).status_code==404


if __name__=='__main__':
    if sys.argv[1:]==['--verify-persisted']:
        verify_persisted()
    else:
        browser()
else:
    import pytest
    from generic_agents.config import settings
    from generic_agents.db import engine
    from generic_agents.fire_media_clock import Capture
    from generic_agents.models import now
    from scripts.fire_watch_timed import ARCHIVE,photo,verified_json
    from scripts.fire_watch_reference import controls_for
    from tests.test_fire_continuous_watch import start
    from tests.test_fire_hint_browser import _workbench
    from tests.test_fire_other_view import opening
    from tests.test_fire_other_view_browser import PINS
    from tests.test_fire_supplement_burst import logs
    from tests.test_industry_video import _station,process,worker
    from tests.test_setup_trial import _ok

    def camera_switch(monkeypatch, *, before_lock=False):
        clocks = Path(os.environ['GA_FIRE_PROJECT_CLOCKS'])
        _,source,_ = next(v for v in controls_for(clocks) if v[0]=='project06')
        switched = (source/'236.jpg').read_bytes()
        independent = sha256(switched).hexdigest()
        assert independent=='117e0119e99389014846d8ea38600e0885eae40be3c65f9ef568cb9ca2a3961b'
        root = Path(os.environ['GA_FIRE_REFERENCE_PHOTOS'])
        fixed = verified_json(root/'index.json',ARCHIVE)['clips']['project07-label']['frames'][:3]
        timeline = [(v['t_ms'],photo(root,v['file'],v['sha256'])) for v in fixed]
        assert [t for t,_ in timeline]==[0,2000,4000]
        if before_lock:
            timeline.pop()
        timeline.append((4500,switched))
        def read(gateway,channel,deadline,permit,submit):
            batch = Capture()
            began = now()
            for i,(ms,raw) in enumerate(timeline):
                batch.append((began+timedelta(milliseconds=ms),raw))
                batch.media.append((ms*1000,i+1))
            time.sleep(4.51)
            permit()
            submit(batch)
        monkeypatch.setattr(worker,'read_segment',read)
        return timeline

    @pytest.mark.skipif(not os.getenv('GA_FIRE_PROJECT_CLOCKS'),reason='Needs verified original camera files')
    def test_real_smoke_before_view_lock_stays_separate_from_sensor(client,account,monkeypatch):
        from sqlalchemy import select
        from sqlalchemy.orm import Session
        from generic_agents.fire_review import FireFrame
        from generic_agents.industry_automation import IndustryAlarm
        from generic_agents.industry_worker import process_workspace
        from tests.test_fire_obscured_evidence import locate
        from tests.test_industry_observation import _ingest

        for active in _station(client,account):
            wid,url,current,_,sensor = active
            start(client,active)
            other = _ingest(client,sensor,{'smoke_concentration':87})
            process_workspace(wid)
            timeline = camera_switch(monkeypatch,before_lock=True)
            assert worker.watch_once(wid)
            latest = current()['latest']
            assert latest['view_check']=='unconfirmed' and latest['alarm']
            signal = latest['signal']
            for _ in logs(wid):
                process(wid)
            engine().dispose()
            with Session(engine()) as db:
                tasks = {v.signal_id:v.task_id for v in db.scalars(
                    select(IndustryAlarm).filter_by(workspace_id=wid))}
                assert tasks[signal]!=tasks[other]
                assert db.scalar(select(FireFrame.id).filter_by(workspace_id=wid,signal=signal)) is None
            path = url+'/tasks/'+tasks[signal]
            locate(client,path)
            evidence = _ok(client.get(path))['incident_evidence']
            frame, = [v for v in evidence['items'] if v.get('frame')==signal]
            assert frame['triggered'] and frame['use']=='需补充观测'
            assert '摄像头' not in evidence['fusion']['sources']
            assert client.get(path+'/frames/'+signal).content==timeline[-1][1]

    @pytest.mark.skipif(not os.getenv('GA_FIRE_PROJECT_CLOCKS'),reason='Needs verified original camera files')
    def test_actual_alarm_and_original_area_survive_reload(client,account,monkeypatch,tmp_path):
        from uuid import uuid4
        known,pin = PINS[0]
        original = (Path(os.environ['GA_FIRE_TUNE'])/'data/timeline'/(known+'.watch.jpg')).read_bytes()
        assert sha256(original).hexdigest()==pin
        for active in _station(client,account):
            wid,url,current,_,_ = active
            start(client,active)
            out, = worker.infer([(now(),original)],dict(scope_id=wid,source_id=str(uuid4()),
                                  view_id='b'*64,threshold=.5),worker.models())
            assert out['alarm']
            path = opening(client,active,original,out['smoke_probability'])
            timeline = camera_switch(monkeypatch)
            switched = timeline[-1][1]
            independent = sha256(switched).hexdigest()
            assert worker.watch_once(wid)
            engine().dispose()
            row = current()
            assert not row['issue'] and row['latest']['view_check']=='transition'
            assert row['latest']['alarm'] and row['supplement']['task_id']==path.split('/')[-1]
            assert row['latest']['at']!=row['supplement']['at']
            frames = logs(wid)
            assert len(frames)==2
            for _ in frames:
                process(wid)
            engine().dispose()
            original_case = _ok(client.get(path))['incident_evidence']['items']
            extra, = [x for x in original_case if x.get('supplement')]
            assert client.get(path+'/frames/'+extra['frame']).content==timeline[2][1]
            alert, = [x for x in _ok(client.get(url+'/alerts'))['items'] if '单独核查' in x['title']]
            alarm_path = url+'/tasks/'+alert['id']
            assert client.get(alarm_path+'/frames/'+row['latest']['signal']).content==switched
            assert not any(x.get('frame')==row['latest']['signal'] for x in original_case)
            with _workbench(active,monkeypatch) as link:
                supplement_pin = sha256(timeline[2][1]).hexdigest()
                payload = [link,*account[:2],str(tmp_path),independent,[pin,supplement_pin]]
                subprocess.run([os.environ['GA_PLAYWRIGHT_PYTHON'],__file__],input=json.dumps(payload),
                               text=True,check=True,timeout=75)
            engine().dispose()
            verify = [wid,dict(client.cookies),[path,extra['frame'],supplement_pin],
                      [alarm_path,row['latest']['signal'],independent]]
            subprocess.run([sys.executable,__file__,'--verify-persisted'],input=json.dumps(verify),
                           env=dict(os.environ,GA_STORAGE_DIR=str(settings().storage_dir)),
                           text=True,check=True,timeout=45)
