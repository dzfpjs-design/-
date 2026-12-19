"""Verify a real pending task's extra smoke photo, lost reply and persisted correction."""

import json
from pathlib import Path
import re
import sys


def inspect():
    from playwright.sync_api import expect, sync_playwright

    desk, username, secret, expected_digest, output = json.loads(sys.stdin.read())
    output = Path(output)
    output.mkdir(parents=True, exist_ok=True)
    path = re.compile(r"/neighbor-views/[A-Fa-f0-9-]+$")
    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        page = browser.new_page(viewport={"width": 1130, "height": 860}, locale="zh-CN")
        page.set_default_timeout(10000)
        errors, writes = [], []
        page.on("pageerror", lambda exc: errors.append(type(exc).__name__))

        def record(request):
            if request.method == "POST" and path.search(request.url):
                writes.append((request.url, request.post_data_json))

        page.on("request", record)
        section = page.locator('section[aria-label="其他位置"]')
        card = section.locator(".ia-neighbor-card")
        bell = page.locator(".ia-alert-toggle")
        thumb = card.locator(".ia-thumb img")
        rect = card.locator(".ia-thumb-regions rect")

        def button(name, parent=card):
            return parent.get_by_role("button", name=name, exact=True)

        def original(image):
            expect(image).to_be_visible()
            digest = image.evaluate("""async img=>{
                await img.decode();
                const data = await (await fetch(img.currentSrc)).arrayBuffer();
                const hash = await crypto.subtle.digest('SHA-256',data);
                return Array.from(new Uint8Array(hash),v=>v.toString(16).padStart(2,'0')).join('');
            }""")
            assert digest == expected_digest, "Unexpected neighbor photo"

        def open_task():
            expect(bell).to_contain_text("待签收 1", timeout=15000)
            # On refresh the task may have been restored before the alert arrived.
            entry = page.locator(".ia-alert-item:enabled").first
            expect(section.or_(entry).first).to_be_visible(timeout=12000)
            if not section.is_visible():
                entry.click()
            expect(card).to_have_count(1)
            original(thumb)
            expect(rect).to_have_count(1)
            expect(rect).to_be_visible()
            expect(card.locator("time")).to_be_visible()

        def shot(name):
            section.scroll_into_view_if_needed()
            assert section.evaluate("""e=>e.scrollWidth<=e.clientWidth+1 &&
                document.documentElement.scrollWidth<=innerWidth+1""")
            section.screenshot(path=str(output / name))

        def saved(text):
            expect(card).to_contain_text("已核对 · " + text, timeout=15000)
            expect(button("更正")).to_be_enabled()
            expect(bell).to_contain_text("待签收 1")

        page.goto(desk)
        page.locator("input[autocomplete=username]").fill(username)
        page.locator("input[type=password]").fill(secret)
        page.locator("form button").first.click()
        open_task()
        for label in ("有烟", "未见烟", "看不清"):
            expect(button(label)).to_be_enabled()
        shot("neighbor.png")
        button("放大查看疑点画面").click()
        dialog = page.get_by_role("dialog", name="疑点画面大图", exact=True)
        original(dialog.locator("img"))
        mark = dialog.locator(".ia-smoke-box")
        expect(mark).to_be_visible()
        assert mark.get_attribute("data-kind") == rect.get_attribute("data-kind")
        button("隐藏标记", dialog).click()
        expect(mark).to_have_count(0)
        button("显示标记", dialog).click()
        button("疑点位置", dialog).click()
        expect(mark).to_be_visible()
        dialog.screenshot(path=str(output / "neighbor-large.png"))
        button("恢复全图", dialog).click()
        button("关闭大图", dialog).click()
        expect(dialog).to_be_hidden()

        # Let the real server commit, drop only the reply and check the fresh
        # task read. The browser must not create a duplicate write to recover.
        committed = []

        def lose_reply(route):
            assert route.request.method == "POST"
            response = route.fetch()
            assert response.ok
            committed.append(response.json())
            route.abort()

        page.route(path, lose_reply, times=1)

        def read_back(response):
            return (
                bool(writes)
                and response.request.method == "GET"
                and response.url == writes[0][0].rsplit("/neighbor-views/", 1)[0]
            )

        with page.expect_response(read_back, timeout=18000) as read:
            button("有烟").click()
        assert read.value.ok
        saved("有烟")
        assert len(writes) == len(committed) == 1
        identity = writes[0][0].rsplit("/", 1)[1]
        assert writes[0][1]["label"] == committed[0]["label"] == "smoke"
        assert committed[0]["id"] == identity
        entries = read.value.json()["incident_evidence"]["neighbor_views"]
        (fresh,) = (e for e in entries if e["id"] == identity)
        assert fresh["label"] == "smoke" and fresh["version"] == committed[0]["version"]
        # Ensure the visual marker still describes the region that was saved.
        assert rect.get_attribute("data-kind") == fresh["kind"]
        box = rect.evaluate("""e=>{
            const {width:w,height:h}=e.ownerSVGElement.viewBox.baseVal;
            const b=e.getBBox();
            return [b.x/w,b.y/h,(b.x+b.width)/w,(b.y+b.height)/h];
        }""")
        assert len(fresh["box"]) == 4
        assert all(abs(a - b) < 1e-5 for a, b in zip(box, fresh["box"]))
        shot("neighbor-smoke.png")

        page.reload()
        open_task()
        saved("有烟")
        page.set_viewport_size({"width": 390, "height": 844})
        button("更正").click()
        expect(button("有烟")).to_be_disabled()
        expect(button("未见烟")).to_be_enabled()
        shot("neighbor-390.png")
        button("取消更正").click()
        saved("有烟")
        assert len(writes) == 1
        button("更正").click()
        with page.expect_response(
            lambda r: r.request.method == "POST" and r.url == writes[0][0]
        ) as correction:
            button("未见烟").click()
        assert correction.value.ok
        updated = correction.value.json()
        assert updated["id"] == identity and updated["label"] == "clear"
        assert updated["version"] > fresh["version"]
        saved("未见烟")
        page.reload()
        open_task()
        saved("未见烟")
        shot("neighbor-clear.png")
        assert len(writes) == 2 and writes[1][1]["label"] == "clear"
        assert writes[1][1]["version"] == fresh["version"]
        assert writes[1][1]["request_id"] != writes[0][1]["request_id"]
        assert not errors
        browser.close()


if __name__ == "__main__":
    inspect()
