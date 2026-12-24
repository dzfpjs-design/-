"""Review only local archived material. No application accounts, device or alert access."""

import os
from pathlib import Path

import pytest


@pytest.mark.skipif(not os.getenv("GA_FAINT_REPORT"), reason="requires local research archive")
@pytest.mark.parametrize("width,height", [(1152, 720), (807, 636), (390, 810)])
def test_timeline(width, height, tmp_path):
    from playwright.sync_api import expect, sync_playwright

    page = (Path(os.environ["GA_FAINT_REPORT"]) / "首烟时间与位置.html").resolve()
    shots = Path(os.environ.get("GA_FAINT_SCREENSHOTS", tmp_path))
    shots.mkdir(parents=True, exist_ok=True)
    with sync_playwright() as engine:
        browser = engine.chromium.launch()
        p = browser.new_page(viewport={"width": width, "height": height})
        p.set_default_timeout(6000)
        errors, remote = [], []
        p.on("pageerror", lambda error: errors.append(str(error)))
        p.on("request", lambda req: remote.append(req.url) if not req.url.startswith("file:") else None)
        p.goto(page.as_uri())
        def ready():
            expect(p.locator("#photo")).to_be_visible()
            expect(p.locator("#failure")).not_to_be_visible()
            assert p.evaluate("document.documentElement.scrollWidth<=innerWidth && document.documentElement.scrollHeight<=innerHeight")
        ready()
        expect(p.locator("#site option")).to_have_count(22)
        expect(p.locator("#time")).to_contain_text("600 秒")
        expect(p.locator("#status")).to_have_text("位置吻合")
        expect(p.locator("#notice")).to_contain_text("恢复提示")
        p.screenshot(path=shots / f"first-{width}.png")
        p.locator("#prev").click()
        ready()
        expect(p.locator("#time")).to_contain_text("540 秒")
        expect(p.locator("#status")).to_have_text("未提示")
        p.get_by_role("button", name="弱烟补查").click()
        expect(p.locator("#status")).to_have_text("位置吻合")
        p.locator("#hit").click()
        expect(p.locator("#time")).to_contain_text("540 秒")
        p.get_by_role("button", name="按天际线").click()
        expect(p.locator("#hit")).to_be_disabled()
        p.get_by_role("button", name="连续复查").click()
        p.locator("#hit").click()
        ready()
        previous = p.locator("#photo").bounding_box()
        p.locator("#zoom").click()
        assert p.locator("#photo").bounding_box()["width"] > previous["width"]
        expect(p.locator("#ridge")).to_be_visible()
        p.screenshot(path=shots / f"detail-{width}.png")
        p.locator("#zoom").click()
        assert p.locator("#photo").bounding_box() == previous
        names = p.locator("#site option").all_text_contents()
        p.locator("#site").select_option(index=next(i for i, s in enumerate(names) if "2017-05-20" in s))
        p.locator("#signal").click()
        ready()
        expect(p.locator("#status")).to_have_text("参考时刻前提示")
        p.get_by_role("button", name="原片补查").click()
        p.locator("#signal").click()
        ready()
        expect(p.locator("#status")).to_have_text("位置吻合")
        p.get_by_role("button", name="现有提示").click()
        p.locator("#marked").click()
        ready()
        p.locator("#seek").press("Home")
        ready()
        expect(p.locator("#prev")).to_be_disabled()
        p.locator("#next").click()
        p.locator("#seek").press("End")
        ready()
        expect(p.locator("#next")).to_be_disabled()
        # One unreadable local photo must never leave a box on the previous photo.
        if width == 807:
            p.locator("#photo").evaluate(
                "(image, path) => { image.src = path; }", (tmp_path / "absent.jpg").as_uri()
            )
            expect(p.locator("#failure")).to_be_visible()
            expect(p.locator("#photo")).to_be_hidden()
            p.locator("#retry").click()
            ready()
            for i in range(22):
                p.locator("#site").select_option(index=i)
                ready()
        p.reload()
        ready()
        assert not remote and not errors
        browser.close()
