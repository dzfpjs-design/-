"""A public timelapse through the actual RTSP gateway. Never use elapsed time as smoke onset."""
from contextlib import ExitStack
from hashlib import sha256
import json
import os
from pathlib import Path
import sys
import time
from urllib.parse import parse_qs, urlsplit


def review():
    from playwright.sync_api import expect, sync_playwright

    url, user, password, root, _, _ = json.load(sys.stdin)
    folder = Path(root)
    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        page = browser.new_page(viewport={'width': 807, 'height': 636}, locale='zh-CN')
        errors = []
        page.on('pageerror', lambda exc: errors.append(type(exc).__name__))
        page.goto(url)
        page.locator('input[autocomplete=username]').fill(user)
        page.locator('input[type=password]').fill(password)
        with page.expect_response(lambda r: r.url.endswith('/alerts') and r.ok) as initial:
            page.locator('form button').first.click()
        assert initial.value.json()['total'] == 0
        (folder/'ready').touch()
        card = page.locator('.ia-inbox button.ia-alert-item').filter(has_text='疑似烟雾').first
        expect(card).to_be_visible(timeout=85000)
        card.click()
        zoom = page.get_by_role('button', name='放大查看摄像头画面', exact=True).first
        expect(zoom).to_be_visible()
        task_url = page.url
        task, = parse_qs(urlsplit(task_url).query)['task']
        zoom.click()
        dialog = page.get_by_role('dialog', name='摄像头画面大图')
        img = dialog.locator('img')
        expect(img).to_be_visible()
        digest = img.evaluate("""async im => {
            await im.decode()
            const data = await (await fetch(im.src)).arrayBuffer()
            return Array.from(new Uint8Array(await crypto.subtle.digest('SHA-256', data)),
                              b=>b.toString(16).padStart(2,'0')).join('')
        }""")
        dialog.screenshot(path=folder/'received.png')
        dialog.get_by_role('button', name='关闭大图').click()
        sign = page.get_by_role('button', name='签收任务', exact=True)
        sign.click()
        signed = page.locator('.ia-ack-done').first
        expect(signed).to_be_visible()
        page.reload()
        expect(page).to_have_url(task_url)
        expect(signed).to_be_visible()
        expect(sign).to_have_count(0)
        expect(zoom).to_be_visible()
        assert not errors
        (folder/'signed.json').write_text(json.dumps([task, digest]))
        browser.close()


if __name__ == '__main__':
    review()
else:
    import pytest
    from sqlalchemy import select
    from sqlalchemy.orm import Session
    from generic_agents.config import settings
    from generic_agents.db import engine
    from generic_agents.industry_task_models import IndustryTask
    from generic_agents.models import Audit, VideoReadReservation
    from tests.test_fire_alert_arrival_browser import _duty_browser
    from tests.test_fire_continuity import alarms
    from tests.test_fire_gateway_burst import devices, runner
    from tests.test_fire_rtsp_duty import connect, gateway, stop
    from tests.test_industry_video import _station
    from tests.test_setup_trial import _ok

    @pytest.mark.skipif(not os.getenv('GA_FIRE_BLACK_CANYON'), reason='Private offline copy of public fire footage')
    def test_black_canyon_from_video_to_acknowledged_original(client, account, monkeypatch, tmp_path):
        # The consent and worker belong only to _station's disposable test workspace.
        clip = Path(os.environ['GA_FIRE_BLACK_CANYON'])
        assert sha256(clip.read_bytes()).hexdigest() == '5680a3d466e8aff1b9265a783b86df19d5eecebee573028ce86734f484178411'
        for station in _station(client, account):
            wid, url, _, change, _ = station
            _ok(change('stop'))
            subject, _ = next(devices(client, url))
            with ExitStack() as stack:
                api, rtsp, names, pubs = gateway(stack, [clip], tmp_path)
                monkeypatch.setenv('GA_MEDIA_ALLOWED_ORIGINS', api+','+rtsp)
                monkeypatch.setattr(settings(), 'media_allowed_origins', api+','+rtsp)
                channels = connect(client, url, [subject], names, api, rtsp)
                with _duty_browser(client, account, station, monkeypatch, tmp_path, viewer=__file__) as (actor, ui):
                    with runner(wid, tmp_path) as worker:
                        deadline = time.monotonic()+90
                        while not (tmp_path/'signed.json').exists():
                            assert worker.poll() is None and ui.poll() is None and pubs[0].poll() is None
                            assert time.monotonic() < deadline
                            time.sleep(.2)
                    task, digest = json.loads((tmp_path/'signed.json').read_bytes())
                engine().dispose()
                endpoint = url+'/tasks/'+task
                links = alarms(wid)
                assert task in links.values()
                candidates = [signal for signal, parent in links.items() if parent == task]
                matches = []
                for key in candidates:
                    image = client.get(endpoint+'/frames/'+key)
                    if image.status_code == 200 and sha256(image.content).hexdigest() == digest:
                        matches.append(key)
                signal, = matches
                with Session(engine()) as db:
                    work = db.get(IndustryTask, task)
                    assert work.workspace_id == wid and work.status == 'in_progress' and work.accepted_by == actor
                    frame, = db.scalars(select(Audit).filter_by(workspace_id=wid, object_id=signal,
                                                                action='industry.video.frame')).all()
                    receipt = db.get(VideoReadReservation, frame.data['receipt'])
                    assert receipt.workspace_id == wid and receipt.channel_id == channels[subject]
                    assert receipt.data['receipt']['request']['mode'] == 'automatic'
                    assert frame.data['segment_batch'] >= 1
                    assert frame.data['category'] in ('alert','broad')
                # The worker is gone. Its paired observations must still be
                # present, while elapsed time alone cannot create new coverage.
                watch = url + '/video-watch'
                def exposure():
                    active, = [r for r in _ok(client.get(watch))['rows']
                               if r['channel_id'] == channels[subject]]
                    return active['coverage']
                before = exposure()
                assert before and before['today']['elapsed_ms'] > 0
                time.sleep(.25)
                engine().dispose()
                after = exposure()
                if before['today']['date'] == after['today']['date']:
                    assert before['today']['clear_ms'] == after['today']['clear_ms']
                    assert after['today']['gap_ms'] > before['today']['gap_ms']
                (tmp_path/'coverage.json').write_text(json.dumps(dict(before=before, after=after)))
                stop(client, watch, channels[subject])
                with Session(engine()) as db:
                    events = db.scalars(select(Audit).filter_by(workspace_id=wid, action='industry.video.stop'))
                    closed, = [e.data['coverage'] for e in events if e.data.get('coverage')]
                    assert closed['since'] == before['since']
                    assert sum(d['clear_ms'] for d in closed['days']) > 0
                assert exposure() is None
                engine().dispose()
                assert _ok(client.get(endpoint))['status'] == 'in_progress'
                print('Matched authorized video receipt, signed task and browser original', digest[:12])
