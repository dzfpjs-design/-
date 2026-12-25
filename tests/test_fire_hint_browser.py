"""Check original photos through the watch worker, database and built workbench."""
from datetime import datetime, timedelta
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import threading
import time


def _browser():
    from playwright.sync_api import expect, sync_playwright

    url, user, password, digests, reason, destination, secondary_box, batch_size, verify_label, interval = json.load(sys.stdin)
    count = len(digests)
    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True)
        page = browser.new_page(viewport=dict(width=807, height=636),
                                locale='zh-CN', timezone_id='Asia/Shanghai')
        page.set_default_timeout(12000)
        errors = []
        page.on('pageerror', lambda exc: errors.append(type(exc).__name__))

        def button(name, root=page):
            return root.get_by_role('button', name=name, exact=True)

        def check_image(image, digest):
            # Read the displayed blob itself, not another request to the API.
            expect(image).to_be_visible()
            actual = image.evaluate("""async img => {
                await img.decode();
                const data = await (await fetch(img.currentSrc)).arrayBuffer();
                const hash = await crypto.subtle.digest('SHA-256', data);
                return Array.from(new Uint8Array(hash), n => n.toString(16).padStart(2,'0')).join('');
            }""")
            assert actual == digest

        def inspect_focus(result):
            opener = button('放大查看值守画面', result)
            dialog = result.locator('dialog[open]')
            image = dialog.locator('img')
            mark = dialog.locator('.iv-focus-box')
            left, top, right, bottom = secondary_box

            def check_view(zoomed):
                check_image(image, digests[0])
                expect(mark).to_be_visible()
                expect(mark).to_be_in_viewport(ratio=.98)
                expect(button('恢复全图' if zoomed else '放大疑点', dialog)).to_be_in_viewport()
                expect(button('隐藏标记', dialog)).to_be_in_viewport()
                expect(button('关闭大图', dialog)).to_be_in_viewport()
                assert dialog.evaluate("""el => {
                    const r = el.getBoundingClientRect();
                    return r.left >= 0 && r.top >= 0 && r.right <= innerWidth && r.bottom <= innerHeight
                        && el.scrollHeight <= el.clientHeight + 1 && el.scrollWidth <= el.clientWidth + 1;
                }""")
                # Project the detector's original XYXY coordinates through the actual zoom.
                view, rect = image.bounding_box(), mark.bounding_box()
                for axis, size, low, high in [('x', 'width', left, right), ('y', 'height', top, bottom)]:
                    assert abs(rect[axis] - (view[axis]+view[size]*low)) < 3
                    assert abs(rect[axis]+rect[size] - (view[axis]+view[size]*high)) < 3
                return view['width']

            opener.click()
            width = check_view(False)
            page.screenshot(path=str(Path(destination)/'hint-focus-full.png'))
            button('放大疑点', dialog).click()
            assert check_view(True) > width * 1.25
            page.screenshot(path=str(Path(destination)/'hint-focus-zoom.png'))
            button('恢复全图', dialog).click()
            assert abs(check_view(False)-width) < 1
            button('放大疑点', dialog).click()
            button('隐藏标记', dialog).click()
            expect(button('显示标记', dialog)).to_be_visible()
            expect(mark).to_be_hidden()
            check_image(image, digests[0])
            # Closing while both zoomed and hidden must reset both states.
            button('关闭大图', dialog).click()
            expect(dialog).to_have_count(0)
            opener.click()
            assert abs(check_view(False)-width) < 1
            button('关闭大图', dialog).click()
            expect(dialog).to_have_count(0)

        page.goto(url)
        page.locator('input[autocomplete=username]').fill(user)
        page.locator('input[type=password]').fill(password)
        page.locator('form button').first.click()
        button('智能体管理').wait_for()
        if count > 1:
            page.reload()
        button('智能体管理').click()
        button('视频值守').click()
        card = page.locator('.iv-camera').first
        if sys.argv[1:] == ['--stream']:
            card.get_by_role('button',name=re.compile('^画面复核与抽查')).click()
            review = card.locator('.ivr-review')
            review.get_by_role('button',name=re.compile('^补查线索')).click()
            button('有烟 1',review).click()
            result = review.locator('[aria-label="复查结果"]')
            disconnect = True
            def interrupt(route):
                nonlocal disconnect
                if route.request.method == 'PUT' and disconnect:
                    disconnect = False
                    route.abort()
                else:
                    route.continue_()
            page.route('**/video-watch',interrupt)
            button('复查当前画面',review).click()
            expect(result).to_have_attribute('data-state','failed')
            page.unroute('**/video-watch',interrupt)
            with page.expect_response(lambda r:r.request.method=='PUT' and r.url.endswith('/video-watch')) as reply:
                button('重试复查',result).click()
            assert reply.value.ok and reply.value.request.post_data_json['action']=='check'
            expect(result).to_have_attribute('data-state','pending')
            expect(button('复查已安排',card)).to_be_disabled()
            (Path(destination)/'waiting').touch()
            expect(result).to_have_attribute('data-state','ready',timeout=18000)
            expect(card.get_by_role('button',name=re.compile(r'^\d+ 秒后可复查$'))).to_be_disabled()
            expect(button('复查已安排',card)).to_have_count(0)
            button('查看复查画面',result).click()
            check_image(result.locator('.ia-thumb img'), digests[0])
            page.screenshot(path=str(Path(destination)/'recheck.png'))
            button('放大查看复查原图',result).click()
            check_image(result.locator('dialog[open] img'), digests[0])
            button('关闭大图',result).click()
            button('收起复查画面',result).click()
            page.reload()
            button('智能体管理').click()
            button('视频值守').click()
            button('查看复查画面',result).click()
            check_image(result.locator('.ia-thumb img'), digests[0])
            page.route(re.compile(r'/video-watch(?:\?.*)?$'), lambda r:r.fulfill(status=403,json={'detail':'权限已变更'}))
            button('刷新状态', page.locator('.iv-watch')).click()
            expect(page.locator('.iv-watch')).to_contain_text('值守权限或机位已变化')
            expect(card).to_have_count(0)
            expect(page.locator('.iv-watch img')).to_have_count(0)
            assert not errors
            browser.close()
            return
        latest = card.locator('.iv-result')
        expect(latest.locator('strong')).to_contain_text('疑点')
        expect(latest).to_contain_text(reason)
        expect(latest).to_contain_text(f'{batch_size} 帧')
        expect(latest).not_to_contain_text(re.compile('未达告警线|已派单|已安排补查|上次留图|上次报警'))
        expect(latest.locator('.iv-alarm')).to_have_count(0)
        check_image(latest.locator('.ia-thumb img'), digests[0])
        opener = card.get_by_role('button', name=re.compile('^画面复核与抽查'))
        expect(opener).to_contain_text(f'待核对 {count} 张')
        card.screenshot(path=str(Path(destination)/f'hint-{count}-card.png'))
        if secondary_box is not None and not interval:
            inspect_focus(latest)
        opener.click()
        review = card.locator('.ivr-review')
        expect(button(f'待核对 {count}', review)).to_have_attribute('aria-pressed', 'true')
        expect(review.get_by_role('button', name=re.compile('^补查线索'))).to_have_attribute(
            'aria-pressed', 'true')
        frame = review.locator('.ivr-frame')
        if interval:
            expect(frame).to_contain_text(f'画面右侧 · {round(interval/1000)} 秒前同一位置也有疑点')
        if secondary_box and count==2:
            view = frame.get_by_role('dialog', name='前后画面对比')
            # Withhold one image once. A partial pair must not be displayed.
            page.route('**/review/hint/*',lambda route:route.abort(),times=1)
            button('前后对比',frame).click()
            expect(button('重新读取',view)).to_be_visible()
            expect(view.locator('img')).to_have_count(0)
            button('重新读取',view).click()
            pictures = view.locator('img')
            for i in range(2):
                check_image(pictures.nth(i),digests[1-i])
            expect(view.locator('.iv-focus-box')).to_have_count(2)
            assert view.evaluate('d=>d.scrollHeight<=d.clientHeight+1 && d.scrollWidth<=d.clientWidth+1')
            assert view.locator('time').nth(0).get_attribute('datetime') < view.locator('time').nth(1).get_attribute('datetime')
            page.screenshot(path=str(Path(destination)/'comparison.png'))
            button('放大疑点',view).click()
            for i in range(2):
                expect(view.locator('.iv-focus-box').nth(i)).to_be_in_viewport(ratio=.98)
            page.screenshot(path=str(Path(destination)/'comparison-focus.png'))
            button('隐藏标记',view).click()
            expect(view.locator('.iv-focus-box')).to_have_count(0)
            button('关闭对比',view).click()
            expect(view).to_have_count(0)
            expect(button('待核对 2',review)).to_be_visible()
        else:
            expect(button('前后对比',frame)).to_have_count(0)
        for index, digest in enumerate(digests[:1] if verify_label else digests):
            if index:
                previous = frame.locator('time').get_attribute('datetime')
                button('下一张', review).click()
                expect(frame.locator('time')).not_to_have_attribute('datetime', previous)
            check_image(frame.locator('.ia-thumb img'), digest)
            button('放大查看补查画面', frame).click()
            dialog = frame.locator('dialog[open]')
            check_image(dialog.locator('img'), digest)
            if verify_label:
                expect(dialog.locator('.ivr-cue')).to_have_count(0)
                button('放大疑点', dialog).click(timeout=3000)
                mark = dialog.locator('.ivr-cue')
                expect(mark).to_be_in_viewport(ratio=.98)
                image, rect = dialog.locator('img').bounding_box(), mark.bounding_box()
                for axis, dim, start, end in (('x','width',0,2),('y','height',1,3)):
                    assert abs(rect[axis] - image[axis] - secondary_box[start]*image[dim]) < 3
                    assert abs(rect[axis]+rect[dim] - image[axis] - secondary_box[end]*image[dim]) < 3
                page.screenshot(path=str(Path(destination)/'review-focus.png'))
                button('标记烟羽', dialog).click()
                expect(mark).to_have_count(0)
                expect(button('保存为有烟',dialog)).to_be_disabled()
                button('取消', dialog).click()
                with page.expect_response(lambda r: r.request.method=='POST' and r.url.endswith('/review')) as save:
                    button('有烟', dialog).click()
                assert save.value.ok
                body = save.value.request.post_data_json
                assert body['action']=='hint_label' and body['label']=='smoke' and 'region' not in body
                expect(review).to_contain_text('已记录未报警的烟雾画面')
                page.reload()
                button('智能体管理').click()
                button('视频值守').click()
                opener.click()
                review.get_by_role('button', name=re.compile('^补查线索')).click()
                if interval:
                    button('待核对 1', review).click()
                    check_image(frame.locator('.ia-thumb img'), digests[1])
                    expect(button('前后对比',frame)).to_have_count(0)
                button('有烟 1', review).click()
                expect(button('前后对比',frame)).to_have_count(0)
                button('放大查看补查画面', frame).click()
                expect(button('放大疑点', dialog)).to_have_count(0)
                expect(button('有烟', dialog)).to_have_attribute('aria-pressed', 'true')
                check_image(dialog.locator('img'), digest)
            if not index and count > 1:
                page.screenshot(path=str(Path(destination)/'hint-latest-open.png'))
            button('关闭大图', dialog).click()
            expect(dialog).to_have_count(0)
        assert not errors
        browser.close()


if __name__ == '__main__':
    _browser()
else:
    from contextlib import contextmanager
    import pytest
    import uvicorn
    from generic_agents.api import app
    from generic_agents.config import settings
    from generic_agents.models import now
    from tests.test_fire_continuous_watch import picture
    from tests.test_fire_hint_priority import _prediction, _raise_blocked
    from tests.test_industry_video import engine, process, station, worker, _station  # noqa: F401
    from tests.test_setup_trial import _ok

    @pytest.mark.skipif(not os.getenv('GA_PLAYWRIGHT_PYTHON'), reason='Needs browser and built workbench')
    def test_weak_then_stronger_hint_survive_relogin(client, station, account, monkeypatch, tmp_path):  # noqa: F811
        weak, quiet, stronger = (picture(color)[0][1] for color in ('gold', 'gray', 'blue'))
        predictions = {
            weak: _prediction(smoke_probability=.12, secondary_score=.82),
            quiet: _prediction(smoke_probability=.18, secondary_score=.10, category='insufficient'),
            stronger: _prediction(category='persistent', follow_up=True, support_count=2,
                                  follow_up_box=_prediction()['box'], reason='同一位置多次出现疑点，请核对画面。'),
        }
        monkeypatch.setattr(worker, '_blocked', _raise_blocked)
        monkeypatch.setattr(worker, 'infer', lambda batch, *a: [dict(predictions[b]) for _, b in batch])
        _check(client, station, account, monkeypatch, tmp_path,
               [((weak, quiet), 'weak'), ((stronger,), 'persistent')])

    @pytest.mark.skipif(not (os.getenv('GA_FIRE_AWF') and os.getenv('GA_PLAYWRIGHT_PYTHON')),
                        reason='Needs the original ALERTWildfire archive and browser')
    def test_original_adjacent_photos_keep_secondary_detection(client, account, monkeypatch, tmp_path):
        # Two consecutive archive photos 28 seconds apart, grouped for one controlled poll.
        # Keep the actual dual detector and its ordinary thresholds.
        pair = [
            ('246eb6e3d1038e1d3740c0120cc85fb1e778accf3c0a5f5df46584810e74b26e',
             'bfffeec2b976338abf0e3c263baf3ebaf2aaa8d430535c6bb1675031238c4f48'),
            ('ebf436b8da895c09c8a284091103bedac2607511a0621bdd24630d10881501a1',
             '3da249483b2de0b003d157eba2334dc1ec7d4db6b71e23f7581f87900dfe4774'),
            ('b4c89e933e94c197eec9b94b601a32a01f4a54a1c830b323fbdad17d48f6a4ed',
             '24e959c34d89814c2db29c9cb903ea6f2cc6c7fda3be760b1633be42db37fe5b'),
            ('026e12b2a5409c8e47bc58eea8016addd79fe8aec357bd44a101a4c2d8866fcf',
             'e0e5e842f76cb8e980e276801930f46c4092de2a9dcbd44f23a1d6073e95379b'),
        ]
        batch = [(Path(os.environ['GA_FIRE_AWF'])/'objects'/(key+'.jpg')).read_bytes() for key,_ in pair]
        assert [sha256(photo).hexdigest() for photo in batch] == [digest for _,digest in pair]
        monkeypatch.setattr(worker, '_blocked', _raise_blocked)
        for active in _station(client,account):
            _check(client, active, account, monkeypatch, tmp_path,
                   [(batch[:2], 'weak'), (batch[2:], 'weak')], check_focus=True)
            from tests.test_fire_review import _endpoint, _change
            _,url,current,change,_ = active
            path=_endpoint(url,current)
            latest,prior=_ok(client.get(path+'?view=hints'))['frames']
            assert latest['comparison']['id']==prior['id'] and 'comparison' not in prior
            assert 'region' not in latest and 'region' not in prior
            link=path+'/hint/'+prior['id']
            assert current.staff.get(link).status_code==403
            _change(client,path,'hint_label',frame_id=prior['id'],label='uncertain')
            engine().dispose()
            only,=_ok(client.get(path+'?view=hints'))['frames']
            assert only['id']==latest['id'] and 'comparison' not in only and only['label'] is None
            assert 'region' not in only
            _ok(change('stop'))
            assert client.get(link).status_code in (403,404,409)

    @pytest.mark.skipif(not (os.getenv('GA_FIRE_AIM_ROOT') and os.getenv('GA_PLAYWRIGHT_PYTHON')),
                        reason='Private original, released smoke models and browser')
    def test_review_small_auxiliary_photo(client, account, monkeypatch, tmp_path):
        from tests.test_fire_review import _endpoint
        # Median short side of the held-out correctly located auxiliary-only
        # examples with primary below .20. No inference or location stub.
        digest = 'ecdebc45ba9107cd07aac7c453b07fe4401fcbf5e6b7373250ce15608d694232'
        raw = (Path(os.environ['GA_FIRE_AIM_ROOT'])/'匿名烟框-1218/images'/(digest+'.jpg')).read_bytes()
        assert sha256(raw).hexdigest() == digest
        monkeypatch.setattr(worker, '_blocked', _raise_blocked)
        for active in _station(client,account):
            _check(client, active, account, monkeypatch, tmp_path, [((raw,), 'weak')],
                   check_focus=True, verify_label=True)
            _,url,current,change,_ = active
            path = _endpoint(url,current)
            engine().dispose()
            done, = _ok(client.get(path+'?view=confirmed'))['frames']
            assert done['label']=='smoke' and not {'review_cue','region','comparison'} & done.keys()
            link = path+'/hint/'+done['id']
            assert sha256(client.get(link).content).hexdigest() == digest
            _reopen_review(account, path, done['id'], None, digest)
            assert current.staff.get(link).status_code == 403
            assert _ok(client.get(url+'/alerts'))['total'] == 0
            _ok(change('stop'))
            assert client.get(link).status_code in (403,404,409)

    def _reopen_review(account, path, identity, box, digest):
        subprocess.run([sys.executable, '-m', 'tests.test_fire_review_cue_browser', '--reopen'],
                       env={**os.environ, 'GA_STORAGE_DIR':str(settings().storage_dir)},
                       input=json.dumps([account, path, identity, box, digest]), text=True, check=True, timeout=35)

    @contextmanager
    def _workbench(active, monkeypatch):
        wid, url, current, _, _ = active
        server = uvicorn.Server(uvicorn.Config(app, host='127.0.0.1', port=0, log_level='warning',
                                               lifespan='off', access_log=False))
        thread = threading.Thread(target=server.run, daemon=True)
        thread.start()
        try:
            for _ in range(120):
                if server.started:
                    break
                time.sleep(.05)
            assert server.started
            site = 'http://127.0.0.1:'+str(server.servers[0].sockets[0].getsockname()[1])
            monkeypatch.setattr(settings(), 'allowed_origins', site)
            yield f"{site}/setup/?view=industry&instance={url.split('/')[-1]}&workspace={wid}"
        finally:
            server.should_exit = True
            thread.join(5)

    def _check(client, active, account, monkeypatch, tmp_path, polls, *, check_focus=False, verify_label=False):
        wid, url, current, _, _ = active
        with _workbench(active, monkeypatch) as desk:
            digests = []
            for batch, expected in polls:
                if digests:
                    # Wait for normal polling: a manual check bypasses cooldown.
                    delay = (datetime.fromisoformat(current()['due']) - now()).total_seconds()
                    assert delay <= 11
                    time.sleep(max(0., delay)+.02)
                # Exercise a second poll with two later original frames. Controlled capture
                # timestamps test photo selection and persistence only, never time-to-detection.
                second_pair = check_focus and bool(digests)
                def capture(*args):
                    if verify_label:
                        args[2]()
                    if second_pair:
                        end = now()
                        return [(end-timedelta(seconds=2.5),batch[0]), (end,batch[1])]
                    return [(now(), photo) for photo in batch]
                monkeypatch.setattr(worker, 'capture',capture)
                assert worker.watch_once(wid)
                process(wid)
                engine().dispose()
                digests.insert(0, sha256(batch[-1 if second_pair else 0]).hexdigest())
                row = current()
                latest = row['latest']
                assert not latest['alarm'] and latest['category'] == expected
                assert row['frame']['signal'] == latest['signal'] and row['pending_hints'] == len(digests)
                assert _ok(client.get(url+'/alerts'))['total'] == 0
                secondary_box = None
                if check_focus:
                    from sqlalchemy import select
                    from sqlalchemy.orm import Session
                    from generic_agents.fire_review import FireFrame
                    with Session(engine()) as db:
                        original = db.scalars(select(FireFrame).filter_by(
                            workspace_id=wid, signal=latest['signal'])).one()
                        assert original.data['sha'] == digests[0]
                        secondary_box = original.data['features']['secondary_box']
                        assert secondary_box and len(secondary_box) == 4
                        if verify_label:
                            assert original.data['features']['smoke_probability'] < .20
                            assert original.data['features']['secondary_score'] >= .50
                            assert original.data['focus']['box'] == secondary_box
                            from tests.test_fire_review import _endpoint
                            _reopen_review(account, _endpoint(url,current), original.id, secondary_box, digests[0])
                payload = [desk, account[0], account[1], digests, latest['reason'], str(tmp_path),
                           secondary_box, len(batch), verify_label, None]
                subprocess.run([os.environ['GA_PLAYWRIGHT_PYTHON'], __file__],
                               text=True, input=json.dumps(payload), check=True, timeout=60)
            assert current()['pending_hints'] == (0 if verify_label else len(polls))

    def _timed_photos():
        """Validate original capture times and the exact archived JPEGs, never replay scores."""
        from scripts.fire_timed_review import MANIFEST, checked, sample_times
        root = Path(os.environ['GA_FIRE_TEMPORAL'])
        archive = root/'FIRESENSE'
        entry, = (e for e in json.loads(checked(archive/'manifest.json', MANIFEST))
                  if e['file'] == 'pos/testpos05.821.avi')
        checked(archive/entry['file'], entry['sha256'])
        pts = json.loads(checked(archive/entry['pts_file'], entry['pts_sha256']))
        times = dict(sample_times(pts, entry['time_base']))
        checksum = '023f3f2bd92642725626c53d4ca515a032cd7439106dca11fbff6eac1189eef0'
        records = json.loads(checked(root/'跨批复核二'/(entry['sha256']+'.json'), checksum))
        images = root/'网关逐帧复核/pos05/source'
        photos = {}
        for row in records['rows']:
            n = row['frame']
            if 14 <= n <= 34:
                assert times[n] == row['at']
                photos[n] = checked(images/f'{n:06d}.jpg', row['sha'])
        from fractions import Fraction
        ledger = json.loads(checked(images/'result.json',
                           '872e98c11f49ff05065da1c7fe6ab349c18753b1e10d490bc1e26c20608c758d'))
        assert ledger['key']==entry['sha256']
        for n in (29,31,33,35):
            row = ledger['rows'][n]
            assert row['frame']==n and row['pts']==pts[n]
            times[n] = float((pts[n]-pts[0])*Fraction(entry['time_base']))
            photos[n] = checked(images/f'{n:06d}.jpg',row['jpeg'])
        return times, photos

    @pytest.mark.skipif(not all(os.getenv(k) for k in ('GA_FIRE_TEMPORAL','GA_PLAYWRIGHT_PYTHON',
                                                       'GA_SMOKE_PYTHON')),
                        reason='Needs private recording, browser, models and built workbench')
    @pytest.mark.parametrize('reopened',[((30,),(32,),(34,)),((29,31,33),(35,))],ids=['single','batch'])
    def test_timed_smoke_comparison_and_decision(client, account, monkeypatch, tmp_path, reopened):
        """Isolated replay at the recording cadence. Only replace the camera transport."""
        from generic_agents.fire_media_clock import Capture
        from tests.test_fire_continuous_watch import start
        from tests.test_fire_review import _endpoint
        times, photos = _timed_photos()
        groups = [(14,16,18), (20,22,24,26,28)]

        def stream(gateway, channel, duration, validate, submit):
            origin, begin = now(), time.monotonic()
            for group in groups:
                batch = Capture()
                for n in group:
                    delta = times[n]-times[14]
                    time.sleep(max(0, begin+delta-time.monotonic()))
                    validate()
                    batch.append((origin+timedelta(seconds=delta), photos[n]))
                    batch.media.append((round(times[n]*1e6), n+1))
                submit(batch)

        monkeypatch.setattr(worker, 'read_segment', stream)
        monkeypatch.setattr(worker, '_blocked', _raise_blocked)
        for active in _station(client,account):
            wid, current, change = start(client,active)
            url = active[1]
            path = _endpoint(url,current)
            assert worker.watch_once(wid)
            for _ in groups:
                process(wid)
            engine().dispose()
            row = current()
            assert not row['issue'] and not row['latest']['alarm'] and row['pending_hints']==2
            assert _ok(client.get(url+'/alerts'))['total']==0
            item, prior = _ok(client.get(path+'?view=hints'))['frames']
            assert datetime.fromisoformat(item['earlier'])==datetime.fromisoformat(prior['at'])
            assert item['interval_ms']==2985
            digests = []
            links = []
            for n,frame in ((28,item),(14,prior)):
                link = path+'/hint/'+frame['id']
                assert client.get(link).content == photos[n]
                assert current.staff.get(link).status_code==403
                digests.append(sha256(photos[n]).hexdigest())
                links.append(link)
            assert item['comparison']==dict(at=prior['at'],id=prior['id'],
                                            box=prior['review_cue'],current=item['area'])
            assert item['review_cue']==item['area']
            with _workbench(active,monkeypatch) as desk:
                payload = [desk, account[0], account[1], digests, row['latest']['reason'],
                           str(tmp_path), item['area'], len(groups[-1]), True, item['interval_ms']]
                subprocess.run([os.environ['GA_PLAYWRIGHT_PYTHON'], __file__],
                               text=True, input=json.dumps(payload), check=True, timeout=60)
            engine().dispose()
            _reopen_review(account, path, item['id'], None, digests[0])
            assert current()['pending_hints']==1
            # On the next authorised read the operator can request a new
            # image while the decoder is already open, without another lease.
            answer = photos[reopened[-1][-1]]
            def recheck(gateway, channel, duration, validate, submit):
                assert current()['streaming']
                with _workbench(active,monkeypatch) as desk:
                    payload = [desk, account[0], account[1], [sha256(answer).hexdigest()],
                               None, str(tmp_path), None, None, False, None]
                    with subprocess.Popen([os.environ['GA_PLAYWRIGHT_PYTHON'], __file__, '--stream'],
                                          stdin=subprocess.PIPE,text=True) as browser:
                        try:
                            browser.stdin.write(json.dumps(payload))
                            browser.stdin.close()
                            for _ in range(180):
                                assert browser.poll() is None
                                if (tmp_path/'waiting').is_file():
                                    break
                                time.sleep(.1)
                            assert current()['requested']
                            # A reopened fixed camera must match its previous view before
                            # the operator receives a photograph. Keep the source cadence.
                            start_at = time.monotonic()
                            requested = current()['recheck']['at']
                            for group in reopened:
                                part = Capture()
                                for n in group:
                                    delay = times[n]-times[reopened[0][0]]
                                    time.sleep(max(0,start_at+delay-time.monotonic()))
                                    validate()
                                    part.append((validate.stamp(), photos[n]))
                                    part.media.append((round(times[n]*1e6),n+1))
                                submit(part)
                                if group!=reopened[-1]:
                                    waiting = current()['recheck']
                                    assert waiting['state']=='pending',waiting.get('reason')
                                    assert waiting['at']==requested and not waiting.get('signal')
                            status = current()['recheck']
                            assert status['state']=='ready',status.get('reason')
                            assert browser.wait(timeout=30)==0
                        finally:
                            if browser.poll() is None:
                                browser.kill()
            monkeypatch.setattr(worker,'read_segment',recheck)
            assert worker.watch_once(wid)
            process(wid)
            engine().dispose()
            result = current()['recheck']
            links.append(url+'/video-watch/'+row['grant_id']+'/frame/'+result['signal'])
            assert client.get(links[-1]).content == answer
            assert current.staff.get(links[-1]).status_code==403
            assert current()['pending_hints']==1
            assert _ok(client.get(url+'/alerts'))['total']==0
            _ok(change('stop'))
            for link in links:
                assert client.get(link).status_code in (403,404,409)
