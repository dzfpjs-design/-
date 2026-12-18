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
        if phase == 'publish':
            assert data['needs_evaluation'] and data['learning']
            assert not data['active'] and not data['candidate'] and not data['previous']
            expect(button('重新评估')).to_be_enabled()
            expect(button('启用补查方案')).to_have_count(0)
            assert save('重新评估') == 'reassess'
            expect(button('启用补查方案')).to_be_enabled()
            expect(button('重新评估')).to_have_count(0)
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
    def test_reassess_legacy_model_then_enable_reload_and_rollback(client, account, station):
        wid, url, current, _, _ = station
        assert engine().url.host == '127.0.0.1' and re.fullmatch('ga_test_[0-9a-f]{12}', engine().url.database)
        assert worker.watch_once(wid)
        process(wid)
        with Session(engine()) as db, db.begin():
            labels = _seed(db, wid)[:-1]
        path = _endpoint(url, current)
        for item in labels:
            _change(client, path, 'label', **item)
        assert _change(client, path, 'authorize')['candidate']['recommended']
        initial = _change(client, path, 'publish')
        assert initial['active'] and not initial['previous']

        books = select(FireBook).filter_by(workspace_id=wid)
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
            assert active['revision'] > data['active']['revision']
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
