"""Review eight archived camera photos, including a lost save acknowledgement."""
from datetime import datetime, timedelta
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import subprocess
import sys


def walk():
    from playwright.sync_api import expect, sync_playwright
    url,user,password,pictures,dest=json.load(sys.stdin)
    with sync_playwright() as pw:
        browser=pw.chromium.launch()
        page=browser.new_page(viewport=dict(width=807,height=636),locale='zh-CN',timezone_id='Asia/Shanghai')
        page.set_default_timeout(9000)
        issues=[]
        page.on('pageerror',lambda err:issues.append(type(err).__name__))
        dialog=page.get_by_role('dialog',name='多图核对',exact=True)
        cards=dialog.locator('.ihb-card')

        def button(name,parent=dialog):
            return parent.get_by_role('button',name=name,exact=True)

        def open_review():
            button('智能体管理',page).click()
            button('视频值守',page).click()
            page.get_by_role('button',name=re.compile('^画面复核与抽查')).first.click()
            button('多图核对',page).click()

        def verify(expected):
            expect(cards).to_have_count(len(expected))
            for index,sha in enumerate(expected):
                image=cards.nth(index).locator('.ia-thumb img')
                expect(image).to_be_visible()
                assert image.evaluate("""async img=>{
                  await img.decode()
                  const raw=await (await fetch(img.currentSrc)).arrayBuffer()
                  return Array.from(new Uint8Array(await crypto.subtle.digest('SHA-256',raw)),
                    b=>b.toString(16).padStart(2,'0')).join('')
                }""")==sha

        page.goto(url)
        page.locator('input[autocomplete=username]').fill(user)
        page.locator('input[type=password]').fill(password)
        page.locator('form button').first.click()
        open_review()
        verify(pictures[:4])
        expect(dialog).to_contain_text('待核对 8 张')
        page.screenshot(path=str(Path(dest)/'board.png'))
        assert dialog.evaluate('d=>d.scrollHeight<=d.clientHeight+1 && d.scrollWidth<=d.clientWidth+1')
        button('较早画面').click()
        expect(dialog.locator('.ihb-grid')).to_have_attribute('aria-busy','false')
        verify(pictures[4:])
        button('较新画面').click()
        expect(dialog.locator('.ihb-grid')).to_have_attribute('aria-busy','false')
        verify(pictures[:4])

        first=cards.first
        button('放大查看补查画面',first).click()
        large=first.locator('dialog[open]')
        expect(large.locator('img')).to_be_visible()
        button('关闭大图',large).click()
        # The server commits the first vote, then the client loses the reply.
        sent=[]
        def commit_without_reply(route):
            assert route.request.method=='POST'
            sent.append(route.request.post_data_json)
            assert route.fetch().ok
            route.abort()
        page.route('**/review',commit_without_reply,times=1)
        button('看不清',cards.nth(1)).click()
        expect(button('重试保存')).to_be_visible()
        expect(button('有烟',first)).to_be_disabled()
        with page.expect_response(lambda r:r.request.method=='POST' and r.url.endswith('/review')) as retry:
            button('重试保存').click()
        assert retry.value.ok and sent==[retry.value.request.post_data_json]
        expect(dialog).to_contain_text('待核对 7 张')
        verify(pictures[:4])
        button('更正判断',cards.nth(1)).click()
        # The correction commits; only the subsequent refresh is unavailable.
        page.route('**/review/hints/board?*',lambda route:route.fulfill(status=503),times=1)
        button('有烟',cards.nth(1)).click()
        expect(dialog).to_contain_text('已保存，请重新读取画面')
        button('重新读取').click()
        expect(dialog).to_contain_text('已保存 · 有烟')
        expect(cards.nth(1).locator('[data-label=smoke]')).to_be_visible()
        expect(dialog).to_contain_text('待核对 7 张')
        verify(pictures[:4])
        page.set_viewport_size(dict(width=390,height=780))
        assert dialog.evaluate('d=>d.scrollWidth<=d.clientWidth+1')
        page.screenshot(path=str(Path(dest)/'narrow.png'))
        button('较早画面').click()
        expect(dialog.locator('.ihb-grid')).to_have_attribute('aria-busy','false')
        verify(pictures[4:])
        expect(button('复查当前画面')).to_be_visible()
        button('返回单图').click()
        expect(dialog).to_have_count(0)
        expect(page.get_by_text('4 / 7',exact=True)).to_be_visible()
        expect(button('复查当前画面',page)).to_be_visible()
        page.set_viewport_size(dict(width=807,height=636))
        page.reload()
        open_review()
        verify([pictures[i] for i in (0,2,3,4)])
        assert not issues
        browser.close()


if __name__=='__main__':
    walk()
else:
    import pytest
    from sqlalchemy import func,select,update
    from sqlalchemy.orm import Session
    from generic_agents import media_monitor,models,industry_video_worker as worker
    from generic_agents.db import engine
    from generic_agents.fire_review import FireFrame
    from tests.test_fire_day_queue import records
    from tests.test_fire_hint_browser import _reopen_review,_workbench
    from tests.test_fire_hint_priority import _raise_blocked
    from tests.test_fire_review import _endpoint
    from tests.test_industry_video import _station,process
    from tests.test_setup_trial import _ok

    @pytest.mark.skipif(not all(os.getenv(k) for k in ('GA_FIRE_DAY_REPLAY','GA_PLAYWRIGHT_PYTHON','GA_SMOKE_PYTHON')),
                        reason='Private images, local models and browser required')
    def test_board_keeps_each_original_through_retry_correction_and_reload(client,account,monkeypatch,tmp_path):
        root=Path(os.environ['GA_FIRE_DAY_REPLAY'])
        rows=list(records(root))[1440:]
        subset=[rows[i] for i in (513,533,538,547,637,643,647,651)]
        pictures=[sample['jpeg'] for sample in reversed(subset)]

        class Clock(datetime):
            @classmethod
            def now(cls,tz=None):
                return stamp.astimezone(tz)

        for active in _station(client,account):
            wid,url,current,change,_=active
            path=_endpoint(url,current)
            base=models.now()+timedelta(seconds=2)
            # Maintain the exposure intervals; the test does not set any model output.
            with monkeypatch.context() as patch:
                patch.setattr(models,'datetime',Clock)
                patch.setattr(media_monitor,'clock',lambda db:models.now())
                patch.setattr(worker,'_blocked',_raise_blocked)
                def capture(gw,ch,permit,duration):
                    permit()
                    return [(stamp,jpeg)]
                patch.setattr(worker,'capture',capture)
                for sample in subset:
                    stamp=base+timedelta(seconds=sample['stamp']-subset[0]['stamp'])
                    jpeg=(root/sample['file']).read_bytes()
                    assert sha256(jpeg).hexdigest()==sample['jpeg']
                    assert worker.watch_once(wid)
                    with Session(engine()) as db,db.begin():
                        db.execute(update(models.Job).filter_by(workspace_id=wid,kind='process_observation',
                            status='queued').values(available_at=func.clock_timestamp()))
                    process(wid)
            engine().dispose()
            assert current()['pending_hints']==8
            board=_ok(client.get(path+'/hints/board'))
            assert board['hints']==8
            assert any(item.get('condition') for item in board['frames'])
            with _workbench(active,monkeypatch) as desk:
                payload=[desk,account[0],account[1],pictures,str(tmp_path)]
                subprocess.run([os.environ['GA_PLAYWRIGHT_PYTHON'],__file__],
                               text=True,input=json.dumps(payload),check=True,timeout=70)
            engine().dispose()
            marked=board['frames'][1]['id']
            with Session(engine()) as db:
                photo=db.get(FireFrame,marked)
                assert photo.label=='smoke' and photo.data['sha']==pictures[1]
            _reopen_review(account,path,marked,None,pictures[1])
            assert current()['pending_hints']==7
            assert _ok(client.get(url+'/alerts'))['total']==0
            _ok(change('stop'))
            assert client.get(path+'/hints/board').status_code==409
