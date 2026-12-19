"""Weak-frame referrals through the built desk and a disposable PostgreSQL workspace."""
from datetime import timedelta
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import subprocess
import sys


def browser():
    from playwright.sync_api import sync_playwright, expect
    url, username, password, digest, folder = json.load(sys.stdin)
    with sync_playwright() as pw:
        chrome = pw.chromium.launch()
        page = chrome.new_page(viewport={'width': 807, 'height': 636}, locale='zh-CN', timezone_id='Asia/Shanghai')
        errors = []
        page.on('pageerror', lambda e: errors.append(type(e).__name__))
        page.set_default_timeout(10000)

        def click(name, root=page):
            root.get_by_role('button', name=name, exact=True).click()

        def open_queue():
            click('智能体管理')
            click('视频值守')
            card = page.locator('.iv-camera').first
            card.get_by_role('button', name=re.compile('^画面复核与抽查')).click()
            return card.locator('.ivr-review')

        def check_image(img):
            expect(img).to_be_visible()
            assert img.evaluate("""async node=>{
                await node.decode();
                const bytes=await (await fetch(node.currentSrc)).arrayBuffer();
                const hash=await crypto.subtle.digest('SHA-256',bytes);
                return Array.from(new Uint8Array(hash),x=>x.toString(16).padStart(2,'0')).join('');
            }""") == digest

        def snapshot(name, root):
            assert root.evaluate("el=>el.scrollWidth<=el.clientWidth+2")
            root.screenshot(path=str(Path(folder) / (name+'.png')))

        page.goto(url)
        page.locator('input[autocomplete=username]').fill(username)
        page.locator('input[type=password]').fill(password)
        page.locator('form button').first.click()
        review = open_queue()
        frame = review.locator('.ivr-frame')
        if sys.argv[1:] == ['--hpwren']:
            expect(frame.locator('.ivr-related > div')).to_have_count(1)
            expect(frame.locator('.ivr-related')).to_contain_text('风速 1.4 米/秒，相对湿度 14.8%')
        else:
            expect(frame.locator('.ivr-related > div')).to_have_count(3)
        expect(review.get_by_role('button', name='上报烟情')).to_have_count(0)
        check_image(frame.locator('.ia-thumb img'))
        snapshot('before', frame)
        click('有烟', frame)
        saved = review.locator('.ivr-recent-hint')
        click('上报烟情', saved)
        click('取消', saved)
        page.set_viewport_size(dict(width=390, height=844))
        click('上报烟情', saved)
        check_image(saved.locator('.ia-thumb img'))
        snapshot('confirm', saved)

        def drop_reply(route):
            response = route.fetch()
            assert response.ok
            route.abort()

        page.route('**/hint/*/report', drop_reply, times=1)
        click('确认上报', saved)
        expect(saved).to_contain_text('上报结果待确认')
        click('重新核对', saved)
        expect(saved.get_by_role('button', name='查看警情')).to_be_visible()
        snapshot('restored', saved)
        page.reload()
        review = open_queue()
        review.get_by_role('button', name=re.compile('^补查线索')).click()
        click('有烟 1', review)
        click('查看警情', review)
        report = page.locator('.ia-incident-evidence details').filter(
            has=page.locator('summary', has_text='人工上报')).locator('.ia-report')
        expect(report).to_have_count(1)
        expect(report).to_contain_text('疑似烟雾核查')
        check_image(report.locator('.ia-thumb img'))
        snapshot('incident', report)
        click('放大查看上报原图', report)
        check_image(report.locator('dialog[open] img'))
        click('关闭大图', report)
        assert not errors
        chrome.close()


if __name__ == '__main__':
    browser()
else:
    import pytest
    from sqlalchemy import select
    from sqlalchemy.orm import Session

    from generic_agents.db import engine
    from generic_agents.industry_task_models import IndustryIncident
    from generic_agents.models import now
    from tests.test_fire_fusion import _context_grant, _hotspot
    from tests.test_fire_hint_browser import _workbench
    from tests.test_fire_hints import _shoot
    from tests.test_fire_review import _media
    from tests.test_industry_observation import _ingest
    from tests import test_industry_video as video
    from tests.test_industry_video import _station, worker, process
    from tests.test_setup_trial import _ok

    station = video.station

    @pytest.mark.skipif(not os.getenv('GA_PLAYWRIGHT_PYTHON'), reason='Requires the built workbench')
    def test_report_lost_acknowledgement_and_open_evidence(client, station, account, monkeypatch, tmp_path):
        _exercise(client, station, account, monkeypatch, tmp_path)

    @pytest.mark.skipif(not all(os.getenv(k) for k in ('GA_FIRE_CUE_PHOTO', 'GA_PLAYWRIGHT_PYTHON',
                                                       'GA_SMOKE_PYTHON')), reason='Requires original and local models')
    def test_local_models_and_real_weak_frame_in_disposable_workspace(client, account, monkeypatch, tmp_path):
        from tests.test_fire_review_cue_browser import PHOTO_SHA
        raw = Path(os.environ['GA_FIRE_CUE_PHOTO']).read_bytes()
        assert sha256(raw).hexdigest() == PHOTO_SHA

        def capture(gateway, channel, validate, seconds):
            validate()
            return [(now(), raw)]

        monkeypatch.setattr(worker, 'capture', capture)
        for active in _station(client, account):
            _exercise(client, active, account, monkeypatch, tmp_path, raw)

    @pytest.mark.skipif(not all(os.getenv(k) for k in ('GA_FIRE_HPWEATHER', 'GA_FIRE_RESEARCH',
                                                       'GA_PLAYWRIGHT_PYTHON', 'GA_SMOKE_PYTHON')),
                        reason='Requires paired HPWREN archives and local models')
    def test_paired_archive_through_the_local_models_and_desk(client, account, monkeypatch, tmp_path):
        # Only the disposable test workspace uses a shifted clock and a test camera binding.
        from scripts.fire_watch_weather import audit
        root = Path(os.environ['GA_FIRE_RESEARCH'])
        review = audit(root, Path(os.environ['GA_FIRE_HPWEATHER']))
        match, = [item for item in review['rows'] if item['group'] == '20191006_FIRE_lp-e-mobo-c'
                  and item['t'] == 59]
        assert match['weak'] and not match['alarm'] and match['box_status'] == 'annotated'
        raw = (root / '样本库/frames/20191006_FIRE_lp-e-mobo-c/1570385763_+00059.jpg').read_bytes()
        assert sha256(raw).hexdigest() == match['digest']
        facts = match['weather']
        assert facts['wind_age'] == 0 and facts['humidity_age'] == 8

        def capture(gateway, channel, validate, seconds):
            validate()
            return [(now(), raw)]

        monkeypatch.setattr(worker, 'capture', capture)
        for active in _station(client, account):
            _exercise(client, active, account, monkeypatch, tmp_path, raw, facts)

    def _exercise(client, station, account, monkeypatch, tmp_path, raw=None, facts=None):
        wid, url, _, _, sensor = station
        weather = _context_grant(client, sensor, 'wind', 'sensor', 'fire_weather', 'wind_m_s')
        _ok(client.put(url + '/observation-grants', json=weather))
        if facts:
            _ingest(client, weather, {k: facts[k] for k in ('wind_m_s', 'humidity_pct')},
                    age=max(facts['wind_age'], facts['humidity_age']))
        else:
            sat = _context_grant(client, sensor, 'thermal', 'satellite', 'thermal_anomaly', 'consecutive')
            _ok(client.put(url + '/observation-grants', json=sat))
            _ingest(client, weather, dict(wind_m_s=9, humidity_pct=30, rain_mm=0))
            _ingest(client, sat, dict(_hotspot(now() - timedelta(seconds=1)), latitude=24.009, longitude=117.))
            _ingest(client, sensor, dict(smoke_concentration=23 if raw else 88))
        if raw:
            assert worker.watch_once(wid)
            process(wid)
            assert station[2]()['latest']['category'] == 'weak'
            assert not _ok(client.get(url + '/tasks'))['items']
        else:
            _shoot(wid, monkeypatch, 13)
        with _workbench(station, monkeypatch) as desk:
            data = [desk, account[0], account[1], sha256(raw or _media(13)).hexdigest(), str(tmp_path)]
            args = [os.environ['GA_PLAYWRIGHT_PYTHON'], __file__] + (['--hpwren'] if facts else [])
            subprocess.run(args, input=json.dumps(data),
                           text=True, check=True, timeout=70)
        engine().dispose()
        with Session(engine()) as db:
            entry, = db.scalars(select(IndustryIncident).filter_by(workspace_id=wid))
            assert len(entry.reports) == 1 and entry.reports[0]['hint']['sha'] == data[3]
            assert entry.reports[0]['linked'] is (not raw)
