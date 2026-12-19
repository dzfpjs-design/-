"""One real published H.264 feed on loopback and a forced reader loss after frame one."""
import json
from pathlib import Path
import sys


def inspect_camera():
    from playwright.sync_api import expect, sync_playwright
    desk,login,password,output,digest,late = json.load(sys.stdin)
    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        page = browser.new_page(viewport={'width':390 if late else 1100,'height':860},has_touch=late,locale='zh-CN')
        page.set_default_timeout(16000)
        errors = []
        page.on('pageerror',lambda e:errors.append(type(e).__name__))
        page.goto(desk)
        page.locator('input[autocomplete=username]').fill(login)
        page.locator('input[type=password]').fill(password)
        page.locator('form button').first.click()
        for name in ('智能体管理','视频值守'):
            page.get_by_role('button',name=name,exact=True).click()
        card = page.locator('.iv-camera').first
        expect(card).to_contain_text('取图中断，已识别收到的画面')
        expect(card).to_contain_text('疑似烟雾')
        expect(card.locator('.iv-ok')).to_have_count(0)
        expect(card).to_contain_text('画面未更新' if late else '等候重试')
        if late:
            expect(card).not_to_contain_text('后重试')
            expect(card).to_contain_text('上次结果')
            expect(card).to_contain_text('请立即复查')
            expect(card).to_contain_text('上次报警画面')
        image = card.locator('.ia-thumb img')
        expect(image).to_be_visible()
        assert image.evaluate("""async img=>{
            await img.decode();
            const bytes = await (await fetch(img.currentSrc)).arrayBuffer();
            const key = await crypto.subtle.digest('SHA-256', bytes);
            return Array.from(new Uint8Array(key),v=>v.toString(16).padStart(2,'0')).join('');
        }""")==digest
        card.scroll_into_view_if_needed()
        assert card.evaluate('x=>x.scrollWidth<=x.clientWidth+1')
        page.screenshot(path=str(Path(output)/('late.png' if late else 'interrupted.png')))
        assert not errors
        # Use the saved alarm image for manual inspection away from the reported position.
        image.click()
        popup = card.locator('dialog[open]')
        viewport = popup.locator('.iv-focus')
        expect(viewport).to_have_attribute('data-scale','1')
        expect(popup.locator('.iv-focus-box')).to_have_count(1)
        popup.get_by_role('button',name='隐藏标记').click()
        expect(popup.locator('.iv-focus-box')).to_have_count(0)
        expect(popup.locator('.iv-watch-caption')).to_contain_text('上次报警画面' if late else '值守画面')
        assert popup.locator('img').get_attribute('src') == image.get_attribute('src')
        def button(name):
            return popup.get_by_role('button',name=name,exact=True)
        def point(x,y):
            bounds = viewport.bounding_box()
            return bounds['x']+x*bounds['width'],bounds['y']+y*bounds['height']
        expect(button('关闭大图')).to_be_in_viewport(ratio=.99)
        expect(viewport).to_be_in_viewport(ratio=.99)
        assert popup.evaluate('el=>el.scrollWidth<=el.clientWidth+1 && el.scrollHeight<=el.clientHeight+1')
        if late:
            page.touchscreen.tap(*point(.6,.5))
        else:
            page.mouse.click(*point(.6,.5))
        expect(viewport).to_have_attribute('data-scale','2')
        scaled = viewport.locator('img')
        before = scaled.bounding_box()
        x,y = point(.5,.5)
        a,b = point(.7,.5)
        if late:
            session = page.context.new_cdp_session(page)
            for op,points in [('Start',[dict(x=x,y=y)]),('Move',[dict(x=a,y=b)]),('End',[])]:
                session.send('Input.dispatchTouchEvent',dict(type='touch'+op,touchPoints=points))
            session.detach()
        else:
            page.mouse.move(x,y)
            page.mouse.down()
            page.mouse.move(a,b,steps=5)
            page.mouse.up()
        page.wait_for_function('([img,x])=>img.getBoundingClientRect().left>x+8',
                               arg=[scaled.element_handle(),before['x']])
        button('放大画面').click()
        button('放大画面').click()
        expect(button('放大画面')).to_be_disabled()
        expect(viewport).to_have_attribute('data-scale','8')
        button('缩小画面').click()
        expect(viewport).to_have_attribute('data-scale','4')
        viewport.focus()
        last = scaled.bounding_box()['x']
        page.keyboard.press('ArrowRight')
        page.wait_for_function('([img,x])=>img.getBoundingClientRect().left!==x',arg=[scaled.element_handle(),last])
        page.screenshot(path=str(Path(output)/('touch.png' if late else 'zoom.png')))
        button('恢复全图').click()
        expect(viewport).to_have_attribute('data-scale','1')
        expect(button('缩小画面')).to_be_disabled()
        button('放大画面').click()
        button('关闭大图').click()
        image.click()
        expect(viewport).to_have_attribute('data-scale','1')
        button('关闭大图').click()
        expect(popup).to_have_count(0)
        assert not errors
        browser.close()


if __name__=='__main__':
    inspect_camera()
else:
    from contextlib import ExitStack
    from datetime import timedelta
    from hashlib import sha256
    import os
    import subprocess

    import pytest
    from PIL import Image,ImageChops,ImageStat
    from io import BytesIO

    from generic_agents import instance_live_video, industry_video_worker as worker
    from generic_agents.config import settings
    from generic_agents.db import engine
    from tests.test_fire_rtsp_duty import connect, gateway
    from tests.test_fire_hint_browser import _workbench
    from tests.test_industry_video import _station, process
    from tests.test_setup_trial import _ok

    PHOTO = '670a04d0c51f62b8b28eedc45ef8f1ccd1034a04ded49ef6b1977d398f5a027e'

    def check_scene(photo,jpeg):
        # Hash continuity alone cannot detect a corrupted keyframe re-encoded
        # as an apparently valid JPEG. Compare all 16 regions to the source.
        with Image.open(photo) as src, Image.open(BytesIO(jpeg)) as decoded:
            delta = ImageChops.difference(src.convert('RGB').resize((128,96)),
                                          decoded.convert('RGB').resize((128,96)))
        errors = [max(ImageStat.Stat(delta.crop((x,y,x+32,y+24))).mean)
                  for y in range(0,96,24) for x in range(0,128,32)]
        assert max(errors)<10, 'Large local change in the fixed RTSP test scene'
        return max(errors)

    @pytest.mark.skipif(os.getenv('GA_FIRE_POLL_TEST')!='1',reason='Requires isolated PostgreSQL and loopback media tools')
    def test_reader_loss_delivers_authorized_first_picture(client,account,monkeypatch,tmp_path):
        raw = Path(os.environ['GA_FIRE_POLL_PHOTO'])
        assert sha256(raw.read_bytes()).hexdigest()==PHOTO
        video = tmp_path/'smoke.mp4'
        # Repeat an already opened, annotated view. Only measure delivery and authority.
        subprocess.run([os.environ['GA_FIRE_ENCODER'],'-nostdin','-loglevel','error','-loop','1','-i',str(raw),
                        '-t','4','-r','10','-c:v','libx264','-g','5','-pix_fmt','yuv420p','-crf','15',
                        '-threads','3','-preset','veryfast',str(video)],check=True,timeout=32)
        for station in _station(client,account):
            wid,url,current,change,_ = station
            _ok(change('stop'))
            with ExitStack() as stack:
                api,rtsp,names,pubs = gateway(stack,[video],tmp_path)
                monkeypatch.setattr(settings(),'media_allowed_origins',api+','+rtsp)
                monkeypatch.setenv('GA_MEDIA_ALLOWED_ORIGINS',api+','+rtsp)
                subject = current()['subject']
                channel = connect(client,url,[subject],names,api,rtsp)[subject]
                _ok(change('stop'))
                row = current()
                choice, = [c for c in row['channels'] if c['id']==channel]
                body = {key:row[key] for key in ('grant_id','version','grant_version')}
                _ok(client.put(url+'/video-watch',json=dict(body,action='start',channel_id=channel,
                        monitoring_consent=choice['monitoring_consent'])))
                collected = []
                original = instance_live_video._read_frame
                def first(proc,end):
                    jpeg = original(proc,end)
                    collected.append(jpeg)
                    proc.kill()
                    return jpeg
                with monkeypatch.context() as patch:
                    patch.setattr(instance_live_video,'_read_frame',first)
                    assert worker.watch_once(wid)
                assert len(collected)==1 and pubs[0].poll() is None
                error = check_scene(raw,collected[0])
                (tmp_path/'scene-error.txt').write_text(str(error))
                engine().dispose()
                fired = current()
                assert fired['current'] and fired['issue'] and fired['latest']['incomplete']
                assert fired['latest']['alarm'] and not fired['continuous'] and fired['latest']['count']==1
                signal = fired['frame']['signal']
                photo = url+'/video-watch/'+fired['grant_id']+'/frame/'+signal
                assert client.get(photo).content==collected[0]
                process(wid)
                task, = _ok(client.get(url+'/tasks'))['items']
                detail = _ok(client.get(url+'/tasks/'+task['id']))
                assert any(r.get('frame')==signal for r in detail['incident_evidence']['items'])
                digest = sha256(collected[0]).hexdigest()
                with _workbench(station,monkeypatch) as desk:
                    clock = worker.media_monitor.clock
                    for delayed in (False,True):
                        with monkeypatch.context() as patch:
                            if delayed:
                                patch.setattr(worker.media_monitor,'clock',lambda db:clock(db)+timedelta(seconds=90))
                            args = [desk,account[0],account[1],str(tmp_path),digest,delayed]
                            subprocess.run([os.environ['GA_PLAYWRIGHT_PYTHON'],__file__],
                                input=json.dumps(args),text=True,check=True,timeout=55)
                _ok(change('check'))
                assert worker.watch_once(wid)
                engine().dispose()
                restored = current()
                assert not restored['issue'] and restored['latest']['count']==5 and not restored['overdue']
                assert len(_ok(client.get(url+'/tasks'))['items'])==1
                _ok(change('stop'))
                assert client.get(photo).status_code==404
