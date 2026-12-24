"""A controlled burst assembled from verified HPWREN development pictures."""
from hashlib import sha256
import json
import os
from pathlib import Path
import subprocess
import sys


def browser_check():
    from playwright.sync_api import expect, sync_playwright

    link, user, password, folder, phase = json.load(sys.stdin)
    with sync_playwright() as driver:
        browser = driver.chromium.launch(headless=True)
        for width in (807,390):
            page = browser.new_page(viewport=dict(width=width,height=800),locale='zh-CN',
                                    timezone_id='Asia/Shanghai')
            errors = []
            page.on('pageerror',lambda exc: errors.append(type(exc).__name__))
            page.set_default_timeout(10000)
            page.goto(link)
            page.locator('input[autocomplete=username]').fill(user)
            page.locator('input[type=password]').fill(password)
            page.locator('form button').first.click()
            bell = page.locator('.ia-alert-toggle')
            bell.wait_for()
            page.reload()
            bell.wait_for()
            if bell.get_attribute('aria-expanded')=='true':
                bell.click()
            expect(page.locator('.ia-inbox')).not_to_be_visible()
            page.get_by_role('button',name='智能体管理',exact=True).click()
            page.get_by_role('button',name='视频值守',exact=True).click()
            card = page.locator('.iv-camera').first
            expect(card).to_be_visible()
            if phase=='night':
                expect(card.get_by_text('视野受限',exact=True)).to_be_visible()
                expect(card.locator('.iv-alarm')).to_contain_text('疑似烟雾')
                expect(card).to_contain_text('最新画面过暗')
                photo = card.get_by_role('button',name='放大查看报警画面')
                expect(photo).to_be_visible()
                photo.click()
                dialog = card.locator('dialog[open]')
                expect(dialog.locator('img')).to_be_visible()
                assert dialog.locator('img').evaluate('el=>el.complete && el.naturalWidth>0')
                dialog.get_by_role('button',name='关闭大图').click()
                expect(dialog).not_to_be_visible()
                expect(card).not_to_contain_text('信号中断')
            else:
                expect(card).to_contain_text('未达告警线')
                expect(card).not_to_contain_text('画面过暗')
                expect(card.get_by_text('视野受限',exact=True)).to_have_count(0)
            assert card.evaluate('(n)=>n.scrollWidth<=n.clientWidth+1')
            assert not errors
            card.screenshot(path=str(Path(folder)/f'{phase}-{width}.png'))
            page.close()
        browser.close()


if __name__=='__main__':
    browser_check()
else:
    import pytest
    from sqlalchemy import select
    from sqlalchemy.orm import Session
    from generic_agents.fire_inference_worker import close_workers
    from generic_agents.models import now, Audit
    from scripts.fire_watchday import INPUTS
    from tests.test_fire_hint_browser import _workbench
    from tests.test_industry_video import _station, engine, process, worker
    from tests.test_setup_trial import _ok

    @pytest.mark.skipif(not all(os.getenv(k) for k in ('GA_FIRE_TWO_DAYS','GA_PLAYWRIGHT_PYTHON')),
                        reason='Needs public camera archive, local smoke models and Chromium')
    def test_alarm_before_darkness(client, account, monkeypatch, tmp_path):
        folder = Path(os.environ['GA_FIRE_TWO_DAYS'])/'20261204'
        index = (folder/'inputs.json').read_bytes()
        assert sha256(index).hexdigest()==INPUTS[folder.name]
        records = json.loads(index)

        def photo(i):
            raw = (folder/records[i]['file']).read_bytes()
            assert sha256(raw).hexdigest()==records[i]['digest']
            return raw

        for active in _station(client, account):
            wid, url, current, _, _ = active
            def read(*indices):
                # This checks ordering and actual inference, never elapsed coverage.
                def capture(*args):
                    args[2]()
                    return [(now(),photo(i)) for i in indices]
                monkeypatch.setattr(worker,'capture',capture)
                assert worker.watch_once(wid)
                row = current()
                assert not row['issue'],row['issue']
                if row['latest'].get('signal'):
                    process(wid)
                engine().dispose()
                return current()

            def inspect(link,phase):
                args = [link,*account[:2],str(tmp_path),phase]
                subprocess.run([os.environ['GA_PLAYWRIGHT_PYTHON'],__file__],input=json.dumps(args),
                               text=True,check=True,timeout=42)

            def feed():
                return next(v for v in _ok(client.get(url+'/operations'))['feeds'] if v['source']=='camera')

            with _workbench(active,monkeypatch) as link:
                row = read(580,1110)
                latest = row['latest']
                assert latest['alarm'] and latest['last_picture_issue']=='dark'
                assert not latest.get('selected_picture_issue') and latest['visibility']=='partial'
                signal = latest['signal']
                assert client.get(url+'/video-watch/'+row['grant_id']+'/frame/'+signal).content==photo(580)
                with Session(engine()) as db:
                    log = db.scalar(select(Audit).filter_by(workspace_id=wid,object_id=signal,
                                                           action='industry.video.frame'))
                    assert log and not log.data.get('picture_issue')
                assert feed()['state']=='picture_limited'
                assert feed()['observed_at']==row['last_received']
                inspect(link,'night')
                close_workers()
                with Session(engine()) as db, db.begin():
                    db.scalar(select(worker.Watch).filter_by(workspace_id=wid)).due = now()
                restored = read(710)
                assert not restored['latest'].get('last_picture_issue')
                assert feed()['state']=='current'
                inspect(link,'restored')
                assert client.get(url+'/video-watch/'+row['grant_id']+'/frame/'+signal).content==photo(580)
