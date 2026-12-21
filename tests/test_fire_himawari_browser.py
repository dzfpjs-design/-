"""Use real grants, UI and login, with no satellite worker or external browser traffic."""
import json
import os
from pathlib import Path
import subprocess
import sys
import threading
import time
from urllib.parse import urlsplit

POINT = dict(longitude=117.62, latitude=24.51,
             fixed_sources=[dict(longitude=117.63, latitude=24.52, radius_m=350.5)])


def verify():
    from playwright.sync_api import sync_playwright

    url, username, password, entity, directory = json.load(sys.stdin)
    origin = urlsplit(url).netloc
    errors = []

    def local(route):
        target = urlsplit(route.request.url)
        if target.scheme == 'http' and target.netloc == origin:
            route.continue_()
        else:
            route.abort()

    def button(node, name):
        return node.get_by_role('button', name=name, exact=True)

    def field(name):
        return dialog.get_by_label(name, exact=True)

    def enter(width, height):
        ctx = browser.new_context(viewport=dict(width=width, height=height), locale='zh-CN',
                                  service_workers='block')
        ctx.route('**/*', local)
        tab = ctx.new_page()
        tab.set_default_timeout(9000)
        tab.on('pageerror', lambda exc: errors.append(type(exc).__name__))
        tab.goto(url)
        tab.locator('input[autocomplete=username]').fill(username)
        tab.locator('input[type=password]').fill(password)
        tab.locator('form button').first.click()
        if entity not in ('case-images','case-adjacent','case-closed'):
            button(tab, '智能体管理').wait_for()
        return ctx, tab

    def sources():
        button(page, '智能体管理').click()
        panel = page.get_by_role('dialog', name='智能体管理', exact=True)
        button(panel, '监测来源').click()
        return panel

    def inspect(name):
        assert dialog.evaluate('n=>n.scrollWidth<=n.clientWidth+1')
        assert dialog.evaluate('n=>n.getBoundingClientRect().left>=-1 && n.getBoundingClientRect().right<=innerWidth+1')
        dialog.screenshot(path=str(Path(directory)/(name+'.png')))

    def capture(name, method, suffix='/observation-grants'):
        with page.expect_response(lambda r: r.request.method == method and urlsplit(r.url).path.endswith(suffix)) as reply:
            button(dialog, name).click()
            assert reply.value.ok, (name, reply.value.status, reply.value.json().get('detail'))
        return reply.value

    def status(state):
        block = dialog.locator('.ia-satellite-status[data-state="'+state+'"]')
        block.wait_for()
        text = block.inner_text()
        assert 'JMA / NOAA' in text and '固定热源 1 处' in text
        assert '117.62' in text and '24.51' in text
        assert ('等待接收' if state == 'waiting' else '已停止接收') in text

    def save(name, expected, bound=True):
        response = capture(name, 'PUT')
        sent = response.request.post_data_json
        assert 'himawari_status' not in sent and 'himawari' in sent
        assert sent['himawari'] == expected and sent['bound'] is bound
        assert sent['metric'] == 'thermal_anomaly' and sent['max_age_seconds'] == 1800
        dialog.get_by_text('已保存', exact=True).wait_for()

    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(headless=True)
        context, page = enter(807, 636)
        if entity in ('case-images','case-adjacent','case-closed'):
            for width in (807,390):
                if width == 390:
                    context.close()
                    context, page = enter(390,844)
                page.clock.install()
                if entity == 'case-closed':
                    button(page.locator('.ia-filters'), '已归档').click()
                    entry = page.locator('button.ia-row').filter(has_text='疑似烟雾').first
                else:
                    entry = page.locator('button.ia-row').filter(has_text='紧急').first
                entry.click()
                assert not button(page, '智能体管理').count()
                section = page.locator('section.ia-incident-evidence')
                group = section.locator('details').filter(has_text='多源观测')
                group.wait_for()
                if not group.evaluate('el=>el.open'):
                    group.locator('summary').click()
                rows = group.locator('.ia-report').filter(has_text='葵花九号')
                assert rows.count() == 2
                rows.first.scroll_into_view_if_needed()
                group.screenshot(path=str(Path(directory)/f'{entity}-sources-{width}.png'))
                viewer = page.get_by_role('dialog', name='葵花九号红外影像')
                if entity == 'case-closed':
                    # A signed location can change even when the image time is identical.
                    def previous_snapshot(route):
                        response = route.fetch()
                        stale = dict(response.json(),evidence='superseded')
                        route.fulfill(response=response,json=stale)
                    page.route('**/tasks/*/infrared/*', previous_snapshot, times=1)
                    button(rows.first, '查看红外影像').click()
                    viewer.get_by_text('事件观测已更新或无法查看，请重新打开事件。',exact=False).wait_for()
                    assert not viewer.locator('canvas').count()
                    button(viewer,'重新加载').click()
                elif width == 807:
                    page.route('**/tasks/*/infrared/*',lambda r:r.fulfill(status=503),times=1)
                    button(rows.first, '查看红外影像').click()
                    button(viewer, '重新加载').click()
                else:
                    button(rows.first, '查看红外影像').click()
                viewer.locator('canvas[aria-label="本次观测"]').wait_for()
                assert viewer.locator('canvas').count()==2 and '事件观测' in viewer.locator('.ihi-location').inner_text()
                assert viewer.evaluate('n=>n.scrollWidth<=n.clientWidth+1 && n.scrollHeight<=n.clientHeight+1')
                position = viewer.locator('#ihi-position')
                page.screenshot(path=str(Path(directory)/f'{entity}-infrared-{width}.png'))
                if entity=='case-adjacent':
                    assert '事件所在像元' in position.inner_text()
                    button(viewer,'监测点').click()
                else:
                    assert '同一像元' in position.inner_text()
                values = viewer.locator('output').all_inner_texts()
                assert '285.98 K' in values[0] and '286.81 K' in values[1]
                button(viewer, '中红外 B07').click()
                viewer.locator('canvas[aria-label="本次观测"]').press('ArrowUp')
                moved = viewer.locator('output').all_inner_texts()
                assert moved != values
                page.clock.fast_forward(21000)
                assert button(viewer, '中红外 B07').get_attribute('aria-pressed') == 'true'
                assert viewer.locator('output').all_inner_texts()==moved
                if entity=='case-closed':
                    page.route('**/tasks/*',lambda r:r.fulfill(status=403),times=1)
                    page.clock.fast_forward(21000)
                    viewer.locator('canvas').first.wait_for(state='detached')
                    assert not viewer.locator('canvas').count()
                button(viewer, '关闭').click()
                viewer.wait_for(state='detached')
                button(rows.last, '查看红外影像').click()
                viewer.locator('canvas[aria-label="本次观测"]').wait_for()
                if entity=='case-adjacent':
                    button(viewer,'监测点').click()
                assert viewer.locator('canvas').count()==1 and '285.98 K' in viewer.locator('output').inner_text()
                button(viewer, '关闭').click()
                viewer.wait_for(state='detached')
            assert not errors
            browser.close()
            return
        if entity == 'infrared':
            page.clock.install()
        dialog = sources()
        if entity in ('interrupted','waiting-image','resumed'):
            state, expected = {
                'interrupted': ('interrupted',('卫星运行状态','未采用','本次影像时间','上次观测','下次接收')),
                'waiting-image': ('waiting',('暂未收到','本次影像时间','上次观测','下次重试')),
                'resumed': ('processed',('已分析','观测','下次接收')),
            }[entity]
            for width in (807,390):
                if width==390:
                    context.close()
                    context,page=enter(390,844)
                    dialog=sources()
                panel=dialog.locator(f'.ia-satellite-status[data-state="{state}"]')
                panel.wait_for()
                message=panel.inner_text()
                assert all(t in message for t in expected),message
                assert '核对接收设置' not in message and panel.evaluate('n=>n.scrollWidth<=n.clientWidth+1')
                if entity=='resumed':
                    assert not any(t in message for t in ('暂未收到','本次影像时间','上次观测'))
                else:
                    assert '已分析' not in message and not panel.locator('canvas').count()
                panel.screenshot(path=str(Path(directory)/f'{entity}-{width}.png'))
            assert not errors
            browser.close()
            return
        if entity == 'solar':
            for width in (807,390):
                if width==390:
                    context.close()
                    context,page=enter(390,844)
                    dialog=sources()
                panel=dialog.locator('.ia-satellite-status[data-state="solar"]')
                panel.wait_for()
                message=panel.inner_text()
                assert all(t in message for t in ('可能受太阳光干扰','未采用','受影响时次','下次接收'))
                assert '核对接收设置' not in message and '重试' not in message
                assert panel.evaluate('n=>n.scrollWidth<=n.clientWidth+1')
                panel.screenshot(path=str(Path(directory)/f'solar-{width}.png'))
            assert not errors
            browser.close()
            return
        if entity == 'infrared':
            for width, height in ((807,636), (390,844)):
                if width == 390:
                    context.close()
                    context, page = enter(width, height)
                    dialog = sources()
                viewer = page.get_by_role('dialog', name='葵花九号红外影像')
                if width == 807:
                    page.route('**/himawari/*/images', lambda r: r.abort(), times=1)
                    button(dialog, '查看红外影像').click()
                    button(viewer, '重新加载').click()
                else:
                    button(dialog, '查看红外影像').click()
                canvas = viewer.locator('canvas[aria-label="本次观测"]')
                canvas.wait_for()
                assert viewer.locator('canvas').count() == 2
                assert viewer.evaluate('n=>n.scrollWidth<=n.clientWidth+1')
                before, after = viewer.locator('output').all_inner_texts()
                assert '285.98 K' in before and '285.06 K' in before
                assert '286.81 K' in after and '286.98 K' in after
                page.screenshot(path=str(Path(directory)/f'infrared-{width}.png'))
                for name in ('中红外 B07','热红外 B13','双波段温差'):
                    button(viewer, name).click()
                    assert button(viewer, name).get_attribute('aria-pressed') == 'true'
                canvas.press('ArrowUp')
                assert viewer.locator('output').all_inner_texts() != [before, after]
                button(viewer, '回到监测点').click()
                assert viewer.locator('output').all_inner_texts() == [before, after]
                if width == 807:
                    # Hold the next scope refresh open. Previously a hung request
                    # could leave a revoked frame on screen indefinitely.
                    held = []
                    page.route('**/observation-grants', lambda r: held.append(r), times=1)
                    with page.expect_request('**/observation-grants'):
                        page.clock.fast_forward(31000)
                    page.clock.fast_forward(16000)
                    viewer.wait_for(state='detached')
                    dialog.get_by_text('接收状态未能更新，请重试。').wait_for()
                    assert button(dialog, '查看红外影像').count() == 0
                    assert len(held) == 1
                    held.pop().abort()
                    button(dialog, '刷新状态').click()
                    button(dialog, '查看红外影像').wait_for()
                else:
                    button(viewer, '关闭').click()
                    viewer.wait_for(state='detached')
            assert not errors
            browser.close()
            return
        if entity in ('current','current-source'):
            panel = dialog.locator('.ia-satellite-status[data-state="processed"]')
            panel.wait_for()
            assert all(t in panel.inner_text() for t in ('JMA / NOAA', '观测', '接收'))
            inspect('current-station')
            if button(panel, '查看红外影像').count():
                button(panel, '查看红外影像').click()
                viewer = page.get_by_role('dialog', name='葵花九号红外影像')
                viewer.locator('canvas[aria-label="本次观测"]').wait_for()
                assert viewer.locator('canvas').count() == 1
                for w, h in ((807,636), (320,568), (1280,780)):
                    page.set_viewport_size(dict(width=w, height=h))
                    viewer.locator('canvas[aria-label="本次观测"]').wait_for()
                    page.screenshot(path=str(Path(directory)/f'current-infrared-{w}.png'))
                    assert viewer.evaluate('n=>n.scrollWidth<=n.clientWidth+1 && n.scrollHeight<=n.clientHeight+1')
                page.set_viewport_size(dict(width=807, height=636))
                button(viewer, '关闭').click()
                viewer.wait_for(state='detached')
            if entity == 'current-source':
                assert not errors
                browser.close()
                return
            button(dialog, '关闭').click()
            page.reload()
            page.locator('button.ia-row').filter(has_text='紧急').first.click()
            reports = page.locator('section.ia-incident-evidence .ia-observations')
            satellite = reports.locator('.ia-report').filter(has_text='葵花九号')
            satellite.wait_for()
            assert all(t in satellite.inner_text() for t in ('观测', '接收', 'JMA / NOAA'))
            assert reports.evaluate('n=>n.scrollWidth<=n.clientWidth+1')
            reports.screenshot(path=str(Path(directory)/'current-evidence.png'))
            assert not errors
            browser.close()
            return
        empty = entity is None
        if empty:
            button(dialog, '添加监测对象').wait_for()
            inspect('empty-monitoring')
        pair = capture('登记并发布葵花九号', 'POST', '/observation-grants/himawari').json()
        if empty:
            button(dialog, '接入葵花九号').wait_for()
            button(dialog, '添加监测对象').click()
            field('监测对象名称').fill('  ')
            assert button(dialog,'保存对象').is_disabled()
            field('监测对象名称').fill('北区二号林班')
            site = capture('保存对象','POST','/observation-grants/monitoring-objects').json()
            entity = site['id']
        automatic = dialog.get_by_role('checkbox', name='自动接收葵花九号')
        automatic.wait_for()
        assert automatic.is_checked()
        if empty:
            assert field('监测对象').input_value() == entity
        assert field('监测设备').input_value() == pair['source_id']
        assert field('识别能力').input_value() == pair['extractor_id']
        assert field('来源类型').input_value() == 'satellite'
        assert field('监测指标').input_value() == 'thermal_anomaly'
        field('监测对象').select_option(entity)
        assert field('经度').input_value() == field('纬度').input_value() == ''
        assert field('数据有效期').input_value() == '1800'
        assert button(dialog, '保存来源').is_disabled()
        field('经度').fill('117.62')
        field('纬度').fill('24.51')
        dialog.locator('.ia-fixed-heat summary').click()
        button(dialog, '添加固定热源').click()
        field('固定热源 1 经度').fill('117.63')
        field('固定热源 1 纬度').fill('24.52')
        field('固定热源 1 半径').fill('99')
        assert button(dialog, '保存来源').is_disabled()
        field('固定热源 1 半径').fill('350.5')
        button(dialog, '添加固定热源').click()
        assert button(dialog, '保存来源').is_disabled()
        button(dialog, '移除固定热源 2').click()
        field('数据有效期').fill('1199')
        assert button(dialog, '保存来源').is_disabled()
        field('数据有效期').fill('1800')
        inspect('himawari-config')
        save('保存来源', POINT)
        status('waiting')
        page.reload()
        dialog = sources()
        status('waiting')
        assert not button(dialog, '登记并发布葵花九号').count()
        capture('刷新状态', 'GET')
        status('waiting')
        context.close()

        context, page = enter(390, 844)
        dialog = sources()
        status('waiting')
        inspect('himawari-waiting-narrow')
        button(dialog, '修改').click()
        dialog.locator('.ia-fixed-heat summary').click()
        assert float(field('固定热源 1 半径').input_value()) == 350.5
        assert float(field('固定热源 1 纬度').input_value()) == 24.52
        assert float(field('固定热源 1 经度').input_value()) == 117.63
        inspect('himawari-edit-narrow')
        button(dialog, '取消').click()
        save('停用', POINT, bound=False)
        status('stopped')
        inspect('himawari-stopped')
        save('启用', POINT)
        status('waiting')
        button(dialog, '修改').click()
        dialog.get_by_role('checkbox', name='自动接收葵花九号').uncheck()
        assert not field('经度').count()
        save('停用并清除设置', None, bound=False)
        page.reload()
        dialog = sources()
        button(dialog, '接入葵花九号').wait_for()
        assert not dialog.locator('.ia-satellite-status').count()
        button(dialog, '修改').click()
        assert not dialog.get_by_role('checkbox', name='自动接收葵花九号').is_checked()
        assert not errors
        context.close()
        browser.close()


if __name__ == '__main__':
    verify()
else:
    import pytest
    import uvicorn
    from generic_agents.api import app
    from generic_agents.config import settings
    from tests.test_industry_automation import smoke_app
    from tests.test_industry_observation import _sources
    from tests.test_setup_trial import _ok

    @pytest.mark.skipif(not os.getenv('GA_PLAYWRIGHT_PYTHON'), reason='Needs browser and built workbench')
    @pytest.mark.parametrize('empty',[False,True])
    def test_himawari_grant_from_workbench(client, account, monkeypatch, tmp_path, empty):
        instance = smoke_app(client)
        if empty:
            grants = '/api/industry-apps/'+instance['id']+'/observation-grants'
        else:
            _, grants, binding, _ = _sources(client, instance)
        before = _ok(client.get(grants))
        assert before['supports_himawari'] and not before.get('himawari_pair')
        inspect_workspace(instance, account, monkeypatch, tmp_path, None if empty else binding['entity_id'])
        after = _ok(client.get(grants))
        grant, = after['grants']
        assert not grant['bound'] and grant['version'] == 4 and not grant.get('himawari')
        assert 'himawari_status' not in grant
        if empty:
            assert not before['entities'] and after['entities']==[dict(id=grant['entity_id'],name='北区二号林班')]
        else:
            assert grant['entity_id'] == binding['entity_id']
            assert after['entities'] == before['entities']
        assert all(grant[key] == after['himawari_pair'][key] for key in ('source_id', 'extractor_id'))

    @pytest.mark.skipif(not (os.getenv('GA_PLAYWRIGHT_PYTHON') and os.getenv('GA_FIRE_H09_BUDGET')),
                        reason='Needs private calibrated H09 files, service build and browser')
    def test_sun_interference_recovers_at_next_slot(client,account,monkeypatch,tmp_path):
        from datetime import timedelta,datetime,timezone
        from sqlalchemy import select
        from sqlalchemy.orm import Session
        from generic_agents import industry_himawari
        from generic_agents.db import engine
        from scripts import fire_h09_budget_data as source
        from tests import test_fire_himawari as origin
        root=Path(os.environ['GA_FIRE_H09_BUDGET'])
        manifest=source.verified_json(root/'segments.json',source.SOURCES)
        first,second,third=source.slots('2024-03-10T1540')
        monkeypatch.setattr(origin,'POINT',dict(latitude=-36.,longitude=148.))
        instance,ws,_,url,_=origin.setup_watch(client)
        clock=[first+timedelta(minutes=15)]
        calls=[]
        def capture(slot,segment,band):
            assert segment==9 and slot in (first,second,third)
            name,_=source.segment(slot,band)
            data=(root/'hsd'/name).read_bytes()
            assert source.digest(data)==manifest[name]
            calls.append((slot,band))
            return data
        for module in (origin.worker,industry_himawari):
            monkeypatch.setattr(module,'now',lambda: clock[0])
        monkeypatch.setattr(origin.worker,'fetch',capture)
        origin.due(ws)
        assert origin.worker.watch_once(ws)
        engine().dispose()
        status=origin.status(client,url)
        assert status['state']=='solar' and origin.count(ws)==0
        assert datetime.fromisoformat(status['unavailable_slot'])==first
        next_at=datetime.fromisoformat(status['next_attempt']).astimezone(timezone.utc)
        assert next_at==second+origin.worker._AVAILABILITY
        clock[0]=next_at-timedelta(seconds=1)
        assert not origin.worker.watch_once(ws)
        assert calls==[(first,7),(first,13)]
        inspect_workspace(instance,account,monkeypatch,tmp_path,'solar')
        engine().dispose()
        assert origin.status(client,url)==status
        clock[0]=next_at
        assert origin.worker.watch_once(ws)
        assert origin.count(ws)==1 and calls[-2:]==[(second,7),(second,13)]
        with Session(engine()) as db:
            receipt=db.scalar(select(origin.Receipt).filter_by(workspace_id=ws))
            assert receipt.slot==second
            job=db.scalar(select(origin.Job.id).filter_by(workspace_id=ws,
                         idempotency_key='extract:'+receipt.observation_id))
        assert origin.process_once(job,workspace_id=ws,deliver=False)
        engine().dispose()
        status=origin.status(client,url)
        assert status['state']=='processed' and 'unavailable_slot' not in status
        assert _ok(client.get(url+'/himawari/reviews?include_recent=true'))['pending']==0
        def link(key):
            return url+'/himawari/'+key+'/images'
        older = link(status['infrared'])
        initial = _ok(client.get(older))
        assert initial['previous'] is None
        assert initial['current']['grid'][220] == [285.98, 285.06]
        clock[0] = third + timedelta(minutes=15)
        assert origin.worker.watch_once(ws)
        assert client.get(older).status_code == 404
        with Session(engine()) as db:
            receipt=db.scalar(select(origin.Receipt).filter_by(workspace_id=ws, slot=third))
            job=db.scalar(select(origin.Job.id).filter_by(workspace_id=ws,
                          idempotency_key='extract:'+receipt.observation_id))
        assert origin.process_once(job, workspace_id=ws, deliver=False)
        engine().dispose()
        state = origin.status(client,url)
        assert 'frames' not in state
        current = link(state['infrared'])
        response = client.get(current)
        assert 'no-store' in response.headers['cache-control']
        frames = _ok(response)
        assert frames['previous'] == initial['current']
        assert frames['current']['grid'][220] == [286.81, 286.98]
        assert len(frames['current']['grid']) == 441
        inspect_workspace(instance, account, monkeypatch, tmp_path, 'infrared')
        engine().dispose()
        assert _ok(client.get(current)) == frames
        clock[0] += timedelta(minutes=40)
        assert client.get(current).status_code == 404

    @pytest.mark.skipif(not (os.getenv('GA_PLAYWRIGHT_PYTHON') and os.getenv('GA_FIRE_QPWS')),
                        reason='Requires the opened Queensland development sequence and browser')
    def test_operational_gap_and_missing_slots_recover_in_workbench(client,account,monkeypatch,tmp_path,request):
        from datetime import datetime,timedelta
        from sqlalchemy import event,select
        from sqlalchemy.orm import Session
        from generic_agents import industry_himawari
        from generic_agents.db import engine
        from generic_agents.models import Observation
        from scripts import fire_qld_recovery as original
        from tests import test_fire_himawari as origin
        root=Path(os.environ['GA_FIRE_QPWS'])
        folder=Path(os.getenv('GA_FIRE_QPWS_SCREEN',str(tmp_path)))
        pins=original.verified_json(root/'recovery/sequence.json',
            '7b0e74fc4286046fbef9df42c49400120ffbc7ce9d4c4aba64faaacf466af6af')['files']
        base=original.verified_json(root/'development/scans.json',original.DEV)['files']
        monkeypatch.setattr(origin,'POINT',original.POINT)
        instance,ws,_,url,_=origin.setup_watch(client)
        initial=original.SLOTS[6]
        clock=[initial+timedelta(minutes=15)]
        # Keep the receiving station and the database on the same replay clock.
        def received(mapper,connection,row):
            if row.workspace_id==ws:
                row.created_at=clock[0]
        event.listen(Observation,'before_insert',received)
        request.addfinalizer(lambda:event.remove(Observation,'before_insert',received))
        for module in (origin.worker,industry_himawari):
            monkeypatch.setattr(module,'now',lambda:clock[0])
        def fetch(slot,seg,band):
            assert seg==8 and slot in original.SLOTS
            name=f'HS_H09_{slot:%Y%m%d_%H%M}_B{band:02d}_FLDK_R20_S{seg:02d}10.DAT.bz2'
            if pins[name] is None:
                raise origin.worker.NotAvailable()
            data=(root/('development' if name in base else 'recovery')/name).read_bytes()
            assert original.digest(data)==pins[name]
            return data
        monkeypatch.setattr(origin.worker,'fetch',fetch)
        origin.due(ws)
        previous=None
        for i,slot in enumerate(original.SLOTS[6:14]):
            clock[0]=slot+timedelta(minutes=15)
            assert origin.worker.watch_once(ws)
            engine().dispose()
            status=origin.status(client,url)
            if i in (0,7):
                with Session(engine()) as db:
                    receipt=db.scalar(select(origin.Receipt).filter_by(workspace_id=ws,slot=slot))
                    job=db.scalar(select(origin.Job.id).filter_by(workspace_id=ws,
                                  idempotency_key='extract:'+receipt.observation_id))
                assert origin.process_once(job,workspace_id=ws,deliver=False)
                engine().dispose()
                status=origin.status(client,url)
                assert status['state']=='processed' and 'unavailable_slot' not in status
                assert datetime.fromisoformat(status['received_at'])==clock[0]
                assert status['observed_at']!=previous
                previous=status['observed_at']
                assert origin.count(ws)==(2 if i else 1)
                if i:
                    inspect_workspace(instance,account,monkeypatch,folder,'resumed')
            else:
                missing=i==4
                assert status['state']==('waiting' if missing else 'interrupted')
                assert status['observed_at']==previous and datetime.fromisoformat(status['unavailable_slot'])==slot
                assert origin.count(ws)==1 and not any(k in status for k in ('summary','infrared'))
                next_at=datetime.fromisoformat(status['next_attempt'])
                assert next_at==(clock[0]+timedelta(seconds=15) if missing else
                                slot+timedelta(minutes=10)+origin.worker._AVAILABILITY)
                assert not origin.worker.watch_once(ws)
                if i in (1,4):
                    inspect_workspace(instance,account,monkeypatch,folder,
                                      'waiting-image' if missing else 'interrupted')
                    engine().dispose()
                    assert origin.status(client,url)==status
                if missing:
                    clock[0]=next_at
                    assert origin.worker.watch_once(ws) and origin.count(ws)==1
        with Session(engine()) as db:
            receipts=db.scalars(select(origin.Receipt).filter_by(workspace_id=ws)).all()
            assert {v.slot for v in receipts}=={initial,original.SLOTS[13]}
            assert all(not v.data.get('episode') for v in receipts)


    def inspect_workspace(instance, account, monkeypatch, tmp_path, entity):
        server = uvicorn.Server(uvicorn.Config(app, host='127.0.0.1', port=0,
                                               log_level='warning', lifespan='off', access_log=False))
        thread = threading.Thread(target=server.run, daemon=True)
        thread.start()
        try:
            for _ in range(120):
                if server.started:
                    break
                time.sleep(.05)
            assert server.started
            host = 'http://127.0.0.1:'+str(server.servers[0].sockets[0].getsockname()[1])
            monkeypatch.setattr(settings(), 'allowed_origins', host)
            url = f"{host}/setup/?view=industry&instance={instance['id']}&workspace={account[2]}"
            payload = [url, account[0], account[1], entity, str(tmp_path)]
            subprocess.run([os.environ['GA_PLAYWRIGHT_PYTHON'], __file__],
                           text=True, input=json.dumps(payload), check=True, timeout=60)
        finally:
            server.should_exit = True
            thread.join(5)
