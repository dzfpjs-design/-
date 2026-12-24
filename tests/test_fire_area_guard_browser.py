"""Reopen a displaced FIRESENSE camera, then show the original area again."""
from datetime import timedelta
from hashlib import sha256
import json
import os
from pathlib import Path
import subprocess
import sys
from time import sleep


def browser_check():
    from playwright.sync_api import expect, sync_playwright

    link, user, password, folder, phase = json.load(sys.stdin)
    with sync_playwright() as driver:
        browser = driver.chromium.launch(headless=True)
        for width in (807,390):
            page = browser.new_page(viewport=dict(width=width,height=800),locale='zh-CN',
                                    timezone_id='Asia/Shanghai')
            errors = []
            page.on('pageerror', lambda exc: errors.append(type(exc).__name__))
            page.set_default_timeout(10000)
            page.goto(link)
            page.locator('input[autocomplete=username]').fill(user)
            page.locator('input[type=password]').fill(password)
            page.locator('form button').first.click()
            bell = page.locator('.ia-alert-toggle')
            bell.wait_for()
            page.reload()
            bell.wait_for()
            expect(bell).to_have_attribute('aria-expanded','true')
            bell.click()
            expect(page.locator('.ia-inbox')).not_to_be_visible()
            page.get_by_role('button',name='智能体管理',exact=True).click()
            page.get_by_role('button',name='视频值守',exact=True).click()
            card = page.locator('.iv-camera').first
            expect(card.locator('.iv-alarm')).to_contain_text('疑似烟雾')
            if phase=='blocked':
                expect(card.get_by_text('视野待核',exact=True)).to_be_visible()
                expect(card).to_contain_text('请将镜头转回原监测区域')
                expect(card.get_by_role('button',name='放大查看上次留图')).to_be_visible()
                expect(card).to_contain_text('上次报警画面')
            else:
                expect(card).not_to_contain_text('请将镜头转回原监测区域')
                expect(card.get_by_text('视野待核',exact=True)).to_have_count(0)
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
    from generic_agents.fire_media_clock import Capture
    from generic_agents.industry_video import IndustryVideoWatch, IndustryVideoOrigin
    from generic_agents.models import now
    from tests.test_fire_continuous_watch import start
    from tests.test_fire_hint_browser import _workbench
    from tests.test_industry_video import _station, engine, process, worker
    from tests.test_setup_trial import _ok

    @pytest.mark.skipif(not all(os.getenv(k) for k in ('GA_FIRE_WIRE_ARCHIVE','GA_PLAYWRIGHT_PYTHON')),
                        reason='Needs FIRESENSE, local camera models and Chromium')
    def test_same_camera_new_reader_after_pan(client, account, monkeypatch, tmp_path):
        base = Path(os.environ['GA_FIRE_WIRE_ARCHIVE'])/'pos02/relay'
        index = (base/'result.json').read_bytes()
        assert sha256(index).hexdigest()=='3bd8623c65a7853ab09808d5470b0130b1278bee8d9eeac7cd0a1f8428f2f71d'
        rows = json.loads(index)['rows']

        for active in _station(client, account):
            wid, current, change = start(client,active)
            attempts = []
            def replay(gateway, channel, deadline, validate, submit):
                # Two reads at the original relative PTS. A separate final
                # input presents the old view again under a controlled clock.
                starts = attempts[-1]
                began = now()
                for step, first in enumerate(starts):
                    batch = Capture()
                    for i in range(5):
                        frame = first+8*i
                        image = (base/f'{frame:06d}.jpg').read_bytes()
                        assert sha256(image).hexdigest()==rows[frame]['jpeg']
                        dt = round((step*5+i)*8*100100/3)
                        batch.append((began+timedelta(microseconds=dt),image))
                        batch.media.append((dt,(step*5+i)*8+1))
                    sleep(max(0,(batch[-1][0]-now()).total_seconds()))
                    validate()
                    submit(batch)
                    if current()['latest'].get('signal'):
                        process(wid)

            def read(starts):
                attempts.append(starts)
                assert worker.watch_once(wid)
                engine().dispose()
                record = current()
                assert not record['issue'], record['issue']
                assert 'return_origin' not in json.dumps(record)
                return record

            def snapshot():
                with Session(engine()) as db:
                    return db.scalar(select(IndustryVideoWatch).filter_by(workspace_id=wid)).data

            def origin():
                with Session(engine()) as db:
                    return db.scalar(select(IndustryVideoOrigin.data).filter_by(workspace_id=wid))

            def inspect(link,phase):
                args = [link,*account[:2],str(tmp_path),phase]
                subprocess.run([os.environ['GA_PLAYWRIGHT_PYTHON'],__file__],input=json.dumps(args),
                               text=True,check=True,timeout=40)

            monkeypatch.setattr(worker,'read_segment',replay)
            with _workbench(active,monkeypatch) as link:
                first = read(range(483,803,40))
                assert first['latest']['last_view_changed']
                reference = origin()
                assert reference and reference.get('features')
                baseline = first['coverage']['today']['clear_ms']
                assert baseline > 0
                close_workers()
                engine().dispose()
                second = read([803])
                assert second['area_check']=='reconnecting'
                assert second['latest']['alarm'] and second['latest']['last_view_changed']
                assert second['coverage']['today']['clear_ms']==baseline
                assert origin()==reference
                feed, = [v for v in _ok(client.get(active[1]+'/operations'))['feeds'] if v['source']=='camera']
                assert feed['state']=='view_changed'
                inspect(link,'blocked')

                close_workers()
                recovered = read([523,563])
                assert not recovered['latest'].get('last_view_changed')
                assert recovered['area_check'] is None and 'area_hold' not in snapshot()
                assert recovered['coverage']['today']['clear_ms'] > baseline
                inspect(link,'back')

                # A second displacement followed by explicit stop must also
                # remove the temporary reference including its binding.
                moved = read([763,803])
                assert moved['latest']['last_view_changed'] and snapshot()['area_hold']
                _ok(change('stop'))
                assert 'area_hold' not in snapshot() and origin() is None
                assert not current()['active']
