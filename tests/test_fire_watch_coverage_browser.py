"""Persisted coverage detail, failed refresh, midnight and a second login."""
from datetime import datetime, timedelta
import json
import os
from pathlib import Path
import subprocess
import sys
from time import monotonic, sleep
from urllib.parse import parse_qs, urlsplit


def check_restart(page, card, details, open_card, folder):
    from playwright.sync_api import expect

    def verify_reasons():
        causes = details.locator('.iv-coverage-reasons')
        causes.locator('summary').click()
        expect(causes.locator('li span')).to_have_text(['原视野丢失','视野变化待确认'])
        expect(causes.locator('li strong')).to_have_text(['不足 1 秒','不足 1 秒'])

    picker = details.get_by_role("combobox", name="值守时段")
    counters = details.locator("dd")
    refresh = page.get_by_role("button", name="刷新状态", exact=True)
    open_card()
    expect(counters.nth(2)).to_have_text("不足 1 秒")
    expect(picker).to_have_count(0)
    verify_reasons()
    card.get_by_role("button", name="停止值守", exact=True).click()
    card.get_by_role("button", name="确认停止", exact=True).click()
    expect(card.locator(".iv-setup")).to_be_visible()
    expect(details).to_have_count(0)
    card.locator(".iv-setup select").select_option(index=1)
    card.get_by_role("radio", name="连续值守").check()
    card.get_by_role("button", name="开启值守", exact=True).click()
    card.get_by_role("button", name="确认开启", exact=True).click()
    toggle = card.locator(".iv-coverage-toggle")
    expect(toggle).to_have_attribute("aria-expanded", "false")
    toggle.click()
    expect(picker.locator("option")).to_have_count(3)
    expect(details.locator('.iv-period-note')).to_have_count(0)
    expect(details.locator('.iv-coverage-reasons')).to_have_count(0)
    expect(counters.nth(2)).to_have_text("0 秒")
    picker.select_option(index=1)
    since = picker.input_value()
    assert since
    expect(counters.nth(2)).to_have_text("不足 1 秒")
    expect(details.locator(".iv-period-pause")).to_contain_text("停用至下次开启")
    expect(toggle).to_contain_text("0%")
    with page.expect_response(lambda r: "coverage_for=" in r.url and r.ok):
        refresh.click()
    expect(picker).to_have_value(since)
    verify_reasons()
    expect(counters.nth(2)).to_have_text("不足 1 秒")
    card.locator(".iv-coverage").screenshot(path=folder/"reopened.png")
    page.set_viewport_size(dict(width=390, height=740))
    page.reload()
    open_card()
    expect(picker).to_have_value("")
    expect(counters.nth(2)).to_have_text("0 秒")
    picker.select_option(value=since)
    verify_reasons()
    expect(counters.nth(2)).to_have_text("不足 1 秒")
    assert card.evaluate("e=>e.scrollWidth<=e.clientWidth+1")
    card.locator(".iv-coverage").screenshot(path=folder/"reopened-narrow.png")
    picker.select_option(value="daily")
    verify_reasons()
    expect(details.locator(".iv-coverage-head")).to_contain_text("共 2 段")
    expect(counters.nth(2)).to_have_text("不足 1 秒")
    expect(details.locator(".iv-period-pause")).to_contain_text("两次值守之间停用")
    assert card.evaluate("e=>e.scrollWidth<=e.clientWidth+1")
    card.locator(".iv-coverage").screenshot(path=folder/"daily.png")
    (folder/"revoke").touch()
    deadline = monotonic() + 15
    while not (folder/"revoked").exists():
        assert monotonic() < deadline, "Channel revocation timed out"
        sleep(.05)
    refresh.click()
    expect(card.get_by_text("待核对", exact=True)).to_be_visible()
    expect(toggle).to_have_count(0)
    expect(details).to_have_count(0)
    expect(page.locator(".iv-period-pause")).to_have_count(0)


def browser():
    from playwright.sync_api import expect, sync_playwright

    url, username, password, dest, grant, day, *mode = json.load(sys.stdin)
    folder = Path(dest)
    with sync_playwright() as pw:
        chrome = pw.chromium.launch()
        errors = []
        page = chrome.new_page(viewport=dict(width=807, height=636), locale="zh-CN",
                               timezone_id="Asia/Shanghai", service_workers="block")
        page.on("pageerror", lambda exc: errors.append(str(exc)))
        requested = []

        def route(request):
            address = urlsplit(request.request.url)
            if address.netloc != urlsplit(url).netloc:
                request.abort()
                return
            params = parse_qs(address.query)
            if address.path.endswith("/video-watch") and params.get("coverage_for"):
                requested.append(params["coverage_for"])
                if not mode and len(requested) == 1:
                    request.abort()
                    return
            request.continue_()

        page.route("**/*", route)
        page.goto(url)
        page.locator("input[autocomplete=username]").fill(username)
        page.locator("input[type=password]").fill(password)
        page.locator("form button").first.click()
        card = page.locator(".iv-camera").first
        toggle = card.locator(".iv-coverage-toggle")
        details = card.get_by_role("region", name="画面覆盖明细")

        def open_card():
            page.get_by_role("button", name="智能体管理", exact=True).click()
            page.get_by_role("button", name="视频值守", exact=True).click()
            expect(toggle).to_have_attribute("aria-expanded", "false")
            toggle.click()

        if mode and mode[0] == "reference":
            pending = mode[1] == "pending"
            for width in (807,390):
                if width == 390:
                    page.set_viewport_size(dict(width=width, height=740))
                    page.reload()
                open_card()
                expect(details).to_contain_text(day)
                expect(details.locator('.iv-period-note')).to_have_count(0)
                expect(details.locator("dd").nth(1)).to_have_text("0 秒" if pending else "4 秒")
                expect(details.locator("dd").nth(4)).to_have_text("2 秒" if pending else "4 秒")
                causes = details.locator('.iv-coverage-reasons')
                causes.locator('summary').click()
                expect(causes.locator('li span')).to_have_text(['缺少稳定参照'])
                expect(causes.locator('li strong')).to_have_text(['2 秒' if pending else '4 秒'])
                if pending:
                    expect(card.get_by_text("视野待核", exact=True)).to_be_visible()
                    expect(card).to_contain_text("请调看其他机位")
                    expect(card).not_to_contain_text("请补拍同一位置")
                    expect(card).not_to_contain_text("请结合前后画面")
                    expect(card).not_to_contain_text("未达告警线")
                else:
                    expect(card).not_to_contain_text("视野待核")
                    expect(card).not_to_contain_text("请调看其他机位")
                assert card.evaluate("e => e.scrollWidth <= e.clientWidth + 1")
                card.locator(".iv-result").screenshot(path=folder/f"{mode[1]}-{width}.png")
                details.screenshot(path=folder/f"coverage-{mode[1]}-{width}.png")
            assert requested and all(g == [grant] for g in requested)
            assert not errors
            chrome.close()
            return
        if mode == ["restart"]:
            check_restart(page, card, details, open_card, folder)
            assert len(requested) >= 4 and all(g == [grant] for g in requested)
            assert not errors
            chrome.close()
            return
        open_card()
        expect(details).to_contain_text("暂时无法读取明细")
        details.get_by_role("button", name="重试").click()
        expect(details).to_contain_text(day)
        for label in ("值守时长", "可分析", "视野受限", "画面停滞", "未核实", "未覆盖"):
            expect(details.locator("dt", has_text=label)).to_be_visible()
        expect(details.locator("dd").nth(1)).to_have_text("不足 1 秒")
        expect(details.locator("dd").nth(2)).to_have_text("不足 1 秒")
        card.screenshot(path=folder/"today.png")
        (folder/"next-day").touch()
        page.get_by_role("button", name="刷新状态", exact=True).click()
        old = details.get_by_role("group", name="按日查看画面覆盖").get_by_role("button").filter(has_text=day)
        expect(old).to_be_visible()
        expect(toggle).to_contain_text("0%")
        old.click()
        expect(old).to_have_attribute("aria-pressed", "true")
        page.get_by_role("button", name="刷新状态", exact=True).click()
        expect(old).to_have_attribute("aria-pressed", "true")
        page.set_viewport_size(dict(width=390, height=740))
        expect(details.locator("dd").nth(1)).to_have_text("不足 1 秒")
        assert card.evaluate("e=>e.scrollWidth<=e.clientWidth+1")
        details.evaluate("e=>e.scrollIntoView({block:'center'})")
        expect(old).to_be_in_viewport(ratio=.98)
        card.locator(".iv-coverage").screenshot(path=folder/"previous.png")
        toggle.click()
        expect(details).to_be_hidden()
        page.reload()
        open_card()
        old.click()
        expect(details.locator("dd").nth(2)).to_have_text("不足 1 秒")
        assert len(requested) >= 4 and all(g == [grant] for g in requested)
        assert not errors
        chrome.close()


if __name__ == "__main__":
    browser()
else:
    import pytest
    from generic_agents import media_monitor
    from generic_agents.db import engine
    from tests.test_fire_hint_browser import _workbench
    from tests.test_fire_watch_coverage import sample_stream
    from tests.test_industry_video import station  # noqa: F401
    from tests.test_setup_trial import _ok

    @pytest.mark.skipif(not os.getenv("GA_FIRE_REFERENCE_PHOTOS"), reason="Needs pinned camera originals")
    def test_original_frames_confirm_area_on_the_same_read(client, account, monkeypatch, tmp_path):
        from generic_agents import industry_video_worker as worker
        from generic_agents.fire_media_clock import Capture
        from generic_agents.models import now
        from scripts.fire_watch_timed import ARCHIVE, photo, verified_json
        from tests.test_fire_continuous_watch import start
        from tests.test_industry_video import _station

        directory = Path(os.environ["GA_FIRE_REFERENCE_PHOTOS"])
        record = verified_json(directory/"index.json", ARCHIVE)
        frames = record["clips"]["project07-label"]["frames"][:5]
        assert [f["i"] for f in frames] == list(range(857,862))
        assert [f["t_ms"] for f in frames] == [0,2000,4000,6000,8000]
        images = [photo(directory, f["file"], f["sha256"]) for f in frames]
        for active in _station(client, account):
            wid, current, change = start(client, active)

            def verify(state, link):
                engine().dispose()
                row = current()
                today = row["coverage"]["today"]
                feed, = [v for v in _ok(client.get(active[1]+"/operations"))["feeds"] if v["source"]=="camera"]
                if state=="pending":
                    assert row["latest"]["view_check"]=="unconfirmed"
                    assert feed["state"]=="view_unverified"
                    assert today["clear_ms"]==0 and today["unverified_ms"]==2000
                else:
                    assert not row["latest"].get("view_check") and feed["state"]!="view_unverified"
                    assert today["clear_ms"]==today["unverified_ms"]==4000
                payload = [link,*account[:2],str(tmp_path),row["grant_id"],today["date"],"reference",state]
                subprocess.run([os.environ["GA_PLAYWRIGHT_PYTHON"],__file__],input=json.dumps(payload),
                               text=True,check=True,timeout=35)

            def read(gateway, channel, deadline, permit, submit):
                began = now()
                for first, last in [(0,2),(2,5)]:
                    batch = Capture()
                    for i in range(first,last):
                        ms = frames[i]["t_ms"]
                        batch.append((began+timedelta(milliseconds=ms),images[i]))
                        batch.media.append((ms*1000,frames[i]["i"]))
                    sleep(max(0,(batch[-1][0]-now()).total_seconds()))
                    permit()
                    submit(batch)
                    if first==0:
                        verify("pending",link)

            monkeypatch.setattr(worker,"read_segment",read)
            with _workbench(active,monkeypatch) as link:
                assert worker.watch_once(wid)
                assert not current()["issue"]
                verify("recovered",link)
            _ok(change("stop"))
            assert current()["coverage"] is None

    @pytest.mark.skipif(not os.getenv("GA_PLAYWRIGHT_PYTHON"), reason="Needs Chromium and built app")
    def test_coverage_by_day_survives_reopen(client, station, account, monkeypatch, tmp_path):  # noqa: F811
        _, current, change = sample_stream(client, station, monkeypatch)
        row = current()
        clock = media_monitor.clock

        def advance(db):
            return clock(db) + timedelta(days=int((tmp_path / "next-day").is_file()))

        monkeypatch.setattr(media_monitor, "clock", advance)
        with _workbench(station, monkeypatch) as link:
            payload = [link, *account[:2], str(tmp_path), row["grant_id"], row["coverage"]["today"]["date"]]
            subprocess.run([os.environ["GA_PLAYWRIGHT_PYTHON"], __file__], input=json.dumps(payload),
                           text=True, check=True, timeout=75)
        engine().dispose()
        assert current()["coverage"]["today"]["clear_ms"] == 0
        _ok(change("stop"))
        assert current()["coverage"] is None

    @pytest.mark.skipif(not os.getenv("GA_PLAYWRIGHT_PYTHON"), reason="Needs Chromium and built app")
    def test_history_after_restart_refresh_and_revocation(client, station, account, monkeypatch, tmp_path):  # noqa: F811
        from concurrent.futures import ThreadPoolExecutor
        from sqlalchemy.orm import Session
        from generic_agents.models import MediaChannel

        query, current, _ = sample_stream(client, station, monkeypatch, pan=True)
        row = current()
        with _workbench(station, monkeypatch) as link, ThreadPoolExecutor(max_workers=1) as executor:
            payload = [link, *account[:2], str(tmp_path), row["grant_id"], None, "restart"]
            job = executor.submit(subprocess.run, [os.environ["GA_PLAYWRIGHT_PYTHON"], __file__],
                                  input=json.dumps(payload), text=True, check=True, timeout=75)
            while not (tmp_path/"revoke").exists():
                if job.done():
                    job.result()
                    pytest.fail("Browser exited before revocation")
                sleep(.05)
            engine().dispose()
            coverage = _ok(client.get(query))["rows"][0]["coverage"]
            previous, = coverage["previous"]
            start = datetime.fromisoformat(previous["since"])
            assert timedelta() <= start - datetime.fromisoformat(row["coverage"]["since"]) < timedelta(milliseconds=1)
            assert previous["pause_after_ms"] >= 0
            assert sum(d["limited_ms"] for d in previous["days"]) == 200
            assert previous['days'][0]['reasons']==coverage['daily'][0]['reasons']==dict(
                view_changed=75,transition=25)
            assert all(d["limited_ms"] == 0 for d in coverage["days"])
            with Session(engine()) as db, db.begin():
                channel = db.get(MediaChannel, row["channel_id"])
                channel.data = dict(channel.data, read_authorized=False)
            (tmp_path/"revoked").touch()
            job.result()
        after = _ok(client.get(query))["rows"][0]
        assert not after["current"] and after["coverage"] is None
