"""Persisted coverage detail, failed refresh, midnight and a second login."""
from datetime import timedelta
import json
import os
from pathlib import Path
import subprocess
import sys
from urllib.parse import parse_qs, urlsplit


def browser():
    from playwright.sync_api import expect, sync_playwright

    url, username, password, dest, grant, day = json.load(sys.stdin)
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
                if len(requested) == 1:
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
