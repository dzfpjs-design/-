"""Exercise real consent changes in the duty desk without opening any video source."""
import json
import os
from pathlib import Path
import subprocess
import sys
from time import monotonic, sleep


def browser():
    from playwright.sync_api import expect, sync_playwright

    url, user, password, directory, primary, other = json.load(sys.stdin)
    folder = Path(directory)

    def checkpoint(name):
        (folder/name).touch()
        deadline = monotonic() + 20
        while not (folder/(name+'.done')).exists():
            assert monotonic() < deadline, name
            sleep(.05)

    with sync_playwright() as pw:
        chrome = pw.chromium.launch()
        page = chrome.new_page(viewport={'width': 807, 'height': 636}, locale='zh-CN')
        errors = []
        page.on('pageerror', lambda exc: errors.append(type(exc).__name__))
        page.set_default_timeout(12000)
        page.goto(url)
        page.locator('input[autocomplete=username]').fill(user)
        page.locator('input[type=password]').fill(password)
        page.locator('form button').first.click()

        watch = page.locator('.iv-watch')
        card = watch.locator('.iv-camera')

        def button(title):
            return watch.get_by_role('button', name=title, exact=True)

        camera = card.locator('.iv-setup select')
        continuous = card.get_by_role('radio', name='连续值守')
        hold = card.get_by_role('checkbox', name='保持连接', exact=True)
        history = card.get_by_role('checkbox', name='保留报警前画面')
        duty = card.get_by_role('checkbox', name='允许当前负责人和管理员')
        meta = card.locator('.iv-meta').first

        def open_watch():
            page.get_by_role('button', name='智能体管理', exact=True).click()
            page.get_by_role('button', name='视频值守', exact=True).click()
            expect(card).to_have_count(1)

        def stop():
            card.get_by_role('button', name='停止值守', exact=True).click()
            button('确认停止').click()
            expect(camera).to_be_visible()

        def verify_reset():
            expect(history).not_to_be_checked()
            expect(duty).to_have_count(0)

        def authorize():
            hold.check()
            history.check()
            duty.check()
            button('开启值守').click()
            expect(card.locator('.iv-limit')).to_contain_text('保持连接')
            expect(card.locator('.iv-limit')).to_contain_text('每次最长 15 分钟')
            expect(card).to_contain_text('保留 7 天')
            expect(card).to_contain_text('处置期间，当前负责人和管理员')

        open_watch()
        expect(meta).to_contain_text('每段最长 60 秒')
        expect(card).not_to_contain_text('保持连接')
        stop()
        camera.select_option(primary)
        expect(hold).to_have_count(0)
        continuous.check()
        expect(hold).not_to_be_checked()
        history.check()
        duty.check()
        hold.check()
        verify_reset()
        history.check()
        duty.check()
        hold.uncheck()
        verify_reset()
        hold.check()
        history.check()
        duty.check()
        camera.select_option(other)
        expect(hold).to_have_count(0)
        continuous.check()
        expect(hold).not_to_be_checked()
        verify_reset()
        camera.select_option(primary)
        continuous.check()
        authorize()
        # An administrator rotates the same channel's authorization before the click.
        checkpoint('rotate')
        button('刷新状态').click()
        expect(button('确认开启')).to_have_count(0)
        expect(hold).not_to_be_checked()
        verify_reset()
        authorize()
        card.screenshot(path=folder/'confirm.png')
        button('确认开启').click()
        expect(meta).to_contain_text('保持连接')
        checkpoint('saved')
        page.set_viewport_size({'width': 390, 'height': 740})
        page.reload()
        open_watch()
        expect(meta).to_contain_text('保持连接')
        expect(meta).to_contain_text('每次最长 15 分钟')
        expect(meta).to_contain_text('报警前留图 · 可在处置时查看')
        assert card.evaluate('el=>el.scrollWidth<=el.clientWidth+1')
        card.screenshot(path=folder/'reloaded.png')
        checkpoint('revoke')
        button('刷新状态').click()
        expect(card).to_contain_text('授权或办理设置已变化')
        expect(button('立即复查')).to_have_count(0)
        card.screenshot(path=folder/'revoked.png')
        stop()
        expect(camera.locator('option[value="'+primary+'"]')).to_have_count(0)
        assert not errors
        chrome.close()


if __name__ == '__main__':
    browser()
else:
    from concurrent.futures import ThreadPoolExecutor

    import pytest
    from sqlalchemy import select
    from sqlalchemy.orm import Session

    from generic_agents.db import engine
    from generic_agents.industry_video import IndustryVideoWatch as Watch
    from generic_agents.models import MediaChannel, VideoReadReservation
    from tests.test_fire_continuous_watch import start
    from tests.test_fire_hint_browser import _workbench
    from tests.test_industry_video import station  # noqa: F401

    @pytest.mark.skipif(not os.getenv('GA_PLAYWRIGHT_PYTHON'), reason='Requires Chromium and built app')
    def test_explicit_connection_consent_survives_reload_and_can_stop_after_revocation(
            client, station, account, monkeypatch, tmp_path):  # noqa: F811
        wid, current, _ = start(client, station)
        original = current()
        channel = original['channel_id']
        watch = select(Watch).filter_by(workspace_id=wid, grant_id=original['grant_id'])
        with Session(engine()) as db, db.begin():
            # Pre-upgrade records have no connection flag.
            row = db.scalars(watch).one()
            row.data = {k: v for k, v in row.data.items() if k != 'keep_open'}
            other = MediaChannel(workspace_id=wid, gateway_id=db.get(MediaChannel, channel).gateway_id,
                                 path='ridge', data=dict(name='南坡', read_authorized=True, generation=1))
            db.add(other)
            db.flush()
            second = other.id
        assert current()['current'] and not current()['keep_open']

        with _workbench(station, monkeypatch) as link, ThreadPoolExecutor(1) as pool:
            payload = [link, *account[:2], str(tmp_path), channel, second]
            job = pool.submit(subprocess.run, [os.environ['GA_PLAYWRIGHT_PYTHON'], __file__],
                              input=json.dumps(payload), text=True, check=True, timeout=110)

            def wait(name):
                while not (tmp_path/name).exists():
                    if job.done():
                        job.result()
                        pytest.fail('Browser exited before '+name)
                    sleep(.05)

            wait('rotate')
            with Session(engine()) as db, db.begin():
                assert not db.scalars(watch).one().enabled
                source = db.get(MediaChannel, channel)
                source.data = dict(source.data, generation=source.data['generation']+1)
            choices = current()['channels']
            grant, = [c['keep_open'] for c in choices if c['id'] == channel]
            assert grant['duty_consent'] != original['channels'][0]['keep_open']['duty_consent']
            (tmp_path/'rotate.done').touch()
            wait('saved')
            engine().dispose()
            with Session(engine()) as db:
                row = db.scalars(watch).one()
                assert row.enabled and row.channel_id == channel
                assert all(row.data[k] is True for k in ('continuous','keep_open','retain_before','duty_before'))
                assert row.data['continuous_seconds'] == 900 and row.data['monitoring_consent'] == grant['duty_consent']
            assert current()['current'] and current()['connection_seconds'] is None
            (tmp_path/'saved.done').touch()
            wait('revoke')
            with Session(engine()) as db, db.begin():
                source = db.get(MediaChannel, channel)
                source.data = dict(source.data, read_authorized=False)
            (tmp_path/'revoke.done').touch()
            job.result()
        engine().dispose()
        with Session(engine()) as db:
            assert not db.scalars(watch).one().enabled
            assert not db.scalar(select(VideoReadReservation.id).filter_by(workspace_id=wid))
        assert not current()['active']
