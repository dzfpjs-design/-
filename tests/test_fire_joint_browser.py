"""Isolated six-source duty UI with a live revision while an operator is deciding."""
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import time
from urllib.parse import urlsplit
from uuid import uuid4


def watch():
    from playwright.sync_api import expect, sync_playwright

    url,user,password,directory = json.load(sys.stdin)
    folder = Path(directory)
    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        page = browser.new_page(locale='zh-CN', viewport={'width':807,'height':636},service_workers='block')
        page.set_default_timeout(11000)
        page.route('**/*',lambda r: r.continue_() if urlsplit(r.request.url).netloc==urlsplit(url).netloc else r.abort())
        errors = []
        page.on('pageerror',lambda e: errors.append(type(e).__name__))
        page.goto(url)
        page.locator('input[autocomplete=username]').fill(user)
        page.locator('input[type=password]').fill(password)
        page.locator('form button').first.click()
        evidence = page.get_by_role('region',name='核查依据',exact=True)
        result = evidence.locator('.ia-fusion')
        group = result.get_by_role('group',name='按来源核对')
        def choose(name):
            button = group.get_by_role('button',name=re.compile('^'+name))
            button.click()
            expect(button).to_have_attribute('aria-expanded','true')
            panel = result.get_by_role('region',name=name+'依据')
            expect(panel).to_be_visible()
            return panel
        for w,h in [(807,636),(390,844)]:
            if w==390:
                page.set_viewport_size({'width':w,'height':h})
                page.reload()
            expect(group.get_by_role('button')).to_have_count(6)
            expect(result).to_contain_text('现场反馈与异常线索不一致')
            for name in ['摄像头','烟感','卫星','气象']:
                panel = choose(name)
                if name=='气象':
                    expect(panel).to_contain_text('9 米/秒')
                    expect(panel).to_contain_text('30%')
                    expect(panel).to_contain_text('不参与火情确认')
                if name=='卫星':
                    expect(panel).to_contain_text('距像元中心')
                    clocks=panel.locator('.ia-thermal-clocks').first
                    expect(clocks).to_contain_text('观测')
                    expect(clocks).to_contain_text('接收')
                    expect(clocks.locator('time')).to_have_count(2)
                    panel.locator(':scope > button').first.click()
                    focused = evidence.locator('.ia-observations .ia-report:focus')
                    expect(focused).to_contain_text('距像元中心')
                assert panel.evaluate('el=>el.scrollWidth<=el.clientWidth+1')
            expect(choose('现场')).to_contain_text('现场反馈 · 未见异常')
            drone=choose('无人机')
            expect(drone).to_contain_text('无人机回报 · 发现异常')
            expect(drone.locator('time')).to_have_count(1)
            assert result.evaluate('el=>el.scrollWidth<=el.clientWidth+1')
            assert evidence.evaluate('el=>el.scrollWidth<=el.clientWidth+1')
            result.screenshot(path=str(folder/f'joint-{w}.png'))
        confirm=evidence.get_by_role('checkbox')
        expect(confirm).not_to_be_checked()
        confirm.check()
        expect(confirm).to_be_checked()
        expect(page.locator('.ia-fire-note')).to_be_visible()
        (folder/'ready').touch()
        expect(evidence).to_contain_text('观测已更新',timeout=28000)
        expect(result).to_have_count(0)
        expect(evidence.locator('.ia-observations')).to_have_count(0)
        expect(page.locator('.ia-fire-note')).to_have_count(0)
        expect(page.get_by_role('button',name='派人复查',exact=True)).to_have_count(0)
        expect(confirm).not_to_be_checked()
        expect(confirm).to_be_disabled()
        page.get_by_role('button',name='刷新核查依据').click()
        expect(group.get_by_role('button')).to_have_count(5)
        expect(group).not_to_contain_text('无人机')
        expect(confirm).not_to_be_checked()
        expect(confirm).to_be_enabled()
        expect(page.get_by_role('button',name='排除并归档',exact=True)).to_have_count(0)
        note = page.get_by_role('textbox',name='本步处理结果')
        note.fill('本页尚在核对风向')
        (folder/'editing').touch()
        expect(evidence).to_contain_text('办理进度已变化',timeout=22000)
        expect(result).to_have_count(0)
        expect(page.get_by_role('button',name='保存草稿',exact=True)).to_be_disabled()
        page.get_by_role('button',name='读取最新进度',exact=True).click()
        keep=evidence.get_by_role('button',name='保留修改')
        expect(keep).to_be_focused()
        keep.click()
        expect(note).to_have_value('本页尚在核对风向')
        evidence.get_by_role('button',name='重新读取任务',exact=True).click()
        evidence.get_by_role('button',name='放弃修改并重新读取').click()
        expect(note).to_have_value('已补充北坡巡护记录')
        expect(evidence).not_to_contain_text('办理进度已变化')
        expect(group.get_by_role('button')).to_have_count(5)
        expect(confirm).not_to_be_checked()
        page.reload()
        expect(note).to_have_value('已补充北坡巡护记录')
        expect(group).not_to_contain_text('无人机')
        assert not errors
        browser.close()


if __name__=='__main__':
    watch()
else:
    import pytest
    from generic_agents.db import engine
    from tests.test_fire_hint_browser import _workbench
    from tests.test_fire_joint_incident import open_joint_incident, _fire_app, _origin, routes, site  # noqa: F401
    from tests.test_industry_tasks import _command
    from tests.test_setup_trial import _ok

    @pytest.mark.parametrize('site',[_fire_app],indirect=True)
    @pytest.mark.skipif(not os.getenv('GA_PLAYWRIGHT_PYTHON'),reason='Requires isolated Chromium and built UI')
    def test_review_all_sources_and_withdraw_a_flight(client, account, routes, site, monkeypatch, tmp_path):
        path = open_joint_incident(client,routes)
        wid = _ok(client.get('/api/me'))['workspace_id']
        active = wid,path.split('/tasks/')[0],None,None,None
        folder = Path(os.environ.get('GA_FIRE_ONSET_SCREENSHOTS',tmp_path))/'joint'
        folder.mkdir(mode=0o700)
        engine().dispose()
        with _workbench(active,monkeypatch) as desk:
            args=[desk+'&task='+path.rsplit('/',1)[1],*account[:2],str(folder)]
            with subprocess.Popen([os.environ['GA_PLAYWRIGHT_PYTHON'],__file__],
                                  stdin=subprocess.PIPE,text=True) as proc:
                try:
                    proc.stdin.write(json.dumps(args))
                    proc.stdin.close()
                    for _ in range(450):
                        if (folder/'ready').is_file():
                            break
                        assert proc.poll() is None
                        time.sleep(.1)
                    assert (folder/'ready').is_file()
                    revoke=dict(request_id=str(uuid4()),revision=1,enabled=False,release_id=site[3]['release_id'])
                    _ok(client.post(routes[2],json=revoke))
                    for _ in range(350):
                        if (folder/'editing').is_file():
                            break
                        assert proc.poll() is None
                        time.sleep(.1)
                    assert (folder/'editing').is_file()
                    row = _ok(client.get(path))
                    saved = _command(row,'save',note='已补充北坡巡护记录',**_origin(row))
                    _ok(client.post(path,json=saved))
                    engine().dispose()
                    assert _ok(client.get(path))['version'] != row['version']
                    assert proc.wait(timeout=46)==0
                finally:
                    if proc.poll() is None:
                        proc.kill()
