"""Follow two separate alarms from one camera in the actual duty application."""
from hashlib import sha256
import json
import os
from pathlib import Path
import sys
import time


def journey():
    from playwright.sync_api import expect, sync_playwright
    url, user, password, directory, digests, _ = json.load(sys.stdin)
    folder = Path(directory)
    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        page = browser.new_page(viewport=dict(width=807, height=636), locale='zh-CN')
        errors = []
        page.on('pageerror', lambda exc: errors.append(str(exc)))
        page.goto(url)
        page.locator('input[autocomplete=username]').fill(user)
        page.locator('input[type=password]').fill(password)
        with page.expect_response(lambda r: r.url.endswith('/alerts') and r.ok) as initial:
            page.locator('form button').first.click()
        assert not initial.value.json()['total']
        bell = page.locator('.ia-alert-toggle')
        card = page.locator('section.ia-inbox button.ia-alert-item')
        (folder/'ready').touch()
        for i, expected in enumerate(digests):
            expect(bell).to_contain_text('待签收 1', timeout=18000)
            if bell.get_attribute('aria-expanded') == 'false':
                bell.click()
            expect(card).to_have_count(1)
            expect(card).to_contain_text('待我签收')
            if i:
                expect(card).to_contain_text('单独核查')
            card.click()
            if i:
                expect(page.locator('.ia-warn').filter(has_text='另一处')).to_be_visible()
            thumb = page.locator('.ia-camera-frame .ia-thumb img').first
            expect(thumb).to_be_visible()
            for _ in range(80):
                image = thumb.evaluate("""async img => {
                    await img.decode()
                    return Array.from(new Uint8Array(await (await fetch(img.src)).arrayBuffer()))
                }""")
                if sha256(bytes(image)).hexdigest() == expected:
                    break
                page.wait_for_timeout(100)
            else:
                raise AssertionError('The current task did not show its own original')
            button = page.get_by_role('button', name='签收任务', exact=True)
            expect(button).to_be_visible()
            if dest := os.environ.get('GA_FIRE_POSITION_SCREEN'):
                page.screenshot(path=Path(dest)/f'alert-{i}.png')
            button.click()
            expect(page.locator('.ia-ack-done').first).to_be_visible()
            expect(bell).not_to_contain_text('待签收 1')
            if not i:
                page.set_viewport_size(dict(width=390, height=680))
                (folder/'accepted').touch()
        with page.expect_response(lambda r: r.url.endswith('/alerts') and r.ok) as poll:
            page.reload()
        assert not poll.value.json()['total'] and not errors
        browser.close()


if __name__ == '__main__':
    journey()
else:
    import pytest
    from sqlalchemy import select
    from sqlalchemy.orm import Session
    from generic_agents.db import engine
    from generic_agents.industry_task_models import IndustryTask
    from tests.test_fire_alert_arrival_browser import _duty_browser
    from tests.test_fire_continuity import alarms
    from tests.test_fire_wide_position import LEFT, RIGHT, watch, station, _media  # noqa: F401

    @pytest.mark.skipif(not os.getenv('GA_PLAYWRIGHT_PYTHON'), reason='Needs the built duty UI and Chromium')
    def test_respond_to_another_fire_without_leaving_the_desk(client, account, station, watch,  # noqa: F811
                                                              monkeypatch, tmp_path):
        wid = station[0]
        observe, _ = watch
        photos = [sha256(_media(i)).hexdigest() for i in (1, 3)]
        with _duty_browser(client, account, station, monkeypatch, tmp_path,
                           late=photos, viewer=__file__) as (actor, proc):
            first = observe(0, (1, LEFT, .81))
            until = time.monotonic()+22
            while not (tmp_path/'accepted').exists():
                assert proc.poll() is None and time.monotonic() < until
                time.sleep(.1)
            second = observe(35, (2, LEFT, .94), (3, RIGHT, .78))
            assert second and proc.wait(timeout=28) == 0
        engine().dispose()
        tasks = alarms(wid)
        assert tasks[first] != tasks[second]
        with Session(engine()) as db:
            signed = db.scalars(select(IndustryTask).where(IndustryTask.id.in_(list(tasks.values())),
                                IndustryTask.workspace_id == wid)).all()
            assert len(signed) == 2
            assert all(t.status == 'in_progress' and t.accepted_by == actor for t in signed)
