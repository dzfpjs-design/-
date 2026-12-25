"""Real account, API and worker in the isolated test database. No remote satellite traffic."""
import json
import os
from pathlib import Path
import subprocess
import sys
import threading
import time
from urllib.parse import urlsplit


def exercise():
    from playwright.sync_api import sync_playwright, expect
    url, user, password, phase, directory, archive = json.load(sys.stdin)
    errors = []
    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True)
        context = browser.new_context(viewport=dict(width=390 if phase in (-2,1) else 1240, height=840),
                                      locale='zh-CN', service_workers='block')
        def local(route):
            addr = urlsplit(route.request.url)
            if addr.scheme == 'http' and addr.netloc == urlsplit(url).netloc:
                route.continue_()
            else:
                route.abort()
        context.route('**/*',local)
        def enter():
            page = context.new_page()
            page.set_default_timeout(8000)
            page.on('pageerror',lambda e: errors.append(type(e).__name__))
            page.goto(url)
            page.locator('input[autocomplete=username]').fill(user)
            page.locator('input[type=password]').fill(password)
            page.locator('form button').first.click()
            return page
        page = enter()
        def box(target):
            return target.get_by_role('region',name='卫星热异常')
        def button(target,label):
            return box(target).get_by_role('button',name=label,exact=True)
        def expand(target):
            box(target).locator('.ih-summary').click()
            lines=box(target).get_by_role('table',name='最近三次卫星观测').locator('tbody tr')
            expect(lines).to_have_count(3)
            expect(box(target).locator('.ih-summary')).to_contain_text(lines.last.locator('td').first.text_content())
            expect(box(target)).to_contain_text('北京时间')
            if '格兰屏' in box(target).inner_text():
                expect(lines.last).to_contain_text('2024/12/26')
            assert target.evaluate('document.documentElement.scrollWidth <= innerWidth')
        dest = Path(directory)
        def check_images(rows):
            from decimal import Decimal
            preview=button(page,'查看红外影像')
            count=1 if phase==-1 else 2
            expect(preview.locator('canvas')).to_have_count(count)
            times=preview.locator('time').all_text_contents()
            assert len(times)==count
            for i,t in enumerate(times):
                expect(rows.nth(rows.count()-count+i)).to_contain_text(t.split()[-1])
            if count==2:
                def delta(index):
                    cell=rows.nth(index).locator('td').last.inner_text()
                    return Decimal(cell.removesuffix(' K'))
                change=delta(rows.count()-1)-delta(rows.count()-2)
                trend=('增大' if change>0 else '减小')+f' {abs(change):.1f} K' if change else '与上次持平'
                expect(preview).to_contain_text(trend)
            else:
                expect(preview).to_contain_text('仅本次影像')
            assert preview.evaluate('e=>e.scrollWidth<=e.clientWidth')
            box(page).screenshot(path=dest/f'paired-{phase}.png')
            preview.click()
            dialog=page.get_by_role('dialog',name='葵花九号红外影像')
            expect(dialog.locator('canvas')).to_have_count(count)
            expect(dialog.locator('.ihi-verdict').last).to_have_text('检出热异常')
            for label in ('中红外 B07','热红外 B13','双波段温差'):
                band=dialog.get_by_role('button',name=label,exact=True)
                band.click()
                expect(band).to_have_attribute('aria-pressed','true')
            assert dialog.evaluate('e=>e.scrollWidth<=e.clientWidth')
            dialog.screenshot(path=dest/f'infrared-{phase}.png')
            dialog.get_by_role('button',name='关闭',exact=True).click()
            expect(dialog).to_have_count(0)
        if phase in (-3, -4):
            for size in (1240, 390):
                page.set_viewport_size(dict(width=size, height=840))
                if size == 390:
                    page.reload()
                box(page).locator('.ih-summary').click()
                reason = '卫星观测中断' if phase == -4 else '温度与周边对比结果不一致'
                for text in ('1 处复测受限','上次热异常','本次复测受限',reason):
                    expect(box(page)).to_contain_text(text)
                expect(box(page)).not_to_contain_text('待复核')
                expect(box(page)).not_to_contain_text('待复测')
                rows = box(page).get_by_role('table',name='上次热异常观测').locator('tbody tr')
                expect(rows).to_have_count(3 if phase == -4 else 1)
                if phase == -4:
                    expect(box(page)).to_contain_text('需现场核查')
                    expect(box(page)).not_to_contain_text('连续 3 次热异常')
                    box(page).get_by_text('查看上次复核依据', exact=True).click()
                    expect(box(page).get_by_role('table',name='上次复核依据')).to_be_visible()
                expect(box(page).locator('fieldset')).to_have_count(0)
                expect(button(page,'保存意见')).to_have_count(0)
                expect(button(page,'查看红外影像')).to_have_count(0)
                assert page.evaluate('document.documentElement.scrollWidth <= innerWidth')
                box(page).screenshot(path=dest/f'interrupted-{phase}-{size}.png')
            assert not errors
            browser.close()
            return
        if phase<0:
            for attempt in range(2):
                if attempt:
                    page.reload()
                expect(box(page)).to_contain_text('1 处待复测')
                box(page).locator('.ih-summary').click()
                rows=box(page).get_by_role('table',name='待复测观测').locator('tbody tr')
                expect(rows).to_have_count(-phase)
                expect(box(page)).to_contain_text('单次热异常' if phase==-1 else '连续 2 次热异常')
                expect(box(page)).to_contain_text('像元半径')
                expect(box(page).locator('fieldset')).to_have_count(0)
                expect(button(page,'保存意见')).to_have_count(0)
                assert page.evaluate('document.documentElement.scrollWidth <= innerWidth')
            if archive:
                check_images(rows)
            box(page).screenshot(path=dest/f'recent{-phase}.png')
            assert not errors
            browser.close()
            return
        if archive and phase==0:
            page.route('**/himawari/*/images',lambda route:route.abort(),times=1)
        expand(page)
        latest=box(page).get_by_role('table',name='最近三次卫星观测').locator('tbody tr')
        if phase == 0:
            expect(box(page)).to_contain_text('1 处待复核')
            expect(button(page,'保存意见')).to_be_disabled()
            button(page,'需现场核查').click()
            if archive:
                button(page,'重新加载影像').click()
                check_images(latest)
                expect(button(page,'需现场核查')).to_have_attribute('aria-pressed','true')
                expect(button(page,'保存意见')).to_be_enabled()
            page.screenshot(path=dest/'review-wide.png')
            # A parallel operator must not overwrite a more recent judgement.
            other=context.new_page()
            other.goto(url)
            if not box(other).is_visible() and other.locator('input[autocomplete=username]').count():
                other.close()
                other=enter()
            expand(other)
            button(other,'已知热源').click()
            button(page,'保存意见').click()
            expect(box(page)).to_contain_text('复核意见已保存')
            button(other,'保存意见').click()
            expect(box(other)).to_contain_text('观测或复核意见已变化')
            button(other,'查看最新记录').click()
            expect(box(other)).to_contain_text('上次意见　需现场核查')
            page.reload()
            expand(page)
            expect(box(page)).to_contain_text('上次意见　需现场核查')
        else:
            expect(box(page)).to_contain_text('上次意见　需现场核查')
            box(page).locator('summary').click()
            expect(box(page).get_by_role('table',name='上次复核依据').locator('tbody tr')).to_have_count(3)
            if archive:
                expect(box(page).locator('details canvas')).to_have_count(0)
                check_images(latest)
            assert page.evaluate('document.documentElement.scrollWidth <= innerWidth')
            page.screenshot(path=dest/'review-mobile.png')
            button(page,'暂无法判断').click()
            button(page,'保存意见').click()
            expect(box(page)).to_contain_text('复核意见已保存')
            expect(box(page).locator('summary')).to_have_count(0)
            page.route('**/himawari/reviews?include_recent=true&include_interrupted=true', lambda route: route.abort(), times=1)
            page.evaluate("window.dispatchEvent(new Event('focus'))")
            page.get_by_text('卫星观测暂未更新',exact=False).first.wait_for()
            page.locator('.ih-error button').click()
            expand(page)
            expect(box(page)).to_contain_text('上次意见　暂无法判断')
        assert not errors
        browser.close()


if __name__ == '__main__':
    exercise()
else:
    import pytest
    import uvicorn
    from generic_agents.api import app as service
    from generic_agents.config import settings
    from tests.test_fire_himawari_reviews import inbox, engine  # noqa: F401

    @pytest.mark.skipif(not os.getenv('GA_PLAYWRIGHT_PYTHON'),reason='Needs the real browser and built workbench')
    def test_satellite_review_after_relogin_and_fresh_scan(inbox, account, monkeypatch, tmp_path):  # noqa: F811
        app, _, _, _, _, _, scan, read, _ = inbox
        for i in range(3):
            scan(i)
        assert read()['pending']==1
        browser_rounds(app,account,monkeypatch,tmp_path,read,lambda:scan(3))

    @pytest.mark.skipif(not os.getenv('GA_PLAYWRIGHT_PYTHON'),reason='Needs the real browser and built workbench')
    def test_satellite_outage_keeps_previous_decision(client, inbox, account, monkeypatch, tmp_path):  # noqa: F811
        from tests.test_fire_review_outage import reviewed_outage
        app, _, _, _, _, _, _, read, _ = inbox
        reviewed_outage(client, inbox, monkeypatch)
        browser_rounds(app,account,monkeypatch,tmp_path,read,None,early=4)

    @pytest.mark.skipif(not (os.getenv('GA_PLAYWRIGHT_PYTHON') and os.getenv('GA_H09_ARCHIVE')),
                        reason='Needs archived H09 Grampians infrared bands and the browser')
    @pytest.mark.parametrize('case,pin',[
        ('grampians','448042649e5f74347fc65b87feb82e3c0f1f87841f6dd2c9ddad5bde1afc881c'),
        ('nannup','b8c7875ec6a1a1a46b3a5b9861835193f8559906ea0d61b7b2e68c9e6ddd4ecb'),
        ('nannup-nearby','80794fc491d27e3ad1503b2f3f6226307bd3fe202366224ad8210c7a43a5762e')],ids=['east','west','nearby'])
    def test_himawari_original_pairs(client,account,monkeypatch,tmp_path,case,pin):
        from base64 import b64encode
        from email.utils import parsedate_to_datetime
        from zlib import crc32
        from datetime import datetime, timedelta
        from hashlib import sha256
        from sqlalchemy import select
        from sqlalchemy.orm import Session
        from generic_agents import industry_himawari_reviews as reviews
        from generic_agents import industry_himawari as ahi
        from tests import test_fire_himawari as origin
        from tests.test_setup_trial import _ok

        # Only the isolated database fixture may replay these captures. The deployed
        # transport and its checksum policy are unchanged. All pixel processing,
        # receipt verification, decisions and the two browser sessions run normally.
        folder=Path(os.environ['GA_H09_ARCHIVE'])
        content=(folder/(case+'.json')).read_bytes()
        assert sha256(content).hexdigest()==pin
        manifest=json.loads(content)
        point={k:manifest[k] for k in ('latitude','longitude')}
        app=origin.smoke_app(client)
        ws=account[2]
        url=origin.URL+'/'+app['id']+'/observation-grants'
        subject='澳大利亚 · 格兰屏国家公园' if case=='grampians' else '西澳大利亚监测点'
        site=_ok(client.post(url+'/monitoring-objects',json={'name':subject}))
        pair=_ok(client.post(url+'/himawari'))
        _ok(client.put(url,json=dict(pair,entity_id=site['id'],source='satellite',metric='thermal_anomaly',
                                    max_age_seconds=1800,bound=True,version=0,himawari=point)))
        clock=[None]
        for module in (origin.worker,reviews,ahi):
            monkeypatch.setattr(module,'now',lambda:clock[0])
        def read():
            return _ok(client.get(url+'/himawari/reviews'))
        def scan(i):
            card_url=url+'/himawari/reviews?include_recent=true&include_interrupted=true'
            old=_ok(client.get(card_url))['items'] if i>=3 and case!='nannup-nearby' else []
            pair=manifest['scans'][i]
            slot=datetime.fromisoformat(pair['slot'])
            clock[0]=slot+timedelta(minutes=20 if case=='grampians' else 15)
            def archive(at,segment,band):
                assert (at,segment)==(slot,9)
                ref=pair[f'b{band:02d}']
                data=(folder/ref['file']).read_bytes()
                assert sha256(data).hexdigest()==ref['sha256']
                assert parsedate_to_datetime(ref['modified'])<=clock[0]
                if case!='grampians':
                    assert b64encode(crc32(data).to_bytes(4,'big')).decode('ascii')==ref['crc32']
                return data
            monkeypatch.setattr(origin.worker,'fetch',archive)
            origin.due(ws)
            assert origin.worker.watch_once(ws)
            if old:
                # The old decision stays visible while the new scan processes.
                # Neither its old image nor the unprocessed image is offered.
                while_pending,=_ok(client.get(card_url))['items']
                assert 'infrared' not in while_pending
                assert client.get(url+'/himawari/'+old[0]['infrared']+'/images').status_code==404
            with Session(engine()) as db:
                receipt=db.scalar(select(origin.Receipt).filter_by(workspace_id=ws,slot=slot))
                assert receipt and receipt.data['segment']==9 and receipt.data['pixel']==manifest['pixel']
                obs=db.get(origin.Observation,receipt.observation_id)
                observed_id=obs.id
                fields=obs.data['attributes']
                for key in ('observed_at','bt07_k','bt13_k','delta_k','quality','persistent','anomaly'):
                    assert fields[key]==pair[key]
                job=db.scalar(select(origin.Job.id).filter_by(workspace_id=ws,idempotency_key='extract:'+obs.id))
            assert origin.process_once(job,workspace_id=ws,deliver=False)
            engine().dispose()
            data=read()
            if case!='nannup-nearby':
                card,=_ok(client.get(card_url))['recent' if i<2 else 'items']
                assert card['infrared']==observed_id
                image=_ok(client.get(url+'/himawari/'+observed_id+'/images'))
                for key,idx in [('current',i),('previous',i-1)]:
                    if idx<0:
                        assert image[key] is None
                    else:
                        assert image[key]['observed_at']==manifest['scans'][idx]['observed_at']
                        scan_values=card['scans'][idx-i-1]
                        values=[scan_values[k] for k in ('bt07_k','bt13_k')]
                        assert image[key]['grid'][220]==pytest.approx(values,abs=.006)
            if case=='nannup-nearby':
                assert fields['quality']=='usable' and fields['anomaly'] is False
                assert data==dict(pending=0,items=[])
                assert _ok(client.get(url+'/himawari/reviews?include_recent=true'))['recent']==[]
            elif i<2:
                assert data==dict(pending=0,items=[])
                recent,=_ok(client.get(url+'/himawari/reviews?include_recent=true'))['recent']
                assert [s['observed_at'] for s in recent['scans']]==[
                    s['observed_at'] for s in manifest['scans'][:i+1]]
                if case=='grampians':
                    browser_rounds(app,account,monkeypatch,tmp_path,read,None,early=i+1,archive=True)
            else:
                item,=data['items']
                assert _ok(client.get(url+'/himawari/reviews?include_recent=true'))['recent']==[]
                assert [s['observed_at'] for s in item['scans']]==[
                    s['observed_at'] for s in manifest['scans'][i-2:i+1]]
                assert data['pending']==int(i==2)
        for i in range(3):
            scan(i)
        def more():
            for i in range(3,len(manifest['scans'])):
                scan(i)
        if case=='nannup-nearby':
            more()
        else:
            browser_rounds(app,account,monkeypatch,tmp_path,read,more,archive=True)
        assert not origin.process_app(ws,app['id'])
        assert _ok(client.get(origin.URL+'/'+app['id']+'/tasks'))['items']==[]

    def browser_rounds(app,account,monkeypatch,tmp_path,read,more,early=None,archive=False):
        for phase,decision in ([(-early,None)] if early else enumerate(('verify','uncertain'))):
            if phase>0:
                more()
            server=uvicorn.Server(uvicorn.Config(service,host='127.0.0.1',port=0,log_level='warning',
                                                  lifespan='off',access_log=False))
            thread=threading.Thread(target=server.run,daemon=True)
            thread.start()
            try:
                for _ in range(120):
                    if server.started:
                        break
                    time.sleep(.05)
                assert server.started
                host='http://127.0.0.1:'+str(server.servers[0].sockets[0].getsockname()[1])
                monkeypatch.setattr(settings(),'allowed_origins',host)
                url=f"{host}/setup/?view=industry&instance={app['id']}&workspace={account[2]}"
                payload=[url,account[0],account[1],phase,str(tmp_path),archive]
                subprocess.run([os.environ['GA_PLAYWRIGHT_PYTHON'],__file__],input=json.dumps(payload),
                               text=True,check=True,timeout=70)
            finally:
                server.should_exit=True
                thread.join(5)
            engine().dispose()
            assert read()['pending']==0
            if early:
                assert read()['items']==[]
                continue
            record,=read()['items']
            assert record['decision']==decision and record['reviewed_scans']==record['scans']
