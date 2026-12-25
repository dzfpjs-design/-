"""Desk-level review through the regular login, a live service and durable incident storage."""
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import subprocess
import sys


def browser():
    from playwright.sync_api import sync_playwright, expect
    url, username, password, folder, digest, width, following = json.load(sys.stdin)
    with sync_playwright() as pw:
        chrome = pw.chromium.launch()
        page = chrome.new_page(viewport={'width': width, 'height': 636 if width>400 else 844},
                               locale='zh-CN', timezone_id='Asia/Shanghai')
        errors, dropped = [], []
        page.on('pageerror', lambda error: errors.append(type(error).__name__))
        page.set_default_timeout(10000)
        panel = page.get_by_role('region', name='烟雾疑点', exact=True)
        frame = panel.locator('.ivr-frame')
        def click(name, root=panel):
            root.get_by_role('button', name=name, exact=True).click()

        def snapshot(name, root=panel):
            assert root.evaluate("e=>e.scrollWidth<=e.clientWidth+2")
            root.screenshot(path=str(Path(folder)/(name+'.png')))

        def verify(root, expected=digest):
            photo = root.locator('.ia-thumb img').first
            expect(photo).to_be_visible()
            assert photo.evaluate("""async img=>{
                await img.decode();
                const hash=await crypto.subtle.digest('SHA-256',await (await fetch(img.src)).arrayBuffer());
                return Array.from(new Uint8Array(hash),x=>x.toString(16).padStart(2,'0')).join('');
            }""")==expected

        def open_photo():
            panel.get_by_role('button', name=re.compile('^查看画面')).first.click()
            verify(frame)

        def lose_result(route):
            if route.request.method=='POST' and not dropped:
                response = route.fetch()
                assert response.ok
                dropped.append(True)
                route.abort()
            else:
                route.continue_()

        page.goto(url)
        page.locator('input[autocomplete=username]').fill(username)
        page.locator('input[type=password]').fill(password)
        page.locator('form button').first.click()
        expect(panel).to_contain_text('张待核' if following else '同一位置多次出现', timeout=12000)
        snapshot('queue')
        open_photo()
        snapshot('review')
        if following:
            click('下一张')
            verify(frame,following)
            click('上一张')
            verify(frame)
        page.route('**/review', lose_result)
        click('有烟', frame)
        expect(panel).to_contain_text('已保存 · 有烟', timeout=9000)
        assert dropped==[True]
        page.reload()
        expect(panel).to_contain_text('有烟 · 待上报', timeout=10000)
        open_photo()
        click('上报烟情', frame)
        snapshot('confirm')
        click('取消', frame)
        click('上报烟情', frame)
        click('确认上报', frame)
        click('查看警情', frame)
        report = page.locator('.ia-incident-evidence details').filter(
            has=page.locator('summary',has_text='人工上报')).locator('.ia-report')
        expect(report).to_have_count(1)
        verify(report)
        snapshot('incident',report)
        page.reload()
        verify(report)
        assert not errors, errors
        chrome.close()


if __name__=='__main__':
    browser()
else:
    import pytest
    from sqlalchemy import select
    from sqlalchemy.orm import Session
    from generic_agents.db import engine
    from generic_agents.industry_task_models import IndustryIncident
    from tests.test_fire_hint_browser import _workbench
    from tests.test_fire_hint_pair import _capture
    from tests.test_industry_video import station
    from tests.test_setup_trial import _ok

    def exercise(client, station, monkeypatch, account, directory, frame, sha, width=807, following=None):
        wid, url = station[:2]
        endpoint = url+'/video-watch/smoke-review'
        assert not _ok(client.get(url+'/alerts'))['total']
        engine().dispose()
        with _workbench(station,monkeypatch) as desk:
            data = [desk, *account[:2], str(directory), sha, width, following]
            subprocess.run([os.environ['GA_PLAYWRIGHT_PYTHON'],__file__],input=json.dumps(data),
                           text=True,check=True,timeout=85)
        engine().dispose()
        with Session(engine()) as db:
            event, = db.scalars(select(IndustryIncident).filter_by(workspace_id=wid))
            report, = event.reports
            assert report['hint']['sha']==sha and report['hint']['frame_id']==frame['id']
            assert report['linked'] is False
        assert frame['id'] not in {v['id'] for v in _ok(client.get(endpoint))['items']}
        if following:
            other = _ok(client.get(endpoint))['items'][0]
            assert not other['label']
            path = url+'/video-watch/'+other['grant_id']+'/review/hint/'+other['id']
            assert sha256(client.get(path).content).hexdigest()==following
        saved, = _ok(client.get(endpoint+'?frame_id='+frame['id']))['items']
        assert saved['label']=='smoke' and saved['version']>frame['version']

    @pytest.mark.skipif(not os.getenv('GA_PLAYWRIGHT_PYTHON'),reason='Requires built desk and Chromium')
    @pytest.mark.parametrize('width',[807,390])
    def test_save_and_reopen_repeated_smoke(client,station,account,monkeypatch,tmp_path,width):
        _, _, image, *_ = _capture(client,station,monkeypatch,'secondary')
        item, = _ok(client.get(station[1]+'/video-watch/smoke-review'))['items']
        directory = Path(os.environ.get('GA_DUTY_BROWSER',tmp_path))/str(width)
        directory.mkdir(parents=True,exist_ok=True)
        exercise(client,station,monkeypatch,account,directory,item,sha256(image).hexdigest(),width)
