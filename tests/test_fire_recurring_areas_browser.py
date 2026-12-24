"""Controlled cross-photo dispatch. Real Brison JPEGs, scripted detections and a synthetic clock.

The source photos are 270 seconds apart. We deliberately present A then B+A
35 seconds apart. This checks the operator workflow, never detector performance.
"""
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import subprocess
import sys
from urllib.parse import urlsplit


def _browser():
    from playwright.sync_api import expect, sync_playwright

    desk, user, password, output, width, old, new, frames, hashes = json.load(sys.stdin)
    folder = Path(output)
    posted, errors = [], []
    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        page = browser.new_page(viewport=dict(width=width, height=636 if width == 807 else 844),
                                locale='zh-CN', service_workers='block')
        page.set_default_timeout(12000)
        page.route('**/*', lambda route: route.continue_() if urlsplit(route.request.url).netloc ==
                   urlsplit(desk).netloc else route.abort())
        page.on('pageerror', lambda error: errors.append(type(error).__name__))

        def submission(request):
            return request.method == 'POST' and urlsplit(request.url).path.endswith(
                '/tasks/' + new + '/area-dispatch')

        page.on('request', lambda req: posted.append(req.post_data_json.get('decision'))
                if submission(req) else None)

        def button(text, scope=page):
            return scope.get_by_role('button', name=text, exact=True)

        def at_task(identity):
            expect(page).to_have_url(re.compile(r'[?&]task=' + re.escape(identity) + r'(?:&|$)'))

        def snapshot(node, label):
            expect(node).to_be_visible()
            assert node.evaluate("""el => el.scrollWidth <= el.clientWidth+1 &&
                el.getBoundingClientRect().left >= -1 && el.getBoundingClientRect().right <= innerWidth+1""")
            node.screenshot(path=str(folder / f'controlled-{label}-{width}.png'))

        def photo(image, expected):
            expect(image).to_be_visible()
            actual = image.evaluate("""async img => {
                await img.decode()
                const bytes = await (await fetch(img.currentSrc)).arrayBuffer()
                const hash = await crypto.subtle.digest('SHA-256',bytes)
                return Array.from(new Uint8Array(hash), n=>n.toString(16).padStart(2,'0')).join('')
            }""")
            assert actual == expected

        dialog = page.locator('dialog[open]')
        thumb = button('放大查看摄像头画面', page.locator('.ia-camera-frame[data-view="origin"]'))
        linked = page.locator('.ia-area-list')
        match = dialog.locator('.ia-area-match')
        accept = button('签收任务')
        signed = page.locator('.ia-ack-done').first

        def open_second():
            at_task(new)
            expect(signed).to_be_visible()
            expect(accept).to_have_count(0)
            photo(thumb.locator('img'), hashes[1])
            thumb.click()
            photo(dialog.locator('.ia-smoke-map img'), hashes[1])
            position = button('报警位置 2', dialog)
            position.click()
            expect(position).to_have_attribute('aria-pressed', 'true')
            expect(dialog.locator('.ia-smoke-box[data-kind="primary"]')).to_have_count(2)

        def comparison():
            photo(match.locator('img[alt="上次核查画面"]'), hashes[0])
            expect(button('查看已有任务', match)).to_be_enabled()
            button('查看上次全图', match).click()
            button('放大上次位置', match).click()
            expect(button('沿用核查', dialog)).to_be_enabled()
            expect(button('另派核查', dialog)).to_be_enabled()

        def decide(action, confirmation, decision):
            before = len(posted)
            button(action, dialog).click()
            submit = button(confirmation, dialog)
            expect(submit).to_be_visible()
            assert len(posted) == before
            snapshot(dialog, decision)
            with page.expect_response(lambda res: submission(res.request)) as receipt:
                submit.click()
            response = receipt.value
            assert response.ok and posted[before:] == [decision]
            body = response.request.post_data_json
            assert body['number'] == 2 and body['frame'] == frames[1] and body['match_token']
            result = response.json()
            assert result['number'] == 2
            if decision == 'link':
                assert result['linked'] and result['task_id'] == old
                expect(dialog.locator('.ia-area-link')).to_contain_text('已沿用')
            elif decision == 'unlink':
                assert result['removed']
                expect(dialog.locator('.ia-area-link')).to_have_count(0)
            else:
                assert result['task_id'] not in (old, new) and not result.get('linked')
            return result['task_id']

        def persisted_link():
            page.reload()
            at_task(new)
            expect(signed).to_be_visible()
            expect(linked).to_contain_text('已沿用')
            expect(button('查看核查任务', linked)).to_have_count(1)
            photo(thumb.locator('img'), hashes[1])

        page.goto(desk + '&task=' + new)
        page.locator('input[autocomplete=username]').fill(user)
        page.locator('input[type=password]').fill(password)
        page.locator('form button').first.click()
        expect(thumb).to_be_visible(timeout=15000)
        at_task(new)
        inbox = page.locator('.ia-inbox[aria-label="紧急告警"]')
        if inbox.is_visible():
            page.keyboard.press('Escape')
        expect(inbox).not_to_be_visible()
        accept.click()
        if width==807:
            page.route('**/area-reference/**',lambda r:r.abort('connectionreset'),times=1)
        open_second()
        if width==807:
            retry=button('重试加载上次画面',match)
            expect(retry).to_be_visible()
            expect(button('沿用核查',match)).to_be_disabled()
            expect(button('另派核查',match)).to_be_enabled()
            assert not posted
            retry.click()
        comparison()
        snapshot(dialog, 'match')
        if width == 807:
            decide('沿用核查', '确认沿用', 'link')
            persisted_link()
            button('查看核查任务', linked).click()
            at_task(old)
            back = button('返回本次报警')
            expect(back).to_be_visible()
            photo(thumb.locator('img'), hashes[0])
            page.reload()
            at_task(old)
            photo(thumb.locator('img'), hashes[0])
            expect(page.locator('.ia-area-followups')).to_contain_text('后续报警 · 位置 2')
            expect(button('查看后续报警')).to_be_visible()
            back.click()
            open_second()
            decide('撤销关联', '确认撤销', 'unlink')
            page.reload()
            open_second()
            comparison()
            decide('沿用核查', '确认沿用', 'link')
            persisted_link()
            assert posted == ['link', 'unlink', 'link']
            button('查看核查任务', linked).click()
            at_task(old)
            button('查看后续报警').click()
            at_task(new)
            photo(thumb.locator('img'), hashes[1])
            target = old
        else:
            target = decide('另派核查', '确认派发', 'dispatch')
            button('查看核查任务', dialog).click()
            origin = page.locator('.ia-area-origin')
            expect(origin).to_contain_text('核查位置 2')
            at_task(target)
            page.reload()
            expect(origin).to_contain_text('核查位置 2')
            photo(button('放大查看核查画面', origin).locator('img'), hashes[1])
            expect(accept).to_be_visible()
            snapshot(origin, 'new-verification')
            button('查看原任务', origin).click()
            at_task(new)
            expect(button('查看核查任务', linked)).to_have_count(1)
            expect(linked).not_to_contain_text('已沿用')
            photo(thumb.locator('img'), hashes[1])
            assert posted == ['dispatch']
        assert not errors
        browser.close()
        print(target)


if __name__ == '__main__':
    _browser()
else:
    import pytest
    from sqlalchemy import select
    from sqlalchemy.orm import Session
    from generic_agents.db import engine
    from generic_agents.industry_automation import IndustryAlarm
    from generic_agents.industry_task_models import IndustryTask
    from tests import test_fire_same_photo as replay
    from tests.test_fire_alarm_areas import item
    from tests.test_fire_alarm_areas_browser import _picture
    from tests.test_fire_area_dispatch_browser import _login
    from tests.test_fire_hint_browser import _workbench
    from tests.test_fire_same_photo import observe, shot, station, watch  # noqa: F401
    from tests.test_industry_tasks import _post
    from tests.test_setup_trial import _ok

    def _pictures():
        # Two distinct, already-open development inputs. No copies in source control.
        root = Path(os.environ['GA_FIRE_RESEARCH']) / '远近烟羽同屏-1219/archive'
        key = '3955ad92fe740ce8bcfbeb973369fe4a7b641b3e44c48e59f253b071e4ed482f'
        first = (root / key / '0.jpg').read_bytes()
        assert sha256(first).hexdigest() == 'a21cc92629b1829077800d00748578215106464ca56d698f6542c27e9e7a775a'
        return {1: first, 2: _picture(True)}

    @pytest.mark.skipif(os.getenv('GA_SMOKE_AREA_REPLAY') != '1', reason='Requires open Brison photos and Chromium')
    @pytest.mark.parametrize('width', [807, 390], ids=['reuse-undo-reuse', 'choose-separate'])
    def test_controlled_two_photos_link_or_dispatch(
            client, account, station, observe, monkeypatch, tmp_path, width):  # noqa: F811
        wid, url, current, _, _ = station
        pictures = _pictures()
        monkeypatch.setattr(replay, '_media', pictures.__getitem__)
        # Published right-hand boxes on the two images. Hide the earlier left
        # detection so the second read really raises its own primary alarm.
        a1 = [.93063715, .3878483, .94445285, .4043117]
        a2 = [.93095355, .38518875, .94505045, .40445725]
        b = [.51330105, .43391205, .53643095, .49015795]
        initial = observe(0, (1, shot(a1, cue=a1)))
        (first, old), = initial.items()
        old_path = url + '/tasks/' + old
        actor_client, actor, login = _login(client, current.staff, account, old_path)
        _post(actor_client, old_path, _ok(actor_client.get(old_path)), 'accept')
        alarms = observe(35, (2, shot(b, a2, cue=b)))
        (second, new), = alarms.items() - initial.items()
        assert new != old and alarms == {first: old, second: new}
        path = url + '/tasks/' + new
        assert _ok(actor_client.get(path))['status'] == 'pending'
        hashes = [sha256(pictures[i]).hexdigest() for i in (1, 2)]
        with _workbench(station, monkeypatch) as desk:
            params = [desk, *login, str(tmp_path), width, old, new, [first, second], hashes]
            target = subprocess.check_output([os.environ['GA_PLAYWRIGHT_PYTHON'], __file__],
                                             input=json.dumps(params), text=True, timeout=100).strip()
        engine().dispose()
        with Session(engine()) as db:
            tasks = {t.id: (t.status, t.accepted_by) for t in db.scalars(
                select(IndustryTask).filter_by(workspace_id=wid))}
            assigned = list(db.execute(select(IndustryAlarm.signal_id, IndustryAlarm.task_id)
                                       .filter_by(workspace_id=wid)))
            assert len(assigned) == 2 and dict(assigned) == alarms
            assert tasks[old] == tasks[new] == ('in_progress', actor)
            if width == 807:
                assert target == old and set(tasks) == {old, new}
            else:
                assert target not in (old, new) and set(tasks) == {old, new, target}
                assert tasks[target] == ('pending', None)
        row, = item(actor_client, path, second)['area_dispatch']['locations']
        assert row['number'] == 2 and row['task_id'] == target
        assert bool(row.get('linked')) == (width == 807)
        assert actor_client.get(old_path + '/frames/' + first).content == pictures[1]
        assert actor_client.get(path + '/frames/' + second).content == pictures[2]
        if width == 390:
            assert actor_client.get(url + '/tasks/' + target + '/area-photo').content == pictures[2]
