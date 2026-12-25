"""Replay pinned real secondary-only pictures on an isolated, unmodified watch."""
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import subprocess
import sys


def _reopen():
    from sqlalchemy.engine import make_url
    db = make_url(os.environ['GA_DATABASE_URL'])
    assert db.host == '127.0.0.1' and re.fullmatch('ga_test_[0-9a-f]{12}',db.database)
    from fastapi.testclient import TestClient
    from generic_agents.api import app
    (user,password,wid),path,identity,label,checksum = json.load(sys.stdin)
    with TestClient(app) as client:
        assert client.post('/api/login',json=dict(username=user,password=password)).is_success
        client.headers.update({'X-Workspace-ID':wid})
        frame, = client.get(path,params={'view':'examined'}).json()['frames']
        assert frame['id']==identity and frame['label']==label and not {'review_cue','region'} & frame.keys()
        photo = client.get(path+'/hint/'+identity)
        assert photo.is_success and sha256(photo.content).hexdigest()==checksum


def _browser():
    from playwright.sync_api import expect,sync_playwright
    url,user,password,identity,box,label,checksum,output = json.load(sys.stdin)
    assert re.fullmatch(r'http://127\.0\.0\.1:\d+/setup/\?.+',url)
    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True)
        page = browser.new_page(viewport=dict(width=807,height=636),locale='zh-CN')
        page.set_default_timeout(12000)
        errors = []
        page.on('pageerror',lambda exc:errors.append(type(exc).__name__))
        page.goto(url)
        page.locator('input[autocomplete=username]').fill(user)
        page.locator('input[type=password]').fill(password)
        page.locator('form button').first.click()
        card = page.locator('.iv-camera').first
        review = card.locator('.ivr-review')
        frame = review.locator('.ivr-frame')
        dialog = frame.locator('dialog[open]')
        button = lambda name,root=page: root.get_by_role('button',name=name,exact=True)

        def displayed(img):
            expect(img).to_be_visible()
            return img.evaluate("""async img => {
                await img.decode();
                const buf = await (await fetch(img.currentSrc)).arrayBuffer();
                return Array.from(new Uint8Array(await crypto.subtle.digest('SHA-256',buf)),
                    n=>n.toString(16).padStart(2,'0')).join('');
            }""")

        if label=='pair':
            button('智能体管理').click()
            button('视频值守').click()
            card.get_by_role('button',name=re.compile('^画面复核与抽查')).click()
            button('多图核对',page).click()
            board = page.get_by_role('dialog',name='多图核对',exact=True)
            cards = board.locator('.ihb-card')
            expect(cards).to_have_count(2)
            assert box[0] and len(box)==2
            for width in (807,390):
                page.set_viewport_size(dict(width=width,height=760))
                assert [displayed(cards.nth(i).locator('.ia-thumb img')) for i in range(2)]==checksum
                expect(board.locator('.ihb-zoom')).to_have_count(0)
                for i,cue in enumerate(box):
                    tile = cards.nth(i)
                    toggle = button('放大疑点',tile)
                    if cue is None:
                        expect(toggle).to_have_count(0)
                        continue
                    expect(toggle).to_have_attribute('aria-pressed','false')
                    toggle.click()
                    expect(button('恢复全图',tile)).to_have_attribute('aria-pressed','true')
                    expect(board.locator('.ihb-zoom')).to_have_count(i+1)
                    overlay = tile.locator('.ia-thumb .ihb-zoom')
                    expect(overlay).to_be_visible()
                    assert overlay.evaluate("""(svg,cue)=>{
                        const image=svg.parentElement.querySelector('img');
                        const [w,h]=[image.naturalWidth,image.naturalHeight];
                        const [l,t,r,b]=cue, v=svg.viewBox.baseVal;
                        const mark=svg.querySelector('rect').getBBox();
                        return image.currentSrc.startsWith('blob:')&&
                            svg.querySelector('image').getAttribute('href')===image.currentSrc&&
                            v.width<w&&v.height<h&&Math.abs(v.width/w-v.height/h)<.0001&&
                            v.x<=l*w&&v.y<=t*h&&v.x+v.width>=r*w&&v.y+v.height>=b*h&&
                            [mark.x-l*w,mark.y-t*h,mark.width-(r-l)*w,mark.height-(b-t)*h]
                               .every(delta=>Math.abs(delta)<.001);
                    }""",cue)
                expect(cards.locator('.ivr-vote')).to_have_count(2)
                expect(cards.locator('.ivr-vote [aria-pressed=true]')).to_have_count(0)
                assert board.evaluate('el=>el.scrollWidth<=el.clientWidth+1')
                page.screenshot(path=output+'-'+str(width)+'.png')
                for i,cue in enumerate(box):
                    if cue:
                        button('恢复全图',cards.nth(i)).click()
                        expect(cards.nth(i).locator('.ihb-zoom')).to_have_count(0)
                    assert displayed(cards.nth(i).locator('.ia-thumb img'))==checksum[i]
            button('放大疑点',cards.first).click()
            cards.first.locator('.ia-thumb').click()
            large = cards.first.locator('dialog[open]')
            assert displayed(large.locator('img'))==checksum[0]
            expect(large.locator('.ivr-cue')).to_have_count(0)
            page.keyboard.press('Escape')
            expect(board).to_be_visible()
            expect(button('恢复全图',cards.first)).to_be_visible()
            with page.expect_response(lambda r:r.request.method=='POST' and r.url.endswith('/review')) as saved:
                button('看不清',cards.first).click()
            decision = saved.value.request.post_data_json
            assert saved.value.ok and decision['label']=='uncertain' and 'region' not in decision
            expect(cards.first.locator('[data-label=uncertain]')).to_be_visible()
            expect(cards.first.locator('.ihb-top button, .ihb-zoom')).to_have_count(0)
            expect(board).to_contain_text('待核对 1 张')
            assert not errors
            browser.close()
            return
        choice = {'smoke':'有烟','clear':'未见烟'}[label]
        for saved in (False,True):
            if saved:
                page.reload()
            button('智能体管理').click()
            button('视频值守').click()
            card.get_by_role('button',name=re.compile('^画面复核与抽查')).click()
            review.get_by_role('button',name=re.compile('^补查线索')).click()
            button('已核对 1' if saved else '待核对 1',review).click()
            button('放大查看补查画面',frame).click()
            img = dialog.locator('img')
            assert displayed(img)==checksum
            expect(dialog.locator('.ivr-cue')).to_have_count(0)
            if saved:
                expect(button(choice,dialog)).to_have_attribute('aria-pressed','true')
                expect(dialog.locator('.ivr-locate')).to_have_count(0)
                break
            dialog.locator('.ivr-locate').click()
            cue = dialog.locator('.ivr-cue')
            expect(cue).to_be_in_viewport(ratio=.98)
            image,mark = img.bounding_box(),cue.bounding_box()
            for i,(axis,dim) in enumerate((('x','width'),('y','height'))):
                assert abs(mark[axis]-image[axis]-box[i]*image[dim])<3
                assert abs(mark[axis]+mark[dim]-image[axis]-box[i+2]*image[dim])<3
            page.screenshot(path=output)
            with page.expect_response(lambda r:r.request.method=='POST' and r.url.endswith('/review')) as answer:
                button(choice,dialog).click()
            body = answer.value.request.post_data_json
            assert answer.value.ok and body['action']=='hint_label' and body['frame_id']==identity
            assert body['label']==label and 'region' not in body
            expect(button('已核对 1',review)).to_be_visible()
        assert not errors
        browser.close()


if __name__=='__main__':
    _reopen() if sys.argv[1:]==['--reopen'] else _browser()
else:
    import pytest
    from sqlalchemy import select
    from sqlalchemy.orm import Session
    from generic_agents.config import settings
    from generic_agents.db import engine
    from generic_agents.fire_review import FireBook, FireFrame
    from generic_agents.fire_watch_focus import compact
    from generic_agents.models import now
    from generic_agents.smoke_sequence import _box, _unit
    from scripts.fire_stream_gaps import iou
    from tests.test_fire_dispatch_browser import isolated
    from tests.test_fire_hint_browser import _workbench
    from tests.test_fire_hint_priority import _raise_blocked
    from tests.test_fire_review import _endpoint
    from tests.test_industry_video import _station,process,worker
    from tests.test_setup_trial import _ok

    def cases():
        catalog = os.getenv('GA_FIRE_SECONDARY_CATALOG')
        if not catalog or not os.getenv('GA_FIRE_SECONDARY_PIN') or not os.getenv('GA_PLAYWRIGHT_PYTHON'):
            return [pytest.param(None,marks=pytest.mark.skip(reason='Requires pinned secondary replay and Chromium'))]
        isolated()
        raw = Path(catalog).read_bytes()
        assert sha256(raw).hexdigest()==os.environ['GA_FIRE_SECONDARY_PIN']
        rows = json.loads(raw)
        assert {r['label'] for r in rows}=={'smoke','clear'} and len({r['sha'] for r in rows})==len(rows)
        return [pytest.param(r,id=('selected' if r['selected'] else 'other')+'-'+r['label']+'-'+str(i))
                for i,r in enumerate(rows)]

    @pytest.mark.parametrize('case',cases())
    def test_original_secondary_review(client,account,monkeypatch,tmp_path,case):
        isolated()
        assert type(case['selected']) is bool and _unit(case['primary']) and case['primary']<.2
        assert _unit(case['secondary']) and case['secondary']>=.5 and compact(case['box'])
        refs,label = case['refs'],case['label']
        assert isinstance(refs,list) and all(_box(v) for v in refs)
        if label=='smoke':
            assert any(iou(case['box'],v)>=.5 for v in refs)
        else:
            assert not refs
        path = Path(case['file'])
        assert path.is_absolute() and path.resolve()==path and path.stat().st_size<=32_000_000
        raw = path.read_bytes()
        assert sha256(raw).hexdigest()==case['sha']

        def capture(gateway,channel,permit,seconds):
            permit()
            return [(now(),raw)]

        monkeypatch.setattr(worker,'capture',capture)
        monkeypatch.setattr(worker,'_blocked',_raise_blocked)
        for active in _station(client,account):
            wid,url,current,change,_ = active
            assert worker.watch_once(wid)
            process(wid)
            engine().dispose()
            row = current()
            assert not row['issue'] and not row['latest']['alarm'] and row['pending_hints']==1
            endpoint = _endpoint(url,current)
            pending, = _ok(client.get(endpoint+'?view=hints'))['frames']
            identity = pending['id']
            assert pending['label'] is None and 'region' not in pending
            assert pending['review_cue']==pytest.approx(case['box'],abs=1e-5)
            link = endpoint+'/hint/'+identity
            assert client.get(link).content==raw and current.staff.get(link).status_code==403
            assert _ok(client.get(url+'/alerts'))['total']==0
            with _workbench(active,monkeypatch) as desk:
                payload = [desk,*account[:2],identity,pending['review_cue'],label,case['sha'],str(tmp_path/'focus.png')]
                subprocess.run([os.environ['GA_PLAYWRIGHT_PYTHON'],__file__],input=json.dumps(payload),
                               text=True,check=True,timeout=60)
            engine().dispose()
            with Session(engine()) as db:
                f = db.get(FireFrame,identity)
                assert f.workspace_id==wid and f.task_id is None and f.data['sha']==case['sha']
                assert f.label==label and not f.data['learned'] and 'region' not in f.data
                features = f.data['features']
                assert features['smoke_probability']==pytest.approx(case['primary'],abs=1e-5)
                assert features['secondary_score']==pytest.approx(case['secondary'],abs=1e-5)
                assert features['secondary_box']==f.data['focus']['box']==pending['review_cue']
                book = db.scalars(select(FireBook).filter_by(workspace_id=wid,scope=f.scope)).one()
                assert not book.data.get('candidate') and not book.data.get('active')
            subprocess.run([sys.executable,'-m','tests.test_fire_secondary_browser','--reopen'],
                           input=json.dumps([account,endpoint,identity,label,case['sha']]),
                           env={**os.environ,'GA_STORAGE_DIR':str(settings().storage_dir)},
                           text=True,check=True,timeout=45)
            assert not current()['pending_hints'] and _ok(client.get(url+'/alerts'))['total']==0
            _ok(change('stop'))
            assert client.get(link).status_code in (403,404,409)

    @pytest.mark.skipif(not os.getenv('GA_FIRE_SECONDARY_PAIR'),reason='Needs two actual camera exposures')
    @pytest.mark.parametrize('codec',['original','gateway'])
    def test_first_visible_photo_after_a_weak_hint(client,account,monkeypatch,tmp_path,codec):
        """Preserve the original order and 60-second interval on the polling path."""
        import time
        isolated()
        raw = Path(os.environ['GA_FIRE_SECONDARY_PAIR']).read_bytes()
        assert sha256(raw).hexdigest()==os.environ['GA_FIRE_SECONDARY_PAIR_SHA']
        pair = json.loads(raw)
        earlier,current_frame = pair['pictures']
        assert earlier['time']==-60 and current_frame['time']==0
        assert any(iou(pair['box'],v)>=.5 for v in pair['refs'])
        queue = []
        for item in (earlier,current_frame):
            body = Path(item['file']).read_bytes()
            assert sha256(body).hexdigest()==item['sha']
            if codec=='gateway':
                from io import BytesIO
                from types import SimpleNamespace
                from PIL import Image
                from generic_agents.instance_live_video_runner import picture
                with Image.open(BytesIO(body)) as im:
                    body = picture(SimpleNamespace(width=im.width,height=im.height,
                                                   to_image=lambda:im.convert('RGB')))
            queue.append(body)

        original,visible = queue
        def capture(gateway,channel,permit,seconds):
            permit()
            stamps.append(now())
            return [(stamps[-1],queue.pop(0))]

        stamps = []
        monkeypatch.setattr(worker,'capture',capture)
        monkeypatch.setattr(worker,'_blocked',_raise_blocked)
        for active in _station(client,account):
            wid,url,current,change,_ = active
            assert worker.watch_once(wid)
            first = current()['latest']
            assert first.get('signal') and not first['alarm']
            process(wid)
            endpoint = _endpoint(url,current)
            prior, = _ok(client.get(endpoint+'?view=hints'))['frames']
            assert client.get(endpoint+'/hint/'+prior['id']).content==original
            with Session(engine()) as db:
                watch = db.scalars(select(worker.Watch).filter_by(workspace_id=wid)).one()
                previous = watch.data['sent']
                assert previous['signal']==first['signal'] and previous['isolated_hint']
            time.sleep(max(0,60-(now()-stamps[0]).total_seconds()))
            assert worker.watch_once(wid)
            latest = current()['latest']
            assert 59.9 <= (stamps[1]-stamps[0]).total_seconds() < 63
            assert not latest['alarm'] and latest.get('signal'), (bool(prior.get('review_cue')),latest['reason'])
            process(wid)
            engine().dispose()
            pending = _ok(client.get(endpoint+'?view=hints'))['frames']
            assert len(pending)==2 and any(f['id']==prior['id'] for f in pending)
            saved, = [v for v in pending if v['id']!=prior['id']]
            if codec=='original':
                assert saved['review_cue']==pytest.approx(pair['box'],abs=1e-5)
            assert any(iou(saved['review_cue'],v)>=.5 for v in pair['refs'])
            assert client.get(endpoint+'/hint/'+saved['id']).content==visible
            with Session(engine()) as db:
                watch = db.scalars(select(worker.Watch).filter_by(workspace_id=wid)).one()
                assert watch.data['sent']==previous
                assert watch.data['review_photo']['signal']==latest['signal']
            assert _ok(client.get(url+'/alerts'))['total']==0
            _ok(change('stop'))


    @pytest.mark.skipif(not os.getenv('GA_FIRE_SECONDARY_RTSP'),reason='Requires private JPEGs and local RTSP')
    def test_two_positions_over_loopback(client,account,monkeypatch,tmp_path):
        """Two known stills held on a private RTSP source. Exercise delivery, not event timing."""
        from contextlib import ExitStack
        from io import BytesIO
        import time
        from PIL import Image,ImageChops,ImageStat
        from tests.test_fire_rtsp_duty import connect,gateway
        isolated()
        payload = Path(os.environ['GA_FIRE_SECONDARY_PAIR']).read_bytes()
        assert sha256(payload).hexdigest()==os.environ['GA_FIRE_SECONDARY_PAIR_SHA']
        pair = json.loads(payload)
        args = [os.environ['GA_FIRE_ENCODER'],'-nostdin','-loglevel','error']
        for i,item in enumerate(pair['pictures']):
            photo = Path(item['file']).read_bytes()
            assert sha256(photo).hexdigest()==item['sha']
            f = tmp_path/f'{i}.jpg'
            f.write_bytes(photo)
            args.extend(['-loop','1','-framerate','10','-t',('35' if i==0 else '55'),'-i',str(f)])
        video = tmp_path/'pair.mp4'
        subprocess.run(args+['-filter_complex','[0:v][1:v]concat=n=2:v=1:a=0','-c:v','libx264',
            '-pix_fmt','yuv444p','-g','5','-threads','3','-crf','12','-preset','veryfast',str(video)],
            timeout=60,check=True)
        monkeypatch.setattr(worker,'_blocked',_raise_blocked)
        for active in _station(client,account):
            wid,url,current,change,_ = active
            _ok(change('stop'))
            with ExitStack() as stack:
                api,rtsp,names,pubs = gateway(stack,[video],tmp_path,passthrough=True,repeat=False)
                monkeypatch.setattr(settings(),'media_allowed_origins',api+','+rtsp)
                monkeypatch.setenv('GA_MEDIA_ALLOWED_ORIGINS',api+','+rtsp)
                subject = current()['subject']
                channel = connect(client,url,[subject],names,api,rtsp)[subject]
                _ok(change('stop'))
                row = current()
                choice, = [c for c in row['channels'] if c['id']==channel]
                proof = {k:row[k] for k in ('grant_id','grant_version','version')}
                _ok(client.put(url+'/video-watch',json=dict(proof,action='start',channel_id=channel,
                       monitoring_consent=choice['monitoring_consent'])))
                start = time.monotonic()
                sent = []
                for i in range(2):
                    if i:
                        time.sleep(max(0,start+60-time.monotonic()))
                    assert pubs[0].poll() is None and worker.watch_once(wid)
                    latest = current()['latest']
                    print('poll',i,latest['category'],latest['count'],round(latest['score'],4),
                          bool(latest.get('signal')),flush=True)
                    assert not latest['alarm'] and latest.get('signal') and latest['count']==5
                    sent.append(latest['signal'])
                    process(wid)
                    engine().dispose()
                path = _endpoint(url,current)
                frames = _ok(client.get(path+'?view=hints'))['frames']
                assert len(frames)==2 and len(set(sent))==2
                assert any(iou(frames[0].get('review_cue'),r)>=.5 for r in pair['refs'])
                digests = []
                for i,item in enumerate(reversed(frames)):
                    photo = client.get(path+'/hint/'+item['id']).content
                    digests.insert(0,sha256(photo).hexdigest())
                    with Image.open(BytesIO(photo)) as im, Image.open(tmp_path/f'{i}.jpg') as raw:
                        a,b = (p.convert('L').resize((96,54)) for p in (im,raw))
                        assert ImageStat.Stat(ImageChops.difference(a,b)).rms[0]<7
                assert not _ok(client.get(url+'/alerts'))['total']
                with _workbench(active,monkeypatch) as desk:
                    args = [desk,*account[:2],None,[f.get('review_cue') for f in frames],
                            'pair',digests,str(tmp_path/'board')]
                    subprocess.run([os.environ['GA_PLAYWRIGHT_PYTHON'],__file__],
                                   input=json.dumps(args),text=True,check=True,timeout=50)
                engine().dispose()
                pending = _ok(client.get(path+'?view=hints'))['frames']
                assert [f['id'] for f in pending]==[frames[1]['id']]
                checked = _ok(client.get(path+'?view=examined'))['frames']
                assert [f['id'] for f in checked]==[frames[0]['id']]
                assert checked[0]['label']=='uncertain' and not checked[0].get('region')
                assert not checked[0].get('review_cue') and not _ok(client.get(url+'/alerts'))['total']
                _ok(change('stop'))
                assert all(client.get(path+'/hint/'+f['id']).status_code in (403,404,409) for f in frames)
