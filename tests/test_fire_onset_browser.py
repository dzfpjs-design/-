"""Opt-in local FIRESENSE replay, real detector and fresh server and browser sessions.

The source, closure and frame labels are controlled tests in a disposable database.
These annotations are not a ground truth set or evidence of response times.
"""
from datetime import timedelta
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
    site,wid,app,user,password,phase,pair=json.load(sys.stdin)
    width=390 if phase in ('resume','confirmed') else 1280
    with sync_playwright() as pw:
        browser=pw.chromium.launch(headless=True)
        page=browser.new_page(viewport=dict(width=width,height=800),locale='zh-CN')
        page.set_default_timeout(9500)
        errors=[]
        page.on('pageerror',lambda error:errors.append(str(error)[:90]))
        def press(label):
            page.get_by_role('button',name=re.compile('^'+label)).first.click()
        def check_photos(expected=pair):
            imgs=page.locator('.ifo-pair img')
            expect(imgs).to_have_count(2)
            page.wait_for_function("()=>[...document.querySelectorAll('.ifo-pair img')].every(i=>i.naturalWidth>0)")
            hashes=imgs.evaluate_all("""images=>Promise.all(images.map(async img=>{
              const array=await (await fetch(img.src)).arrayBuffer()
              const hash=await crypto.subtle.digest('SHA-256',array)
              return Array.from(new Uint8Array(hash)).map(b=>b.toString(16).padStart(2,'0')).join('')
            }))""")
            assert hashes==expected
        page.goto(f'{site}/setup/?view=industry&instance={app}&workspace={wid}')
        page.locator('input[autocomplete=username]').fill(user)
        page.locator('input[type=password]').fill(password)
        if phase in ('receive','takeover'):
            with page.expect_response(lambda r:r.url.endswith('/alerts/shown') and r.ok):
                page.locator('form button').first.click()
            expect(page.locator('.ia-alert-toggle')).to_contain_text('待签收 1')
            fetched=[]
            page.on('request',lambda req:fetched.append(req.url) if '/before/' in req.url else None)
            with page.expect_response(lambda response: response.request.method=='GET' and
                                      '/tasks/' in response.url and '/' not in response.url.rsplit('/tasks/',1)[1]) as detail:
                page.locator('section.ia-inbox button.ia-alert-item').filter(has_text='疑似烟雾').first.click()
            assert detail.value.ok
            evidence=detail.value.json()['incident_evidence']['items']
            signal=next(item for item in evidence if item.get('triggered'))
            assert len((signal.get('before_alarm') or {}).get('frames',[]))==len(pair)-1
            assert not any(signal.get(k) for k in ('supplement','historical','delayed','review_only','picture_issue'))
            compare=page.get_by_role('button',name='对比报警前画面',exact=True).first
            expect(compare).to_be_visible()
            assert not fetched
            page.route('**/before/*',lambda r:r.abort(),times=1)
            compare.click()
            dialog=page.get_by_role('dialog',name='对比报警前画面')
            dialog.get_by_role('button',name='重试加载报警前画面').click()
            check_photos(pair[-2:])
            buttons=dialog.locator('.ifo-rail button[data-index]')
            expect(buttons).to_have_count(len(pair)-1)
            assert len(pair)>2
            assert all(url.endswith('/before/'+str(len(pair)-2)) for url in fetched) and len(fetched)==2
            modes=dialog.get_by_role('group',name='画面对照')
            def switch_duty(label):
                button=modes.get_by_role('button',name=label,exact=True)
                button.click()
                expect(button).to_have_attribute('aria-pressed','true')
            notes=dialog.get_by_role('group',name='报警前画面初判')
            cloud=notes.get_by_role('button',name='疑似云雾')
            if phase=='takeover':
                # New server instance, new authenticated role, same saved comparison.
                expect(cloud).to_have_attribute('aria-pressed','true')
                expect(dialog.locator('.ibf-notes')).to_contain_text('同事已初判')
                notes.get_by_role('button',name='撤销初判').click()
                expect(dialog.locator('.ibf-notes')).to_contain_text('已撤销初判')
            expect(cloud).to_be_enabled()
            dialog.get_by_role('button',name='4×',exact=True).click()
            switch_duty('报警前')
            ports=dialog.locator('.ifo-port')
            expect(ports.last).to_be_hidden()
            before=ports.first.bounding_box()
            transform=ports.first.locator('img').evaluate('i=>i.style.transform')
            urls=dialog.locator('.ifo-pair img').evaluate_all("imgs=>imgs.map(i=>i.src)")
            switch_duty('报警时')
            expect(ports.first).to_be_hidden()
            assert ports.last.bounding_box()==before
            assert ports.last.locator('img').evaluate('i=>i.style.transform')==transform
            assert urls==dialog.locator('.ifo-pair img').evaluate_all("imgs=>imgs.map(i=>i.src)")
            expect(cloud).to_be_disabled()
            assert len(fetched)==2
            buttons.first.click()
            expect(modes.get_by_role('button',name='报警前')).to_have_attribute('aria-pressed','true')
            check_photos([pair[0],pair[-1]])
            expect(buttons.first).to_have_attribute('aria-pressed','true')
            expect(dialog.get_by_role('button',name='4×',exact=True)).to_have_attribute('aria-pressed','true')
            dialog.get_by_role('button',name='看最近一张').click()
            check_photos(pair[-2:])
            dialog.get_by_role('button',name='全图',exact=True).click()
            switch_duty('双图')
            # The server commits, then the connection drops before the response arrives.
            writes=[]
            def lose_note(route):
                assert route.request.method=='POST'
                reply=route.fetch()
                assert reply.ok
                writes.append(reply.json()['version'])
                route.abort()
            page.route('**/before-notes',lose_note,times=1)
            cloud.click()
            expect(dialog.get_by_role('alert')).to_contain_text('保存结果待确认')
            page.keyboard.press('Escape')
            expect(dialog.get_by_role('button',name='稍后核对')).to_be_visible()
            expect(buttons.first).to_be_disabled()
            with page.expect_response(lambda r:r.url.endswith('/before-notes') and r.ok) as recovered:
                dialog.get_by_role('button',name='重试保存').click()
            expected_revision = 1 if phase=='receive' else 3
            assert writes==[expected_revision] and recovered.value.json()['version']==expected_revision
            expect(cloud).to_have_attribute('aria-pressed','true')
            expect(buttons.last).to_contain_text('疑似云雾')
            expect(buttons.first).not_to_contain_text('疑似云雾')
            for w,h in [(1280,800),(807,636),(390,730),(360,640)]:
                page.set_viewport_size(dict(width=w,height=h))
                assert dialog.evaluate("el=>el.scrollWidth<=el.clientWidth+1")
                assert dialog.evaluate("el=>el.scrollHeight<=el.clientHeight+1")
                if folder:=os.getenv('GA_FIRE_ONSET_SCREENSHOTS'):
                    page.screenshot(path=str(Path(folder)/f'before-{w}.png'))
            dialog.get_by_role('button',name='关闭',exact=True).click()
            expect(dialog).to_have_count(0)
            expect(page.locator('.ia-alert-toggle')).to_contain_text('待签收 1')
            page.reload()
            compare.click()
            check_photos(pair[-2:])
            expect(cloud).to_have_attribute('aria-pressed','true')
            if phase=='takeover':
                terrain=notes.get_by_role('button',name='固定地物')
                terrain.click()
                expect(terrain).to_have_attribute('aria-pressed','true')
                notes.get_by_role('button',name='撤销初判').click()
                expect(terrain).to_have_attribute('aria-pressed','false')
                expect(dialog.locator('.ibf-notes')).to_contain_text('已撤销初判')
            expect(page.locator('.ia-alert-toggle')).to_contain_text('待签收 1')
            page.keyboard.press('Escape')
            expect(dialog).to_have_count(0)
            assert not errors
            browser.close()
            return
        page.locator('form button').first.click()
        page.get_by_role('button',name='智能体管理',exact=True).wait_for()
        if phase!='mark':
            page.reload()
        press('智能体管理')
        press('视频值守')
        camera=page.locator('.iv-camera')
        if phase=='configure':
            press('停止值守')
            press('确认停止')
            camera.locator('select').select_option(index=1)
            box=camera.locator('.iv-prior:not(.iv-duty-before) input')
            share=camera.locator('.iv-duty-before input')
            expect(share).to_have_count(0)
            expect(box).to_have_count(0)
            for attempt in range(2):
                camera.locator('input[value=continuous]').check()
                expect(box).not_to_be_checked()
                expect(share).to_have_count(0)
                box.check()
                expect(share).not_to_be_checked()
                share.check()
                if not attempt:
                    camera.locator('input[value=poll]').check()
                    expect(box).to_have_count(0)
                    expect(share).to_have_count(0)
            press('开启值守')
            expect(camera).to_contain_text('保留 7 天')
            expect(camera).to_contain_text('处置期间，当前负责人和管理员')
            press('确认开启')
            expect(camera.get_by_text('报警前留图 · 可在处置时查看',exact=True)).to_be_visible()
            assert not errors
            browser.close()
            return
        expect(camera.get_by_text('报警前留图 · 可在处置时查看',exact=True)).to_be_visible()
        press('画面复核与抽查')
        if phase in ('mark','correct','confirmed'):
            daily=page.locator('.ivr-daily')
            if phase=='mark':
                page.route('**/review/alarms/daily?*',lambda route:route.abort(),times=1)
            press('按日报警核对')
            if phase=='mark':
                daily.get_by_role('button',name='重试').click()
            row=daily.locator('.ivr-daily-row')
            expect(row).to_contain_text('首报')
            expect(row.locator('time')).to_have_count(2)
            expect(daily).to_contain_text('首报无值班回执 0')
            expected={'mark':'待复核','correct':'有烟','confirmed':'未见烟'}[phase]
            expect(row).to_contain_text(expected)
            original=daily.get_by_label('登记日期').input_value()
            def select_bucket(title):
                daily.get_by_role('button',name=title,exact=True).click()
            if phase=='mark':
                daily.get_by_label('登记日期').fill('2000-01-02')
                expect(daily).to_contain_text('当天没有已归档报警')
                daily.get_by_role('button',name='下个报警日').click()
                expect(row).to_contain_text('待复核')
                expect(daily.get_by_label('登记日期')).to_have_value(original)
                select_bucket('首报无值班回执 0')
                expect(daily).to_contain_text('暂无符合条件的报警')
                select_bucket('待复核 1')
            if phase=='confirmed':
                select_bucket('未见烟 1')
            expect(row).to_be_visible()
            assert daily.evaluate('el=>el.scrollWidth<=el.clientWidth+1')
            if folder:=os.getenv('GA_FIRE_ONSET_SCREENSHOTS'):
                daily.screenshot(path=str(Path(folder)/f'daily-{phase}.png'))
            row.click()
            frame=page.locator('.ivr-frame')
            expect(frame).to_be_visible()
            if phase=='correct':
                frame.locator('.ivr-vote').first.get_by_role('button',name='未见烟',exact=True).click()
                expect(row).to_contain_text('未见烟')
                expect(daily).to_contain_text('未见烟 1')
            else:
                if phase=='confirmed':
                    expect(frame.locator('.ivr-vote').first.get_by_role(
                        'button',name='未见烟',exact=True)).to_have_attribute('aria-pressed','true')
                press('返回按日报警核对')
                expect(row).to_contain_text(expected)
            expect(daily.get_by_label('登记日期')).to_have_value(original)
            if phase!='mark':
                assert not errors
                browser.close()
                return
            press('返回画面复核')
        press('归档事件')
        if phase=='mark':
            page.locator('.ivr-frame .ivr-vote').first.get_by_role('button',name='有烟',exact=True).click()
            expect(page.locator('.ivr-frame')).to_have_count(0)
        else:
            press('已复核')
        onset_requests=[]
        page.on('request',lambda req:onset_requests.append(req.url) if '/onset/' in req.url else None)
        page.locator('.ifo-open').click()
        dlg=page.locator('dialog.ifo-dialog[open]')
        dlg.wait_for()
        delay=dlg.locator('.ifo-delay')

        def check_delay(bounded=True):
            from datetime import datetime
            from math import floor,ceil
            expect(delay).to_be_visible()
            raw=dlg.locator('.ifo-summary time').evaluate_all('els=>els.map(el=>el.dateTime)')
            smoke,_,posted,duty,_=(datetime.fromisoformat(t.replace('Z','+00:00')) for t in raw[-5:])
            seconds=(duty-smoke).total_seconds()
            total=delay.locator('dd').first
            minimum = floor(seconds*10)/10
            if bounded:
                clear = datetime.fromisoformat(raw[-6].replace('Z','+00:00'))
                maximum = ceil((duty-clear).total_seconds()*10)/10
                expect(total).to_contain_text(f'{minimum:g}–{maximum:g} 秒')
            else:
                expect(total).to_contain_text(f'至少 {minimum:g} 秒' if minimum else '上限未知')
            for label,delta in [('收图至登记',posted-smoke),('登记至显示',duty-posted)]:
                elapsed=delay.locator('span',has_text=label).get_attribute('title')
                assert float(elapsed.split()[0])==delta.total_seconds()

        if phase=='expired':
            expect(dlg.locator('.ifo-history')).to_contain_text('原图已到期')
            expect(dlg.locator('.ifo-history')).to_contain_text('仅别处有烟')
            expect(dlg.locator('.ifo-history')).to_contain_text('已标位置')
            expect(dlg.locator('.ifo-history')).to_contain_text('固定地物')
            assert len(onset_requests)==1 and onset_requests[0].endswith('/history')
            expect(delay).to_have_count(0)
            assert dlg.locator('img').count()==0 and dlg.locator('button').count()==1
            assert not errors
            browser.close()
            return
        rail=dlg.locator('.ifo-rail button')
        expect(rail.first).to_be_visible()
        assert 2<=rail.count()<=8
        check_photos()
        last=rail.last
        if phase=='mark':
            dlg.get_by_role('button',name='看最早一张').click()
            expect(rail.first).to_have_attribute('aria-pressed','true')
            expect(dlg.locator('.ifo-tools b')).to_contain_text('相差')
            dlg.get_by_role('button',name='看最近一张').click()
            expect(last).to_have_attribute('aria-pressed','true')
            check_photos()
        votes=dlg.locator('.ifo-votes')
        comparison=dlg.get_by_role('group',name='画面对照',exact=True)
        def switch(label):
            button=comparison.get_by_role('button',name=label,exact=True)
            button.click()
            expect(button).to_have_attribute('aria-pressed','true')
        if phase in ('mark','resume'):
            ports=dlg.locator('.ifo-port')
            expect(ports).to_have_count(2)
            urls=dlg.locator('.ifo-pair img').evaluate_all("imgs=>imgs.map(i=>i.src)")
            dlg.get_by_role('button',name='2×',exact=True).click()
            switch('报警前')
            expect(ports.last).to_be_hidden()
            before=ports.first.bounding_box()
            transform=ports.first.locator('img').evaluate('i=>i.style.transform')
            switch('报警时')
            expect(ports.first).to_be_hidden()
            expect(ports.last).to_be_visible()
            after=ports.last.bounding_box()
            assert all(abs(before[k]-after[k])<1 for k in before), (before,after)
            assert ports.last.locator('img').evaluate('i=>i.style.transform')==transform
            assert not votes.locator('button:enabled').count()
            assert dlg.evaluate("e=>e.scrollWidth <= e.clientWidth+1")
            if os.getenv("GA_ONSET_UI_SHOTS"):
                dlg.screenshot(path=str(Path(os.environ["GA_ONSET_UI_SHOTS"])/(phase+".png")))
            switch('报警前')
            assert urls==dlg.locator('.ifo-pair img').evaluate_all("imgs=>imgs.map(i=>i.src)")
            expect(votes.get_by_role('button',name=re.compile('标记烟羽|修改位置'))).to_be_enabled()
            switch('报警时')
            rail.first.click()
            expect(comparison.get_by_role('button',name='报警前',exact=True)).to_have_attribute('aria-pressed','true')
            last.click()
            check_photos()
            switch('双图')
            dlg.get_by_role('button',name='全图',exact=True).click()
        def vote(label):
            votes.locator('[data-label="'+label+'"]').click()
        def draw_box():
            canvas=dlg.locator('.ifo-port').first
            b=canvas.bounding_box()
            page.mouse.move(b['x']+.4*b['width'],b['y']+.35*b['height'])
            page.mouse.down()
            page.mouse.move(b['x']+.65*b['width'],b['y']+.55*b['height'],steps=6)
            page.mouse.up()
            expect(rail.first).to_be_disabled()
            expect(dlg.get_by_role('button',name='关闭')).to_be_disabled()
        def scene_box(x,y):
            area=dlg.locator('.ifo-port').first.bounding_box()
            page.mouse.move(area['x']+area['width']*x,area['y']+area['height']*y)
            page.mouse.down()
            page.mouse.move(area['x']+area['width']*(x+.13),area['y']+area['height']*(y+.12),steps=5)
            page.mouse.up()
            expect(dlg.get_by_role('button',name='关闭')).to_be_disabled()
        def action(name):
            return dlg.get_by_role('button',name=name,exact=True)
        if phase=='mark':
            expect(delay).to_have_count(0)
            expect(dlg.locator('[data-confirmed=false]')).to_contain_text('尚未确认')
            zoom=dlg.get_by_role('button',name='2×',exact=True)
            zoom.click()
            expect(zoom).to_have_attribute('aria-pressed','true')
            dlg.get_by_role('button',name='标记烟羽').click()
            expect(comparison.get_by_role('button',name='报警时')).to_be_disabled()
            expect(dlg.get_by_role('button',name='看最早一张')).to_be_disabled()
            draw_box()
            dlg.get_by_role('button',name='取消',exact=True).click()
            expect(dlg.locator('.ifo-box')).to_have_count(0)
            dlg.get_by_role('button',name='标记烟羽').click()
            draw_box()
            dlg.get_by_role('button',name='全图',exact=True).click()
            def lose_reply(route):
                if route.request.method=='POST':
                    assert route.fetch().ok
                    route.abort()
                else:
                    route.continue_()
            page.route('**/onset',lose_reply,times=1)
            vote('other')
            dlg.get_by_role('button',name='重试保存').click()
            expect(last).to_have_attribute('data-label','other')
            expect(dlg.locator('.ifo-box')).to_have_count(1)
            expect(delay).to_have_count(0)
            vote('smoke')
            expect(last).to_have_attribute('data-label','smoke')
            check_delay(False)
            before=dlg.locator('.ifo-summary').inner_text()
            action('同图标注').click()
            scene_box(.45,.42)
            expect(action('固定地物')).to_be_disabled()
            expect(dlg.locator('.ifo-tools b')).to_contain_text('重叠')
            scene_box(.12,.63)
            page.route('**/onset',lose_reply,times=1)
            action('固定地物').click()
            expect(action('重试保存')).to_be_visible()
            action('重试保存').click()
            expect(action('同图标注 1')).to_be_enabled()
            expect(dlg.locator('.ifo-scene')).to_have_count(1)
            action('同图标注 1').click()
            scene_box(.69,.16)
            action('云雾').click()
            expect(action('同图标注 2')).to_be_visible()
            expect(dlg.locator('.ifo-scene')).to_have_count(2)
            assert dlg.locator('.ifo-summary').inner_text()==before
            rail.first.click()
            expect(dlg.locator('.ifo-scene')).to_have_count(0)
            vote('clear')
            expect(rail.first).to_have_attribute('data-label','clear')
            check_delay()
        else:
            expect(last).to_have_attribute('data-label','smoke')
            expect(rail.first).to_have_attribute('data-label','clear')
            check_delay()
            expect(dlg.locator('.ifo-scene')).to_have_count(2)
            box=dlg.locator('.ifo-box')
            expect(box).to_have_count(1)
            coords=box.evaluate('el=>[el.style.left,el.style.top,el.style.width,el.style.height].map(parseFloat)')
            assert len(coords)==4 and all(abs(x-y)<1 for x,y in zip(coords,[45,42.5,12.5,10])),coords
            # Correcting the main location must not silently relabel another spot.
            action('修改位置').click()
            scene_box(.69,.16)
            action('这处可见烟').click()
            expect(last).to_contain_text('同图待核')
            action('同图待核').click()
            expect(dlg.get_by_role('alert')).to_contain_text('请先调整重叠位置')
            expect(action('1 · 固定地物')).to_be_visible()
            action('2 · 云雾').click()
            expect(action('云雾')).to_have_attribute('aria-pressed','true')
            assert dlg.evaluate('el=>el.scrollWidth<=el.clientWidth+1 && el.scrollHeight<=el.clientHeight+1')
            if folder:=os.getenv('GA_FIRE_ONSET_SCREENSHOTS'):
                page.screenshot(path=str(Path(folder)/'places-resume.png'))
            action('移除位置').click()
            expect(action('关闭')).to_be_disabled()
            page.keyboard.press('Escape')
            action('确认保存 1 处').click()
            expect(action('同图标注 1')).to_be_enabled()
            expect(dlg.locator('.ifo-scene')).to_have_count(1)
            action('全图').click()
            check_delay()
            assert dlg.evaluate('el=>el.scrollWidth<=el.clientWidth+1 && el.scrollHeight<=el.clientHeight+1')
            expect(box).to_have_count(1)
            dlg.get_by_role('button',name='定位烟羽').click()
            expect(dlg.get_by_role('button',name='4×')).to_have_attribute('aria-pressed','true')
            dlg.get_by_role('button',name='全图',exact=True).click()
            dlg.get_by_role('button',name='修改位置').click()
            dlg.get_by_role('button',name='仅移除框').click()
            expect(box).to_have_count(0)
            expect(last).to_have_attribute('data-label','smoke')
            votes.get_by_role('button',name='撤销标记').click()
            expect(last).to_have_attribute('data-label','none')
            expect(delay).to_have_count(0)
            vote('uncertain')
            expect(last).to_have_attribute('data-label','uncertain')
        if phase=='mark':
            expect(dlg.locator('[data-confirmed=true]')).to_contain_text('未见烟至可见烟')
        else:
            expect(dlg.locator('[data-confirmed=false]')).to_contain_text('尚未确认')
            expect(dlg.locator('[data-confirmed=false] time')).to_have_count(0)
            expect(delay).to_have_count(0)
        expect(dlg.locator('.ifo-summary')).to_contain_text('值班页面首次显示')
        expect(dlg.locator('.ifo-summary dt',has_text='管理页面首次显示')).to_be_visible()
        expect(dlg.locator('.ifo-summary div').last.locator('dd time')).to_have_count(2)
        expect(dlg.locator('.ifo-summary')).not_to_contain_text('暂无记录')
        for w,h in ([(width,800),(807,636)] if phase=='mark' else [(width,800),(360,670)]):
            page.set_viewport_size(dict(width=w,height=h))
            assert dlg.evaluate("""el=>el.scrollWidth<=el.clientWidth+1&&el.scrollHeight<=el.clientHeight+1
                && el.getBoundingClientRect().bottom<=innerHeight+1
                && [...el.querySelectorAll('.ifo-pair img')].every(i=>i.getBoundingClientRect().height>80)"""),(w,h)
            if folder:=os.getenv('GA_FIRE_ONSET_SCREENSHOTS'):
                page.screenshot(path=str(Path(folder)/f'onset-{w}.png'))
        if phase=='resume':
            dlg.get_by_role('button',name='标记烟羽').click()
            draw_box()
            vote('other')
            expect(last).to_have_attribute('data-label','other')
        dlg.get_by_role('button',name='关闭',exact=True).click()
        expect(dlg).to_have_count(0)
        assert not errors
        browser.close()


if __name__=='__main__':
    _browser()
else:
    import pytest
    import uvicorn
    from sqlalchemy import select
    from sqlalchemy.orm import Session
    from generic_agents.api import app
    from generic_agents.config import settings
    from generic_agents.fire_media_clock import Capture
    from generic_agents.fire_onset import FireWindow, EVENT
    from generic_agents.models import Audit, now
    from tests.test_fire_alarm_window import _endpoint, _close
    from tests.test_industry_video import _station, engine, process, worker
    from tests.test_setup_trial import _ok

    @pytest.mark.skipif(not os.getenv('GA_FIRE_BACKDROP_ROOT'),reason='Needs private FIRESENSE archive')
    def test_before_alarm_review(client,account,monkeypatch,tmp_path):
        decoder=Path(__file__).with_name('test_fire_backdrop_browser.py')
        decoded=subprocess.check_output([os.environ['GA_SMOKE_PYTHON'],str(decoder),str(tmp_path)],
                                        text=True,timeout=45)
        frames=[(i,t,(tmp_path/f'{i}.jpg').read_bytes()) for i,t in json.loads(decoded)[:10]]
        assert len(frames)==10 and frames[0][1]==0
        for station in _station(client,account):
            wid,url,current,_,_=station
            def visit(phase,pair=None,login=account):
                engine().dispose()
                server=uvicorn.Server(uvicorn.Config(app,host='127.0.0.1',port=0,log_level='warning',
                                                      lifespan='off',access_log=False))
                thread=threading.Thread(target=server.run,daemon=True)
                thread.start()
                try:
                    for _ in range(100):
                        if server.started:
                            break
                        time.sleep(.05)
                    assert server.started
                    site='http://127.0.0.1:'+str(server.servers[0].sockets[0].getsockname()[1])
                    monkeypatch.setattr(settings(),'allowed_origins',site)
                    payload=[site,wid,url.split('/')[-1],login[0],login[1],phase,pair]
                    subprocess.run([os.getenv('GA_PLAYWRIGHT_PYTHON',sys.executable),__file__],
                                   input=json.dumps(payload),text=True,check=True,timeout=65)
                finally:
                    server.should_exit=True
                    thread.join(5)
            visit('configure')
            engine().dispose()
            assert current()['retain_before'] and current()['continuous'] and current()['duty_before']
            def replay(gateway,channel,deadline,validate,submit):
                began=now()
                for start in (0,5):
                    batch=Capture()
                    for i,t,raw in frames[start:start+5]:
                        batch.append((began+timedelta(seconds=t),raw))
                        batch.media.append((round(t*1e6),i+1))
                    time.sleep(max(0,(batch[-1][0]-now()).total_seconds()))
                    validate()
                    submit(batch)
                    if current()['latest'].get('signal'):
                        process(wid)
            monkeypatch.setattr(worker,'read_segment',replay)
            assert worker.watch_once(wid)
            row=current()
            assert not row['issue'] and row['frame']['alarm'] and not row['window_error']
            task,=_ok(client.get(url+'/tasks'))['items']
            with Session(engine()) as db, db.begin():
                rec=db.scalars(select(FireWindow).filter_by(workspace_id=wid)).one()
                info=rec.data['info']
                pair=[info['frames'][-1]['sha'],info['alarm']['sha']]
                assert set(pair)<={sha256(raw).hexdigest() for _,_,raw in frames}
                burst=[f['sha'] for f in info['frames']]+[pair[-1]]
            details = _ok(client.get(url+'/tasks/'+task['id']))['incident_evidence']['items']
            prior = next(it.get('before_alarm') for it in details if it.get('triggered'))
            assert prior and [f['at'] for f in prior['frames']] == [f['at'] for f in info['frames']]
            visit('receive',burst)
            # The operator created in this disposable test workspace has no reusable login.
            from uuid import uuid4
            from generic_agents.models import User
            from generic_agents.security import password_hash
            officer = _ok(current.staff.get('/api/me'))['user_id']
            assert officer != _ok(client.get('/api/me'))['user_id']
            with Session(engine()) as db, db.begin():
                user = db.get(User,officer)
                duty = (user.username, str(uuid4()))
                user.password_hash = password_hash(duty[1])
            visit('takeover',burst,login=duty)
            _close(client,url,current,task['id'])
            path=_endpoint(url,current)
            frame,=_ok(client.get(path))['frames']
            for phase in ('mark','resume'):
                visit(phase,pair)
            engine().dispose()
            res=_ok(client.get(path+'/'+frame['id']+'/onset'))
            assert res['shown_at']==res['admin_shown_at'] < res['assigned_shown_at'] and res['opening']
            assert res['clear_at']==res['frames'][0]['at'] and res['frames'][-1]['label']=='other'
            assert res['smoke_at']==res['alarm_at']
            from generic_agents.fire_onset import expire
            with Session(engine()) as db, db.begin():
                receipts=list(db.scalars(select(Audit).filter_by(workspace_id=wid,action=EVENT)))
                assert len([a for a in receipts if 'context' not in a.data])==8
                assert len([a for a in receipts if 'context' in a.data])==3
                assert [c['kind'] for c in res['frames'][-1]['context']]==['landmark']
                item=db.scalars(select(FireWindow).filter_by(workspace_id=wid)).one()
                item.expires_at=now()-timedelta(seconds=1)
                db.flush()
                expire(db,wid)
            root=path+'/'+frame['id']+'/onset'
            assert client.get(root+'/0').status_code==404 and client.get(root).status_code==404
            assert _ok(client.get(root+'/history'))==dict(res,archived=True)
            visit('expired')
            visit('correct')
            engine().dispose()
            daily=_ok(client.get(path+'/alarms/daily?filter=clear'))
            assert daily['total']==1 and daily['counts']['opening']==1 and daily['counts']['unseen']==0
            stored,=daily['items']
            assert stored['id']==frame['id'] and stored['assigned_at']==res['assigned_shown_at']
            assert stored['admin_at']==res['admin_shown_at'] and stored['label']=='clear'
            visit('confirmed')
