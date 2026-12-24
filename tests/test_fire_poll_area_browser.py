"""Review three original photographs from one open duty case in the built UI."""

from hashlib import sha256
import json
import os
from pathlib import Path
import sys


def journey():
    from playwright.sync_api import expect, sync_playwright

    url, user, password, directory, photos, _ = json.load(sys.stdin)
    folder = Path(directory)

    def check_photo(img, expected):
        expect(img).to_be_visible()
        data = img.evaluate("""async img => {
            await img.decode()
            return Array.from(new Uint8Array(await (await fetch(img.src)).arrayBuffer()))
        }""")
        assert sha256(bytes(data)).hexdigest() == expected

    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        page = browser.new_page(viewport=dict(width=807, height=636), locale="zh-CN")
        page.set_default_timeout(8000)
        errors = []
        page.on("pageerror", lambda exc: errors.append(str(exc)))
        page.goto(url)
        page.locator("input[autocomplete=username]").fill(user)
        page.locator("input[type=password]").fill(password)
        page.locator("form button").first.click()
        (folder / "ready").touch()
        try:
            bell = page.locator(".ia-alert-toggle")
            expect(bell).to_contain_text("待签收 1")
            if bell.get_attribute("aria-expanded") == "false":
                bell.click()
            card = page.locator("section.ia-inbox button.ia-alert-item")
            expect(card).to_have_count(1)
            card.click()
            images = page.locator(".ia-camera-frame .ia-thumb img")
            check_photo(images.first, photos[-1])
            page.get_by_role("button", name="首末对照", exact=True).click()
            views = page.locator(".ia-camera-ends")
            expect(views).to_contain_text("首次报警画面")
            expect(views).to_contain_text("历史画面，仅供对照")
            expect(views).to_contain_text("最新报警画面")
            expect(views).to_contain_text("8 分 1 秒")
            expect(images).to_have_count(2)
            check_photo(images.first, photos[0])
            check_photo(images.last, photos[2])
            for width in (807, 390):
                page.set_viewport_size(
                    dict(width=width, height=636 if width == 807 else 844)
                )
                views.screenshot(path=str(folder / f"comparison-{width}.png"))
                assert page.evaluate(
                    "document.documentElement.scrollWidth <= innerWidth+1"
                )
            steps = views.get_by_role("group", name="切换对照画面")
            steps.get_by_role("button", name="上一张").click()
            expect(views).to_contain_text("第 2 张报警画面")
            expect(images).to_have_count(2)
            check_photo(images.last, photos[1])
            steps.get_by_role("button", name="最新").click()
            expect(views).to_contain_text("最新报警画面")
            expect(images).to_have_count(2)
            check_photo(images.last, photos[2])
            sign = page.get_by_role("button", name="签收任务", exact=True)
            with page.expect_response(
                lambda r: r.request.method == "POST" and "/tasks/" in r.url
            ) as response:
                sign.click()
            if not response.value.ok:
                raise AssertionError(
                    (
                        response.value.status,
                        str(response.value.json().get("detail"))[:80],
                    )
                )
            signed = page.locator(".ia-ack-done").first
            expect(signed).to_be_visible()
            expect(bell).to_contain_text("告警提醒")
            with page.expect_response(
                lambda r: r.ok and r.url.endswith("/alerts")
            ) as poll:
                page.reload()
            assert not poll.value.json()["total"]
            entry = page.locator("button.ia-row").filter(has_text="疑似烟雾").first
            signed.or_(entry).first.wait_for(state="visible")
            if not signed.is_visible():
                entry.click()
            expect(signed).to_be_visible()
            page.get_by_role("button", name="首末对照", exact=True).click()
            expect(images).to_have_count(2)
            check_photo(images.first, photos[0])
            check_photo(images.last, photos[-1])
            # Jump out of a comparison of two earlier photos to the most
            # recent authorized source, even if it was already selected.
            recent = views.locator(".ia-camera-frame").last
            at = recent.locator("time").first.get_attribute("datetime")
            frame = recent.get_attribute("data-review-frame")
            assert at and frame
            views.get_by_role("button", name="上一张", exact=True).click()
            expect(views).to_contain_text("第 2 张报警画面")
            check_photo(recent.locator(".ia-thumb img"), photos[1])
            page.locator(".ia-source-list button").filter(has_text="摄像头").click()
            page.locator(f'.ia-source-detail > button time[datetime="{at}"]').click()
            expect(views).to_have_count(0)
            expect(images).to_have_count(1)
            expect(page.locator(f'[data-review-frame="{frame}"]:focus')).to_have_count(1)
            check_photo(images.first, photos[-1])
            expect(sign).to_be_hidden()
            assert not errors
        except Exception:
            page.screenshot(path=str(folder / "failure.png"))
            raise
        finally:
            browser.close()


if __name__ == "__main__":
    journey()
else:
    import pytest
    from sqlalchemy.orm import Session
    from generic_agents.db import engine
    from generic_agents.industry_task_models import IndustryTask
    from tests.test_fire_alert_arrival_browser import _duty_browser
    from tests.test_fire_episode_duty import run_duty

    @pytest.mark.skipif(
        not all(os.getenv(k) for k in ("GA_FIRE_EPISODE", "GA_PLAYWRIGHT_PYTHON")),
        reason="Needs original public control images, local detectors and built UI",
    )
    def test_respond_to_recurring_area(client, account, monkeypatch, tmp_path):
        def visit(station, task, digests):
            with _duty_browser(
                client,
                account,
                station,
                monkeypatch,
                tmp_path,
                late=digests,
                viewer=__file__,
            ) as (actor, proc):
                assert proc.wait(timeout=32) == 0
            engine().dispose()
            with Session(engine()) as db:
                saved = db.get(IndustryTask, task)
                assert (
                    saved.workspace_id == station[0] and saved.status == "in_progress"
                )
                assert saved.accepted_by == actor

        run_duty("clear10", client, account, monkeypatch, tmp_path, visit=visit)
