"""Dispatch a second region of one real camera photo in an isolated workbench."""
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import subprocess
import sys
from urllib.parse import parse_qs, urlsplit
from uuid import uuid4


def _browse():
    from playwright.sync_api import expect, sync_playwright

    desk, user, password, output, width, parent, child, photo_hash = json.load(sys.stdin)
    folder = Path(output)
    reopening = child is not None
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        page = browser.new_page(viewport=dict(width=width, height=636 if width == 807 else 844),
                                locale='zh-CN', service_workers='block')
        page.set_default_timeout(12000)
        page.route('**/*', lambda route: route.continue_() if urlsplit(route.request.url).netloc ==
                   urlsplit(desk).netloc else route.abort())
        errors, posts = [], []
        page.on('pageerror', lambda error: errors.append(type(error).__name__))

        def dispatch(request):
            return request.method == 'POST' and urlsplit(request.url).path.endswith(
                '/tasks/' + parent + '/area-dispatch')

        page.on('request', lambda request: posts.append(request.post_data_json['request_id'])
                if dispatch(request) else None)
        lose_reply = width == 390 and not reopening
        committed = []

        def lose_first_reply(route):
            if not dispatch(route.request) or urlsplit(route.request.url).netloc != urlsplit(desk).netloc:
                return route.abort()
            result = route.fetch(max_redirects=0)
            assert result.ok
            committed.append(result.json()['task_id'])
            route.abort('connectionreset')

        if lose_reply:
            page.route('**/tasks/'+parent+'/area-dispatch',lose_first_reply,times=1)
        page.goto(desk + '&task=' + parent)
        page.locator('input[autocomplete=username]').fill(user)
        page.locator('input[type=password]').fill(password)
        page.locator('form button').first.click()

        def button(name, scope=page):
            return scope.get_by_role('button', name=name, exact=True)

        def at_task(identity):
            expect(page).to_have_url(re.compile(r'[?&]task=' + re.escape(identity) + r'(?:&|$)'))

        def screenshot(node, label):
            expect(node).to_be_visible()
            assert node.evaluate("""el => el.scrollWidth <= el.clientWidth+1 &&
                el.getBoundingClientRect().left >= -1 && el.getBoundingClientRect().right <= innerWidth+1""")
            # Only evidence panels are saved. Never snapshot the login form or header.
            node.screenshot(path=str(folder / f'{label}-{width}.png'))

        def check_picture(image):
            expect(image).to_be_visible()
            actual = image.evaluate("""async img => {
                await img.decode()
                const data = await (await fetch(img.currentSrc)).arrayBuffer()
                return Array.from(new Uint8Array(await crypto.subtle.digest('SHA-256', data)),
                                  n => n.toString(16).padStart(2,'0')).join('')
            }""")
            assert actual == photo_hash

        def dismiss_inbox():
            inbox = page.locator('.ia-inbox[aria-label="紧急告警"]')
            if inbox.is_visible():
                page.keyboard.press('Escape')
            expect(inbox).not_to_be_visible()

        sign = button('签收任务')
        signed = page.locator('.ia-ack-done').first
        original = button('放大查看摄像头画面', page.locator('.ia-camera-frame[data-view="origin"]'))
        dialog = page.locator('dialog[open]')
        origin = page.locator('.ia-area-origin')
        links = page.locator('.ia-area-list')
        follow = button('查看核查任务', links)
        expect(original).to_be_visible(timeout=15000)
        at_task(parent)
        dismiss_inbox()
        if not reopening:
            sign.click()
            expect(signed).to_be_visible()
            original.click()
            check_picture(dialog.locator('.ia-smoke-map img'))
            expect(dialog.locator('.ia-smoke-box[data-kind="primary"]')).to_have_count(2)
            select = button('报警位置 2', dialog)
            select.click()
            expect(select).to_have_attribute('aria-pressed', 'true')
            start = button('单独核查位置 2', dialog)
            confirm = button('确认派发', dialog)
            start.click()
            expect(confirm).to_be_visible()
            button('取消', dialog).click()
            expect(confirm).not_to_be_visible()
            assert not posts
            start.click()
            expect(confirm).to_be_in_viewport()
            screenshot(dialog, 'confirm')
            if lose_reply:
                confirm.click()
                expect(dialog.get_by_role('alert')).to_contain_text('尚未确认是否派发成功')
                confirm = button('重试派发',dialog)
                expect(confirm).to_be_in_viewport()
                screenshot(dialog,'retry')
            with page.expect_response(lambda response: dispatch(response.request)) as sent:
                confirm.click()
            assert sent.value.ok
            linked = button('查看核查任务', dialog)
            expect(linked).to_be_visible()
            expect(start).to_have_count(0)
            at_task(parent)
            screenshot(dialog, 'dispatched')
            linked.click()
        else:
            expect(signed).to_be_visible()
            expect(sign).to_have_count(0)
            expect(follow).to_have_count(1)
            follow.click()

        expect(origin).to_contain_text('核查位置 2', timeout=12000)
        opened, = parse_qs(urlsplit(page.url).query)['task']
        assert opened != parent and (not reopening or opened == child)
        dismiss_inbox()
        magnify = button('放大查看核查画面', origin)
        check_picture(magnify.locator('img'))
        expect(magnify.locator('rect')).to_have_count(2)
        screenshot(origin, 'origin')
        magnify.click()
        check_picture(dialog.locator('.ia-smoke-map img'))
        expect(button('核查位置 2', dialog)).to_have_attribute('aria-pressed', 'true')
        expect(dialog.locator('.ia-smoke-box').nth(1)).to_be_in_viewport()
        expect(button('单独核查位置 2', dialog)).to_have_count(0)
        screenshot(dialog, 'verification')
        button('关闭大图', dialog).click()
        if not reopening:
            expect(sign).to_be_visible()
            sign.click()
        expect(signed).to_be_visible()
        expect(sign).to_have_count(0)
        page.reload()
        expect(origin).to_contain_text('核查位置 2', timeout=12000)
        at_task(opened)
        expect(signed).to_be_visible()
        expect(sign).to_have_count(0)
        check_picture(magnify.locator('img'))
        button('查看原任务', origin).click()
        at_task(parent)
        expect(original).to_be_visible()
        expect(signed).to_be_visible()
        expect(sign).to_have_count(0)
        expect(follow).to_have_count(1)
        check_picture(original.locator('img'))
        assert len(posts) == (0 if reopening else 2 if lose_reply else 1)
        if lose_reply:
            assert committed==[opened] and posts[0]==posts[1]
        assert not errors
        browser.close()
        print(opened)


if __name__ == '__main__':
    _browse()
else:
    import pytest
    from sqlalchemy import select
    from sqlalchemy.orm import Session
    from generic_agents.db import engine
    from generic_agents.fire_inference_worker import close_workers
    from generic_agents.industry_automation import IndustryAlarm
    from generic_agents.industry_task_models import IndustryTask
    from generic_agents.industry_video_inference import runtime
    from generic_agents.models import User, now
    from generic_agents.security import password_hash
    from generic_agents.smoke_sequence import _aligned
    from tests.test_fire_alarm_areas import item
    from tests.test_fire_alarm_areas_browser import _picture
    from tests.test_fire_hint_browser import _workbench
    from tests.test_industry_video import _station, process, worker
    from tests.test_setup_trial import _ok

    def _login(client, staff, account, path):
        if _ok(client.get(path))['can_handle']:
            return client, _ok(client.get('/api/me'))['user_id'], account[:2]
        assert _ok(staff.get(path))['can_handle']
        actor = _ok(staff.get('/api/me'))['user_id']
        # The disposable station operator has no reusable login.
        with Session(engine()) as db, db.begin():
            operator = db.get(User, actor)
            login = (operator.username, str(uuid4()))
            operator.password_hash = password_hash(login[1])
        return staff, actor, login

    @pytest.fixture
    def brison_station(client, account, monkeypatch, provider):
        # Use the unmodified deployment worker and real model pins, not the
        # synthetic readings injected by the general-purpose station fixture.
        monkeypatch.setenv('GA_SMOKE_PROVIDER', provider)
        assert runtime()[2]['GA_SMOKE_PROVIDER'] == provider
        close_workers()
        try:
            yield from _station(client, account)
        finally:
            close_workers()

    @pytest.mark.skipif(os.getenv('GA_SMOKE_AREA_REPLAY') != '1', reason='Requires open Brison replay and Chromium')
    @pytest.mark.parametrize('provider,width', [('cpu', 807), ('coreml', 390)])
    def test_dispatch_second_visible_area_and_acknowledge_independently(
            client, account, brison_station, monkeypatch, tmp_path, provider, width):  # noqa: F811
        wid, url, current, _, _ = brison_station
        picture = _picture(True)
        monkeypatch.setattr(worker, 'capture', lambda *args: [(now(), picture)])
        infer = worker.infer
        calls = []

        def measured(*args, **kwargs):
            results = infer(*args, **kwargs)
            calls.extend(results)
            return results

        monkeypatch.setattr(worker, 'infer', measured)
        assert worker.watch_once(wid) and not current()['issue']
        result, = calls
        assert result['alarm'] and not result.get('compute_recovered')
        process(wid)

        def records():
            with Session(engine()) as db:
                tasks = {t.id: (t.status, t.accepted_by, t.accepted_at) for t in
                         db.scalars(select(IndustryTask).filter_by(workspace_id=wid))}
                alarms = list(db.execute(select(IndustryAlarm.signal_id, IndustryAlarm.task_id)
                                         .filter_by(workspace_id=wid)))
                return tasks, alarms

        before, alarms = records()
        (signal, parent), = alarms
        assert before[parent] == ('pending', None, None)
        path = url + '/tasks/' + parent
        actor_client, actor, login = _login(client, current.staff, account, path)
        regions = item(actor_client, path, signal)['smoke_regions']
        assert [r['kind'] for r in regions] == ['primary', 'primary']
        for truth in ([.93095355, .38518875, .94505045, .40445725],
                      [.51330105, .43391205, .53643095, .49015795]):
            assert sum(_aligned(r['box'], truth, .5) for r in regions) == 1

        def visit(size, child=None):
            with _workbench(brison_station, monkeypatch) as desk:
                params = [desk, *login, str(tmp_path), size, parent, child, sha256(picture).hexdigest()]
                return subprocess.check_output([os.environ['GA_PLAYWRIGHT_PYTHON'], __file__],
                                               input=json.dumps(params), text=True, timeout=85).strip()

        child = visit(width)
        engine().dispose()
        after, current_alarms = records()
        assert current_alarms == alarms and set(after) == set(before) | {child} and child not in before
        for identity in (parent, child):
            status, user, accepted_at = after[identity]
            assert (status, user) == ('in_progress', actor) and accepted_at is not None
        assert visit(390 if width == 807 else 807, child) == child
        engine().dispose()
        assert records() == (after, alarms)
        original = item(actor_client, path, signal)
        linked, = [loc for loc in original['area_dispatch']['locations'] if loc.get('task_id')]
        assert (linked['number'], linked['task_id']) == (2, child)
        child_path = url + '/tasks/' + child
        origin = _ok(actor_client.get(child_path))['incident_evidence']['area_origin']
        assert origin['available'] and (origin['task_id'], origin['number']) == (parent, 2)
        assert origin['regions'] == original['smoke_regions'] == regions
        assert actor_client.get(child_path + '/area-photo').content == picture
        assert actor_client.get(path + '/frames/' + signal).content == picture
