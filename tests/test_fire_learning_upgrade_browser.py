"""Exercise legacy review model replacement against the built desk and a disposable database."""
from copy import deepcopy
import json
import os
import re
import subprocess
import sys
import threading
import time
from urllib.parse import urlsplit


def _browser():
    from playwright.sync_api import expect, sync_playwright

    desk, username, password, path, phase = json.load(sys.stdin)
    assert urlsplit(desk).hostname == '127.0.0.1'
    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True)
        size = dict(width=1280, height=840) if phase == 'publish' else dict(width=390, height=680)
        page = browser.new_page(viewport=size, locale='zh-CN')
        page.set_default_timeout(12000)
        errors = []
        page.on('pageerror', lambda exc: errors.append(type(exc).__name__))
        review = page.locator('.iv-camera .ivr-review')

        def button(name):
            return review.get_by_role('button', name=name, exact=True)

        def review_request(response, method):
            return response.request.method == method and urlsplit(response.url).path == path

        def open_review():
            page.get_by_role('button', name='智能体管理', exact=True).click()
            page.get_by_role('button', name='视频值守', exact=True).click()
            with page.expect_response(lambda r: review_request(r, 'GET')) as loading:
                review.get_by_role('button', name=re.compile('^画面复核与抽查')).click()
            assert loading.value.ok
            return loading.value.json()

        def save(name):
            with page.expect_response(lambda r: review_request(r, 'POST')) as saving:
                button(name).click()
            assert saving.value.ok and saving.value.json()['ok']
            return saving.value.request.post_data_json['action']

        page.goto(desk)
        page.locator('input[autocomplete=username]').fill(username)
        page.locator('input[type=password]').fill(password)
        page.locator('form button').first.click()
        data = open_review()
        def capture(state):
            directory = os.getenv('GA_REVIEW_RECOVERY_SCREEN')
            if directory:
                panel = review.locator('.ivr-model')
                assert panel.evaluate('node => node.scrollWidth <= node.clientWidth + 1')
                panel.screenshot(path=os.path.join(directory, state + '.png'))

        if phase=='conflict':
            assert data['active'] and data['pending']==1
            expect(button('退回原方案')).to_be_enabled()

            def lose_reply(route):
                if route.request.method=='POST':
                    reply=route.fetch()
                    assert reply.ok and reply.json().get('restored')
                    route.abort()
                else:
                    route.continue_()
            page.route('**/review',lose_reply,times=1)
            button('有烟').click()
            expect(button('重试保存')).to_be_visible()
            assert save('重试保存')=='label'
            expect(review.get_by_text('已保存，已恢复原补查规则',exact=True)).to_be_visible()
            expect(button('退回原方案')).to_have_count(0)
            page.reload()
            data = open_review()
            assert data['learning'] and not data['active'] and not data['previous'] and not data['pending']
            expect(review.locator('.ivr-model')).to_contain_text('已恢复原补查规则')
            expect(button('启用补查方案')).to_have_count(0)
            capture('conflict')
            assert not errors
            browser.close()
            return

        if phase == 'suspended':
            assert data['suspended'] and not data['active'] and not data['previous']
            expect(review.get_by_text('已暂停', exact=True)).to_be_visible()
            expect(button('停用此方案')).to_be_enabled()
            expect(button('启用补查方案')).to_have_count(0)
            capture('suspended')
            button('停用此方案').click()
            expect(review.get_by_text('资料恢复后仍停用此方案？')).to_be_visible()
            capture('confirm')
            assert save('确认停用') == 'restore_default'
            expect(button('停用此方案')).to_have_count(0)
            page.reload()
            saved = open_review()
            assert saved['blocked_by_sample'] and not saved['suspended'] and not saved['active']
            assert not errors
            browser.close()
            return
        if phase == 'publish':
            assert data['needs_evaluation'] and data['learning']
            assert not data['active'] and not data['candidate'] and not data['previous']
            expect(button('重新评估')).to_be_enabled()
            expect(button('启用补查方案')).to_have_count(0)
            capture('retry')
            assert save('重新评估') == 'reassess'
            expect(button('启用补查方案')).to_be_enabled()
            expect(button('重新评估')).to_have_count(0)
            capture('evaluated')
            button('启用补查方案').click()
            assert save('确认启用') == 'publish'
            expect(button('退回原方案')).to_be_enabled()
        else:
            assert phase == 'rollback' and data['active'] and not data['previous']
            button('退回原方案').click()
            assert save('确认退回') == 'rollback'
            expect(button('启用补查方案')).to_be_enabled()
        page.reload()
        saved = open_review()
        assert saved['active'] is (phase == 'publish')
        assert saved['candidate']['active'] is saved['active'] and not saved['previous']
        assert saved['learning'] and saved['candidate']['recommended'] and not saved['needs_evaluation']
        expect(button('重新评估')).to_have_count(0)
        if saved['active']:
            expect(button('退回原方案')).to_be_enabled()
        else:
            expect(button('启用补查方案')).to_be_enabled()
            expect(button('退回原方案')).to_have_count(0)
        assert not errors
        browser.close()


def _serve_once():
    """A separate service process per browser login, sharing only the test store."""
    import uvicorn
    from sqlalchemy.engine import make_url
    db = make_url(os.environ['GA_DATABASE_URL'])
    assert db.host == '127.0.0.1' and re.fullmatch('ga_test_[0-9a-f]{12}', db.database)
    from generic_agents.api import app
    from generic_agents.config import settings

    url, wid, account, path, phase = json.load(sys.stdin)
    server = uvicorn.Server(uvicorn.Config(app, host='127.0.0.1', port=0, log_level='warning',
                                           access_log=False))
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    try:
        for _ in range(120):
            if server.started:
                break
            time.sleep(.05)
        assert server.started
        site = 'http://127.0.0.1:' + str(server.servers[0].sockets[0].getsockname()[1])
        settings().allowed_origins = site
        desk = f"{site}/setup/?view=industry&instance={url.split('/')[-1]}&workspace={wid}"

        subprocess.run([os.getenv('GA_PLAYWRIGHT_PYTHON', sys.executable), __file__],
                       input=json.dumps([desk, *account[:2], path, phase]),
                       text=True, check=True, timeout=90)
    finally:
        server.should_exit = True
        thread.join(5)
    assert not thread.is_alive()


if __name__ == '__main__':
    if sys.argv[1:] == ['--serve']:
        _serve_once()
    else:
        _browser()
else:
    import pytest
    from sqlalchemy import select
    from sqlalchemy.orm import Session

    from generic_agents.config import settings
    from generic_agents.db import engine
    from generic_agents.fire_review import FireBook, FireFrame
    from tests.test_fire_review import _change, _check_model, _endpoint, _seed
    from tests.test_industry_video import process, _station, sample, worker
    from tests.test_setup_trial import _ok

    @pytest.fixture()
    def station(client, account, monkeypatch):
        # Keep the installed detector identities. Only media and outputs are
        # controlled so fresh API processes can enforce the real model binding.
        monkeypatch.setattr(worker, 'capture', sample)
        monkeypatch.setattr(worker, 'infer', lambda *a: [dict(smoke_probability=.81,
                            secondary_score=.9, alarm=True, follow_up=True,
                            category='broad', reason='云雾干扰待核实')])
        yield from _station(client, account)

    @pytest.mark.skipif(os.getenv('GA_FIRE_REVIEW_UPGRADE') != '1',
                        reason='Requires installed detectors, the built desk, Chromium and isolated PostgreSQL')
    def test_conflicting_supplement_retires_active_after_lost_approval_response(client,account,station):
        from generic_agents import fire_review_partition as policy
        from generic_agents.industry_video import IndustryVideoWatch
        wid,url,current,_,_ = station
        assert worker.watch_once(wid)
        process(wid)
        with Session(engine()) as db, db.begin():
            labels=_seed(db,wid)
            row=db.scalar(select(IndustryVideoWatch).filter_by(workspace_id=wid))
            extra=db.get(FireFrame,labels[-1]['frame_id'])
            extra.task_id=next(f.task_id for label in labels[:-1] if label['label']=='clear'
                and policy.role(row.channel_id,(f:=db.get(FireFrame,label['frame_id'])).observed
                    .astimezone(policy.LOCAL).date().isoformat())=='train')
        path=_endpoint(url,current)
        for label in labels[:-1]:
            _change(client,path,'label',**label)
        first=_change(client,path,'authorize')
        assert _change(client,path,'publish')['active']
        _check_model(wid,first['version'])
        engine().dispose()
        subprocess.run([sys.executable,__file__,'--serve'],
            env={**os.environ,'GA_STORAGE_DIR':str(settings().storage_dir)},
            input=json.dumps([url,wid,account[:2],path,'conflict']),text=True,check=True,timeout=120)
        engine().dispose()
        _check_model(wid,None)
        with Session(engine()) as db:
            book=db.scalars(select(FireBook).filter_by(workspace_id=wid)).one()
            assert book.version==first['version']+2 and not book.data.get('history')
            assert not book.data.get('active')
            assert db.get(FireFrame,labels[-1]['frame_id']).label=='smoke'

    @pytest.mark.skipif(os.getenv('GA_FIRE_REVIEW_UPGRADE') != '1',
                        reason='Requires installed detectors, the built desk, Chromium and isolated PostgreSQL')
    @pytest.mark.parametrize('interrupted', [False, True], ids=['prior-model','missing-original'])
    def test_reassess_legacy_model_then_enable_reload_and_rollback(client, account, station, interrupted):
        wid, url, current, _, _ = station
        assert engine().url.host == '127.0.0.1' and re.fullmatch('ga_test_[0-9a-f]{12}', engine().url.database)
        assert worker.watch_once(wid)
        process(wid)
        with Session(engine()) as db, db.begin():
            labels = _seed(db, wid)[:-1]
        path = _endpoint(url, current)
        for item in labels:
            _change(client, path, 'label', **item)
        books = select(FireBook).filter_by(workspace_id=wid)
        if interrupted:
            from generic_agents.fire_review_partition import POLICY
            partition = POLICY
            with Session(engine()) as db:
                photo = db.get(FireFrame, labels[0]['frame_id'])
                path_on_disk = settings().storage_dir / wid / (photo.data['sha'] + '.bin')
            # Exercise storage failure with a test-created image, not an API stub.
            held = path_on_disk.with_suffix('.held')
            assert not held.exists()
            path_on_disk.rename(held)
            try:
                initial = _change(client, path, 'authorize')
                assert initial['learning'] and initial['needs_evaluation'] and not initial['candidate']
                engine().dispose()
                initial = _change(client, path, 'reassess')
                assert initial['needs_evaluation'] and not initial['active'] and '原图' in initial['note']
                with Session(engine()) as db, db.begin():
                    book = db.scalars(books).one()
                    assert book.data['needs_evaluation']
                    # Reopen a pre-upgrade, interrupted authorization without the marker.
                    data = deepcopy(book.data)
                    data.pop('needs_evaluation')
                    data['note'] = '部分原图不可用，请先核对归档资料。'
                    book.data = data
            finally:
                held.rename(path_on_disk)
        else:
            assert _change(client, path, 'authorize')['candidate']['recommended']
            initial = _change(client, path, 'publish')
            assert initial['active'] and not initial['previous']
            with Session(engine()) as db, db.begin():
                book = db.scalars(books).one()
                data = deepcopy(book.data)
                partition = data['active'].pop('partition')
                assert data['candidate'].pop('partition') == partition
                book.data = data
        engine().dispose()

        def browse(phase):
            subprocess.run([sys.executable, __file__, '--serve'],
                           env={**os.environ, 'GA_STORAGE_DIR': str(settings().storage_dir)},
                           input=json.dumps([url, wid, account[:2], path, phase]),
                           text=True, check=True, timeout=120)

        browse('publish')
        engine().dispose()
        with Session(engine()) as db:
            book = db.scalars(books).one()
            assert book.version == initial['version'] + 2
            active = book.data['active']
            assert active['partition'] == partition and active == book.data['candidate']
            assert active['revision'] == initial['version'] + 1
            assert book.data['authorized_by'] == data['authorized_by']
            assert not book.data.get('needs_evaluation')
            assert not book.data.get('history')
        _check_model(wid, active['revision'])
        browse('rollback')
        engine().dispose()
        final = _ok(client.get(path))
        assert final['version'] == initial['version'] + 3 and final['learning']
        assert not final['active'] and not final['previous']
        with Session(engine()) as db:
            book = db.scalars(books).one()
            assert not book.data.get('active') and not book.data.get('history')
            assert book.data['candidate'] == active
            saved = dict(db.execute(select(FireFrame.id, FireFrame.label).filter_by(workspace_id=wid)).all())
            assert all(saved[item['frame_id']] == item['label'] for item in labels)

    @pytest.mark.skipif(os.getenv('GA_FIRE_REVIEW_UPGRADE') != '1',
                        reason='Requires installed detectors, the built desk, Chromium and isolated PostgreSQL')
    def test_suspended_camera_can_stay_on_original_rules_after_storage_recovery(
            client, account, station, monkeypatch):
        from generic_agents.fire_sampling import SpotFrame
        from tests.test_fire_sampling import _trained_with_sample
        wid, path, frame_id, reserve = _trained_with_sample(client, station, monkeypatch)
        assert engine().url.host == '127.0.0.1' and re.fullmatch('ga_test_[0-9a-f]{12}', engine().url.database)
        _change(client, path, 'spot_label', frame_id=frame_id, label='smoke')
        assert _change(client, path, 'publish')['active']
        _change(client, path, 'label', **reserve)
        published = _change(client, path, 'publish')
        assert published['previous']
        with Session(engine()) as db, db.begin():
            sample = db.get(SpotFrame, frame_id)
            image = sample.image
            sample.image = b'broken'
        engine().dispose()
        subprocess.run([sys.executable, __file__, '--serve'],
                       env={**os.environ, 'GA_STORAGE_DIR': str(settings().storage_dir)},
                       input=json.dumps([station[1], wid, account[:2], path, 'suspended']),
                       text=True, check=True, timeout=120)
        engine().dispose()
        with Session(engine()) as db, db.begin():
            db.get(SpotFrame, frame_id).image = image
            book = db.scalars(select(FireBook).filter_by(workspace_id=wid)).one()
            assert book.version == published['version'] + 1
            assert not book.data.get('active') and not book.data.get('history')
        engine().dispose()
        result = _ok(client.get(path))
        assert result['learning'] and not result['active'] and not result['suspended']
        assert result['candidate']['recommended'] and not result['previous']
        _check_model(wid, None)
