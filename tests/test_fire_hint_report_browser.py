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

        def mark_smoke(frame, action, box):
            click('放大查看补查画面', frame)
            dialog = frame.locator('dialog[open]')
            click(action, dialog)
            canvas = dialog.locator('.ivr-canvas[data-editing="true"]')
            expect(canvas).to_be_visible()
            view = canvas.bounding_box()
            x, y, w, h = (view[k] for k in ('x', 'y', 'width', 'height'))
            page.mouse.move(x + w * box[0], y + h * box[1])
            page.mouse.down()
            page.mouse.move(x + w * box[2], y + h * box[3], steps=6)
            page.mouse.up()
            expect(canvas.locator('.ivr-region')).to_be_visible()
            with page.expect_response(lambda r: '/review' in r.url and r.request.method == 'POST') as result:
                click('保存为有烟', dialog)
            assert result.value.ok
            region = result.value.request.post_data_json['region']
            assert len(region) == 4 and all(abs(actual - target) < .02 for actual, target in zip(region, box))
            return region

        def check_box(image, mark, region):
            if region is None:
                expect(mark).to_have_count(0)
                return
            expect(mark).to_be_visible()
            # Compare to the painted pixels, excluding the thumbnail's letterbox.
            x, y, w, h = image.evaluate("""img=>{
                const r=img.getBoundingClientRect();
                const scale=Math.min(r.width/img.naturalWidth,r.height/img.naturalHeight);
                const w=img.naturalWidth*scale,h=img.naturalHeight*scale;
                return [r.x+(r.width-w)/2,r.y+(r.height-h)/2,w,h];
            }""")
            left, top, right, bottom = region
            # SVG strokes straddle the selected edge. Use the centreline of
            # the rendered rectangle, independent of stroke width and scaling.
            bounds = mark.evaluate("""el => {
                if (!(el instanceof SVGGraphicsElement)) return el.getBoundingClientRect().toJSON();
                const box=el.getBBox(), m=el.getScreenCTM();
                const a=new DOMPoint(box.x,box.y).matrixTransform(m);
                const b=new DOMPoint(box.x+box.width,box.y+box.height).matrixTransform(m);
                return {x:a.x,y:a.y,width:b.x-a.x,height:b.y-a.y};
            }""")
            expected = dict(x=x+w*left, y=y+h*top, width=w*(right-left), height=h*(bottom-top))
            assert all(abs(bounds[k] - v) < 1 for k, v in expected.items()), (bounds, expected)

        page.goto(url)
        page.locator('input[autocomplete=username]').fill(username)
        page.locator('input[type=password]').fill(password)
        page.locator('form button').first.click()
        review = open_queue()
        frame = review.locator('.ivr-frame')
        if sys.argv[1:] == ['--multiple']:
            def is_report(req):
                return req.method == 'POST' and req.url.endswith('/report')

            sent = []
            page.on('request', lambda req: sent.append(req) if is_report(req) else None)

            def submit(button, root):
                with page.expect_response(lambda r: is_report(r.request)) as result:
                    click(button, root)
                assert result.value.ok
                return result.value.json()['task_id']

            def reopen():
                page.goto(url)
                queue = open_queue()
                click('补查线索', queue)
                click('有烟 1', queue)
                current = queue.locator('.ivr-frame')
                expect(current.get_by_role('button', name='查看警情', exact=True)).to_be_visible()
                return current

            first = mark_smoke(frame, '标记烟羽', (.09, .14, .32, .45))
            saved = review.locator('.ivr-recent-hint')
            click('上报烟情', saved)
            check_box(saved.locator('.ia-thumb img'), saved.locator('.ia-thumb-regions rect'), first)
            original = submit('确认上报', saved)
            expect(saved.get_by_role('button', name='查看警情')).to_be_visible()
            frame = reopen()
            expect(frame.get_by_role('button', name='另报新烟点')).to_have_count(0)
            second = mark_smoke(frame, '修改位置', (.68, .6, .92, .88))
            click('另报新烟点', frame)
            expect(frame.locator('.ivr-report-confirm')).to_contain_text('另建警情')
            check_box(frame.locator('.ia-thumb img'), frame.locator('.ia-thumb-regions rect'), second)
            expect(frame.get_by_role('button', name='查看警情')).to_be_enabled()
            click('取消', frame)
            assert len(sent) == 1
            page.set_viewport_size(dict(width=390, height=844))
            click('另报新烟点', frame)
            snapshot('another-point', frame)
            additional = submit('确认另报', frame)
            assert original != additional
            expect(frame.get_by_role('button', name='左上方烟点')).to_be_visible()
            expect(frame.get_by_role('button', name='另报新烟点')).to_have_count(0)
            snapshot('two-points', frame)

            for button, identity, region, name in [('查看警情', additional, second, 'current'),
                                                    ('左上方烟点', original, first, 'earlier')]:
                frame = reopen()
                click(button, frame)
                expect(page).to_have_url(re.compile(r'[?&]task=' + re.escape(identity) + r'(&|$)'))
                report = page.locator('.ia-incident-evidence details').filter(
                    has=page.locator('summary', has_text='人工上报')).locator('.ia-report')
                expect(report).to_have_count(1)
                check_image(report.locator('.ia-thumb img'))
                check_box(report.locator('.ia-thumb img'), report.locator('.ia-thumb-regions rect'), region)
                click('放大查看上报原图', report)
                dialog = report.locator('dialog[open]')
                check_image(dialog.locator('img'))
                check_box(dialog.locator('img'), dialog.locator('.ia-smoke-box'), region)
                snapshot(name+'-point', dialog)
                click('关闭大图', report)
            assert len(sent) == 2 and not errors
            chrome.close()
            return
        if sys.argv[1:] == ['--sensor']:
            expect(frame.locator('.ivr-related')).to_have_count(0)
            click('有烟',frame)
            saved = review.locator('.ivr-recent-hint')
            click('上报烟情',saved)
            confirm = saved.get_by_role('button',name='确认上报')
            expect(confirm).to_be_enabled()
            expect(saved.locator('.ivr-satellite')).to_have_count(0)
            check_image(saved.locator('.ia-thumb img'))
            (Path(folder)/'opened').touch()
            alarm = saved.locator('.ivr-related > div[data-level="alert"]')
            expect(alarm).to_contain_text('烟感',timeout=12000)
            expect(confirm).to_be_enabled()
            snapshot('sensor-arrived', saved)
            # A failed re-read hides stale sensor evidence, never submits a report.
            page.route('**/hint/*/context',lambda route:route.fulfill(status=503,body=''),times=1)
            expect(alarm).to_have_count(0,timeout=9000)
            expect(confirm).to_be_enabled()
            expect(alarm).to_contain_text('烟感',timeout=18000)
            (Path(folder)/'recovered').touch()
            expect(alarm).to_have_count(0,timeout=9000)
            expect(confirm).to_be_enabled()
            click('取消',saved)
            click('收起画面复核',review)
            expect(saved).to_have_count(0)
            expect(review.get_by_role('button',name=re.compile('^画面复核与抽查'))).to_be_visible()
            requests = []
            page.on('request',lambda req:requests.append(req.method) if req.url.endswith('/context') else None)
            page.wait_for_timeout(2600)
            assert not requests and not errors
            # A response whose remaining camera lifetime elapsed in transit must
            # never briefly re-enable manual reporting, even after reopening.
            def slow_context(route):
                import time
                reply = route.fetch()
                body = reply.json()
                assert body['active'] and body['confirmation']
                body['expires_in'] = .15
                time.sleep(.35)
                route.fulfill(response=reply,json=body)
            page.route('**/hint/*/context',slow_context,times=1)
            page.evaluate("""() => {
                window.seenReport = false;
                new MutationObserver(()=>{
                  if([...document.querySelectorAll('.ivr-context button')].some(b=>b.textContent==='上报烟情'))
                    window.seenReport = true;
                }).observe(document.body,{childList:true,subtree:true});
            }""")
            review.get_by_role('button',name=re.compile('^画面复核与抽查')).click()
            click('补查线索',review)
            click('有烟 1',review)
            expect(review.locator('.ivr-context')).to_contain_text('已留档')
            assert not page.evaluate("window.seenReport") and not errors
            chrome.close()
            return
        if sys.argv[1:] and sys.argv[1] in ('--satellite','--revised'):
            wait = frame.locator('.ivr-satellite')
            expect(wait).to_contain_text('下一次尝试接收卫星影像')
            expect(frame.locator('.ivr-related')).to_have_count(0)
            check_image(frame.locator('.ia-thumb img'))
            snapshot('next-scan',frame)
            click('有烟',frame)
            page.set_viewport_size(dict(width=390,height=844))
            saved = review.locator('.ivr-recent-hint')
            click('上报烟情',saved)
            expect(saved.locator('.ivr-satellite')).to_have_count(1)
            snapshot('next-confirm',saved)
            (Path(folder)/'waiting').touch()
            expect(saved.locator('.ivr-related')).to_contain_text('卫星',timeout=35000)
            expect(saved.locator('.ivr-satellite')).to_have_count(0)
            if sys.argv[1]=='--revised':
                expect(saved.get_by_role('button',name='确认上报')).to_have_count(0)
                expect(saved.get_by_role('button',name='上报烟情')).to_be_enabled()
                assert not errors
                chrome.close()
                return
            expect(saved.get_by_role('button',name='确认上报')).to_be_enabled()
            check_image(saved.locator('.ia-thumb img'))
            snapshot('received',saved)
            click('取消',saved)
            page.reload()
            review = open_queue()
            click('补查线索',review)
            click('有烟 1',review)
            expect(review.locator('.ivr-related')).to_contain_text('卫星')
            assert not errors
            chrome.close()
            return
        if sys.argv[1:] == ['--fog']:
            weather = frame.locator('.ivr-related > div')
            expect(weather).to_have_count(1)
            expect(weather).to_have_attribute('data-level','watch')
            expect(weather).to_contain_text('能见度 80 米')
            expect(weather).to_contain_text('风速 7.2 米/秒，相对湿度 97%')
            check_image(frame.locator('.ia-thumb img'))
            snapshot('fog',frame)
            page.set_viewport_size(dict(width=390,height=844))
            snapshot('fog-mobile',frame)
            click('看不清',frame)
            expect(review.get_by_role('button',name='已核对 1',exact=True)).to_be_visible()
            page.reload()
            review = open_queue()
            click('补查线索',review)
            click('已核对 1',review)
            expect(review.locator('.ivr-related')).to_contain_text('能见度 80 米')
            check_image(review.locator('.ivr-frame .ia-thumb img'))
            expect(review.get_by_role('button',name='上报烟情')).to_have_count(0)
            assert not errors
            chrome.close()
            return
        if sys.argv[1:] == ['--hpwren']:
            expect(frame.locator('.ivr-related > div')).to_have_count(1)
            expect(frame.locator('.ivr-related')).to_contain_text('风速 1.4 米/秒，相对湿度 14.8%')
        else:
            expect(frame.locator('.ivr-related > div')).to_have_count(3)
        expect(review.get_by_role('button', name='上报烟情')).to_have_count(0)
        check_image(frame.locator('.ia-thumb img'))
        snapshot('before', frame)
        region = None
        if sys.argv[1:] in (['--marked'], ['--cordoba']):
            # SAINetset's source rectangle, converted from centre and extent.
            box = (.66553, .35254, .68772, .37655) if sys.argv[1:] == ['--cordoba'] else (.09, .14, .32, .45)
            region = mark_smoke(frame, '标记烟羽', box)
        else:
            click('有烟', frame)
        saved = review.locator('.ivr-recent-hint')
        click('上报烟情', saved)
        click('取消', saved)
        page.set_viewport_size(dict(width=390, height=844))
        click('上报烟情', saved)
        check_image(saved.locator('.ia-thumb img'))
        check_box(saved.locator('.ia-thumb img'), saved.locator('.ia-thumb-regions rect'), region)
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

        def verify_report(name):
            thumb = report.locator('.ia-thumb img')
            check_image(thumb)
            check_box(thumb, report.locator('.ia-thumb-regions rect'), region)
            if region:
                expect(report.locator('.ia-photo-zone')).to_contain_text('上报时位置')
            report.evaluate("el=>el.scrollIntoView({block:'center', behavior:'instant'})")
            snapshot(name, report)
            click('放大查看上报原图', report)
            dialog = report.locator('dialog[open]')
            original = dialog.locator('img')
            check_image(original)
            mark = dialog.locator('.ia-smoke-box')
            check_box(original, mark, region)
            if region:
                assert mark.evaluate("el=>getComputedStyle(el).borderTopStyle") == 'solid'
                snapshot(name+'-photo', dialog)
                click('上报时位置', dialog)
                click('恢复全图', dialog)
                click('隐藏标记', dialog)
                expect(mark).to_have_count(0)
                click('显示标记', dialog)
                check_box(original, mark, region)
            else:
                expect(dialog.locator('.ia-smoke-legend')).to_have_count(0)
            click('关闭大图', report)

        expect(report.locator('.ia-incident-conflict')).to_have_count(0)
        verify_report('incident')
        if sys.argv[1:] == ['--marked']:
            # Later review edits must never move the location the reporter submitted.
            for change in ('move', 'correct'):
                page.goto(url)
                review = open_queue()
                click('补查线索', review)
                click('有烟 1', review)
                frame = review.locator('.ivr-frame')
                if change == 'move':
                    mark_smoke(frame, '修改位置', (.68, .6, .92, .88))
                    warning = '烟羽标记已变更'
                else:
                    click('未见烟', frame)
                    expect(review.get_by_role('button', name='有烟 0', exact=True)).to_be_visible()
                    click('已核对 1', review)
                    warning = '有烟判断已更正'
                click('查看警情', review)
                expect(report.locator('.ia-incident-conflict')).to_contain_text(warning)
                verify_report('incident-'+change)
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

    @pytest.mark.skipif(not os.getenv('GA_PLAYWRIGHT_PYTHON'), reason='Requires the built workbench')
    def test_report_keeps_original_selection_after_review_edits(client, station, account, monkeypatch, tmp_path):
        _exercise(client, station, account, monkeypatch, tmp_path, marked=True)

    @pytest.mark.skipif(not os.getenv('GA_PLAYWRIGHT_PYTHON'), reason='Requires the built workbench')
    def test_separate_smoke_reports_from_one_frame(client, station, account, monkeypatch, tmp_path):
        wid = station[0]
        _shoot(wid, monkeypatch, 13)
        digest = sha256(_media(13)).hexdigest()
        with _workbench(station, monkeypatch) as desk:
            data = [desk, account[0], account[1], digest, str(tmp_path)]
            subprocess.run([os.environ['GA_PLAYWRIGHT_PYTHON'], __file__, '--multiple'],
                           input=json.dumps(data), text=True, check=True, timeout=70)
        engine().dispose()
        with Session(engine()) as db:
            entries = db.scalars(select(IndustryIncident).filter_by(workspace_id=wid)).all()
            assert len(entries) == len({entry.task_id for entry in entries}) == 2
            assert all(len(entry.reports) == 1 and not entry.reports[0]['linked'] for entry in entries)
            hints = [entry.reports[0]['hint'] for entry in entries]
            assert {hint['sha'] for hint in hints} == {digest}
            assert len({hint['frame_id'] for hint in hints}) == 1
            assert sorted(hint['region'][0] < .5 for hint in hints) == [False, True]

    @pytest.mark.skipif(not os.getenv('GA_PLAYWRIGHT_PYTHON'), reason='Requires the built workbench')
    def test_sensor_update_retry_and_revocation_preserve_open_confirmation(client, station, account, monkeypatch, tmp_path):
        import time
        from generic_agents import fire_hint_reporting
        monkeypatch.setattr(fire_hint_reporting,'_CONTEXT_REFRESH_SECONDS',2)
        wid, url, _, _, sensor = station
        _shoot(wid,monkeypatch,13)
        with _workbench(station,monkeypatch) as desk:
            args = [desk,account[0],account[1],sha256(_media(13)).hexdigest(),str(tmp_path)]
            cmd = [os.environ['GA_PLAYWRIGHT_PYTHON'],__file__,'--sensor']
            with subprocess.Popen(cmd,stdin=subprocess.PIPE,text=True) as ui:
                try:
                    ui.stdin.write(json.dumps(args))
                    ui.stdin.close()
                    def wait(name):
                        deadline = time.monotonic()+30
                        while not (tmp_path/name).exists():
                            assert ui.poll() is None and time.monotonic()<deadline
                            time.sleep(.1)
                    wait('opened')
                    _ingest(client,sensor,dict(smoke_concentration=88))
                    wait('recovered')
                    _ok(client.put(url+'/observation-grants',json=dict(sensor,version=1,bound=False)))
                    assert ui.wait(timeout=25)==0
                finally:
                    if ui.poll() is None:
                        ui.kill()
        assert not _ok(client.get(url+'/tasks'))['items']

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
            _exercise(client, active, account, monkeypatch, tmp_path, raw, marked=True)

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

    @pytest.mark.skipif(not all(os.getenv(k) for k in ('GA_FIRE_CUE_PHOTO','GA_PLAYWRIGHT_PYTHON',
                                                       'GA_SMOKE_PYTHON')),reason='Local photo and built workbench')
    @pytest.mark.parametrize('revised',[False,True])
    def test_satellite_arrival_preserves_open_report(client,account,monkeypatch,tmp_path,revised):
        import time
        from tests.test_fire_review_cue_browser import PHOTO_SHA
        from tests.test_fire_satellite_check import register,schedule,arrive
        raw = Path(os.environ['GA_FIRE_CUE_PHOTO']).read_bytes()
        assert sha256(raw).hexdigest()==PHOTO_SHA

        def capture(gateway,channel,validate,seconds):
            validate()
            return [(now(),raw)]
        monkeypatch.setattr(worker,'capture',capture)
        for active in _station(client,account):
            wid,url,current,_,sensor = active
            register(client,url,sensor)
            assert worker.watch_once(wid)
            process(wid)
            assert current()['latest']['category']=='weak'
            with _workbench(active,monkeypatch) as desk:
                schedule(wid,seconds=15)
                cmd = [os.environ['GA_PLAYWRIGHT_PYTHON'],__file__,'--revised' if revised else '--satellite']
                args = [desk,account[0],account[1],PHOTO_SHA,str(tmp_path)]
                with subprocess.Popen(cmd,stdin=subprocess.PIPE,text=True) as ui:
                    try:
                        ui.stdin.write(json.dumps(args))
                        ui.stdin.close()
                        for _ in range(250):
                            if (tmp_path/'waiting').exists() or ui.poll() is not None:
                                break
                            time.sleep(.1)
                        assert (tmp_path/'waiting').exists()
                        if revised:
                            from generic_agents.fire_review import FireFrame
                            from tests.test_fire_review import _endpoint,_change
                            with Session(engine()) as db:
                                frame_id, = db.scalars(select(FireFrame.id).filter_by(workspace_id=wid))
                            for mark in ('uncertain','smoke'):
                                _change(client,_endpoint(url,current),'hint_label',frame_id=frame_id,label=mark)
                        arrive(monkeypatch,wid)
                        assert ui.wait(timeout=50)==0
                    finally:
                        if ui.poll() is None:
                            ui.kill()
            assert not _ok(client.get(url+'/tasks'))['items']

    @pytest.mark.skipif(not os.getenv('GA_FIRE_DWD_ARCHIVE'),reason='Local mountain weather and original camera archive')
    def test_weather_and_actual_fog_photograph_remain_a_review_not_a_fire(client, account, monkeypatch, tmp_path):
        from scripts.fire_mountain_weather import originals,picture_bytes,joins
        from generic_agents.fire_review import FireFrame

        folder = Path(os.environ['GA_FIRE_DWD_ARCHIVE'])
        # Preserve the exact camera / instrument clock match before replaying
        # both in the disposable workspace. This is not a field observation.
        image, = [x for x in originals(folder) if x['camera']=='Schmuecke-SW'
                  and x['utc']=='2026-12-17T16:00:00+00:00']
        assert image['dwd']['WW']['WW']=='130'
        weather, = [r['weather'] for r in joins(folder) if r['digest']==image['sha256']]
        assert weather == dict(wind_m_s=7.2,humidity_pct=97,visibility_m=80)
        raw = picture_bytes(folder,image)
        digest = sha256(raw).hexdigest()
        assert digest == 'ebf29ad057dd569b169634a10c6be12adf8bda3ae5d774f0a3bcdf12b4dd88a9'
        def capture(gateway,channel,validate,seconds):
            validate()
            return [(now(),raw)]
        monkeypatch.setattr(worker,'capture',capture)
        for active in _station(client,account):
            wid,url,current,_,sensor = active
            binding = _context_grant(client,sensor,'wind','sensor','fire_weather','wind_m_s')
            grants = url+'/observation-grants'
            version = _ok(client.put(grants,json=binding))['version']
            _ingest(client,binding,weather,age=0)
            assert worker.watch_once(wid)
            process(wid)
            assert current()['latest']['category']=='weak'
            assert not _ok(client.get(url+'/tasks'))['items']
            with _workbench(active,monkeypatch) as desk:
                args = [desk,account[0],account[1],digest,str(tmp_path)]
                subprocess.run([os.environ['GA_PLAYWRIGHT_PYTHON'],__file__,'--fog'],
                               input=json.dumps(args),text=True,check=True,timeout=55)
            engine().dispose()
            with Session(engine()) as db:
                frame, = db.scalars(select(FireFrame).filter_by(workspace_id=wid))
                assert frame.label=='uncertain'
                ref = url+'/video-watch/'+current()['grant_id']+'/review/hint/'+frame.id+'/context'
            assert _ok(client.get(ref))['related'][0]['level']=='watch'
            _ok(client.put(grants,json=dict(binding,version=version,bound=False)))
            engine().dispose()
            assert not _ok(client.get(ref))['related']
            assert not _ok(client.get(url+'/tasks'))['items']

    def _exercise(client, station, account, monkeypatch, tmp_path, raw=None, facts=None, marked=False):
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
            args = [os.environ['GA_PLAYWRIGHT_PYTHON'], __file__]
            if facts:
                args.append('--hpwren')
            elif marked:
                args.append('--cordoba' if raw else '--marked')
            subprocess.run(args, input=json.dumps(data),
                           text=True, check=True, timeout=70)
        engine().dispose()
        with Session(engine()) as db:
            entry, = db.scalars(select(IndustryIncident).filter_by(workspace_id=wid))
            assert len(entry.reports) == 1 and entry.reports[0]['hint']['sha'] == data[3]
            assert entry.reports[0]['linked'] is (not raw)
            if marked and raw:
                from generic_agents.smoke_sequence import _aligned
                assert _aligned(entry.reports[0]['hint']['region'], (.66553, .35254, .68772, .37655), .5)
