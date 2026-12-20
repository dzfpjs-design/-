"""A missed poll, retry, then a later independent automatic alarm on the same clip."""
import json
import os
import sys
import time
from datetime import datetime
from hashlib import sha256
from pathlib import Path


def _browser():
    from playwright.sync_api import expect, sync_playwright

    url, user, password, hashes, destination = json.load(sys.stdin)
    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True)
        page = browser.new_page(viewport=dict(width=807, height=636), locale="zh-CN",
                                timezone_id="Asia/Shanghai")
        page.set_default_timeout(16000)
        errors = []
        page.on("pageerror", lambda exc: errors.append(type(exc).__name__))
        card = page.locator(".iv-camera").first
        receipt = card.locator('[aria-label="复查结果"]')

        def button(name, root=page):
            return root.get_by_role("button", name=name, exact=True)

        def read(img, expected):
            expect(img).to_be_visible()
            actual = img.evaluate("""async image => {
                await image.decode();
                const body = await (await fetch(image.currentSrc)).arrayBuffer();
                const digest = await crypto.subtle.digest('SHA-256', body);
                return Array.from(new Uint8Array(digest), n=>n.toString(16).padStart(2,'0')).join('');
            }""")
            if expected is not None:
                assert actual == expected
            return actual

        def desk():
            button("智能体管理").click()
            button("视频值守").click()
            expect(card).to_contain_text("按需轮询")

        def check(name):
            with page.expect_response(lambda r: r.request.method == "PUT" and r.url.endswith("/video-watch")) as req:
                button(name, card).click()
            assert req.value.ok and req.value.request.post_data_json["action"] == "check"
            expect(receipt).to_have_attribute("data-state", "pending")
            expect(button("复查已安排", card)).to_be_disabled()
            print("pending", flush=True)

        page.goto(url)
        page.locator("input[autocomplete=username]").fill(user)
        page.locator("input[type=password]").fill(password)
        page.locator("form button").first.click()
        desk()
        check("立即复查")
        if hashes is None:
            expect(receipt).to_have_attribute("data-state", "ready", timeout=24000)
            button("查看复查画面", receipt).click()
            digest = read(receipt.locator(".ia-thumb img"), None)
            page.reload()
            desk()
            button("查看复查画面", receipt).click()
            read(receipt.locator(".ia-thumb img"), digest)
            receipt.scroll_into_view_if_needed()
            page.screenshot(path=str(Path(destination) / "wire.png"))
            assert not errors
            browser.close()
            print(digest, flush=True)
            return
        expect(receipt).to_have_attribute("data-state", "failed", timeout=18000)
        expect(receipt.locator("img")).to_have_count(0)
        expect(card.get_by_text("未取到稳定画面，请检查通道", exact=False)).to_have_count(1)
        expect(button("立即复查", card)).to_have_count(0)
        receipt.scroll_into_view_if_needed()
        page.screenshot(path=str(Path(destination) / "retry.png"))
        check("重试复查")
        expect(receipt).to_have_attribute("data-state", "ready", timeout=20000)
        expect(receipt).to_contain_text("未达告警线")
        button("查看复查画面", receipt).click()
        read(receipt.locator(".ia-thumb img"), hashes[0])
        button("放大查看复查原图", receipt).click()
        read(receipt.locator("dialog[open] img"), hashes[0])
        button("关闭大图", receipt).click()
        print("seen", flush=True)
        expect(card.locator(".iv-result .iv-alarm").first).to_be_visible(timeout=25000)
        read(receipt.locator(".ia-thumb img"), hashes[0])
        page.reload()
        desk()
        button("查看复查画面", receipt).click()
        read(receipt.locator(".ia-thumb img"), hashes[0])
        read(card.locator(".iv-result").first.locator(".ia-thumb img"), hashes[1])
        expect(receipt).to_contain_text("未达告警线")
        expect(card.locator(".iv-result").first.locator(".iv-alarm")).to_be_visible()
        assert page.evaluate("document.documentElement.scrollWidth<=innerWidth")
        receipt.scroll_into_view_if_needed()
        page.screenshot(path=str(Path(destination) / "poll.png"))
        assert not errors
        browser.close()


def _reopen():
    import re
    from fastapi.testclient import TestClient
    from sqlalchemy.engine import make_url

    db = make_url(os.environ["GA_DATABASE_URL"])
    assert db.host == "127.0.0.1" and re.fullmatch("ga_test_[0-9a-f]{12}", db.database)
    from generic_agents.api import app

    (user, password, wid), endpoint, receipt, hashes = json.load(sys.stdin)
    with TestClient(app) as client:
        assert client.post("/api/login", json={"username": user, "password": password}).status_code == 200
        client.headers.update({"X-Workspace-ID": wid})
        row, = client.get(endpoint).json()["rows"]
        assert row["recheck"] == receipt and row["latest"]["alarm"]
        for item, digest in zip((receipt, row["frame"]), hashes, strict=True):
            raw = client.get(endpoint + "/" + row["grant_id"] + "/frame/" + item["signal"])
            assert raw.status_code == 200 and sha256(raw.content).hexdigest() == digest


if __name__ == "__main__":
    if sys.argv[1:] == ["--reopen"]:
        _reopen()
    else:
        _browser()
else:
    import subprocess
    import pytest
    from tests.test_fire_hint_browser import _workbench
    from tests.test_industry_video import _station, engine, now, process, worker
    from generic_agents.config import settings

    @pytest.mark.skipif(not all(os.getenv(k) for k in (
        "GA_PLAYWRIGHT_PYTHON", "GA_FIRE_POLL_REPLAY", "GA_SMOKE_PYTHON"
    )), reason="Requires original FIRESENSE photos, local models and a built workbench")
    def test_poll_recheck_in_workbench(client, account, monkeypatch, tmp_path):
        import selectors
        from contextlib import closing

        root = Path(os.environ["GA_FIRE_POLL_REPLAY"])
        hashes = ["a0309d2854ad3003176da11ac0a6364b038483b4fdd12400f55b5217e9f5b5d9",
                  "9dead798681343362b7ecb3123c28aaec5f64c17cdeed2a05a7f6f8c041b3c6c"]
        photos = [(root / ("pos06-" + frame + ".jpg")).read_bytes() for frame in ("21", "144")]
        assert [sha256(p).hexdigest() for p in photos] == hashes

        def offline(*args):
            raise TimeoutError

        def capture(*args):
            args[2]()
            return [(now(), photos.pop(0))]

        with closing(_station(client, account)) as fixture:
            active = next(fixture)
            wid, url, current, change, _ = active
            endpoint = url + "/video-watch"
            with _workbench(active, monkeypatch) as desk, selectors.DefaultSelector() as selector:
                with subprocess.Popen([os.environ["GA_PLAYWRIGHT_PYTHON"], __file__], text=True,
                                      stdin=subprocess.PIPE, stdout=subprocess.PIPE) as browser:
                    browser.stdin.write(json.dumps([desk, *account[:2], hashes, str(tmp_path)]))
                    browser.stdin.close()
                    selector.register(browser.stdout, selectors.EVENT_READ)

                    def wait(state):
                        assert selector.select(timeout=40)
                        assert browser.stdout.readline().strip() == state

                    try:
                        wait("pending")
                        assert current()["requested"]
                        monkeypatch.setattr(worker, "capture", offline)
                        assert worker.watch_once(wid)
                        assert current()["recheck"]["state"] == "failed"
                        wait("pending")
                        assert current()["requested"]
                        monkeypatch.setattr(worker, "capture", capture)
                        assert worker.watch_once(wid)
                        receipt = current()["recheck"]
                        assert receipt["state"] == "ready" and not receipt["alarm"]
                        process(wid)
                        wait("seen")
                        delay = (datetime.fromisoformat(current()["due"]) - now()).total_seconds()
                        assert delay < 12
                        time.sleep(max(0, delay) + .03)
                        assert worker.watch_once(wid)
                        assert current()["latest"]["alarm"] and not photos
                        process(wid)
                        engine().dispose()
                        assert browser.wait(timeout=40) == 0
                    finally:
                        if browser.poll() is None:
                            browser.kill()
            subprocess.run([sys.executable, "-m", "tests.test_fire_poll_recheck_browser", "--reopen"],
                           env={**os.environ, "GA_STORAGE_DIR": str(settings().storage_dir)},
                           text=True, input=json.dumps([account, endpoint, receipt, hashes]),
                           check=True, timeout=40)
            row = current()
            assert change("stop").status_code == 200
            assert client.get(endpoint + "/" + row["grant_id"] + "/frame/" + receipt["signal"]).status_code == 404


    @pytest.mark.skipif(os.getenv("GA_FIRE_RTSP_TRIAL") != "poll-recheck",
                        reason="Requires a local RTSP gateway, FIRESENSE and both smoke models")
    def test_poll_recheck_over_loopback(client, account, monkeypatch, tmp_path):
        """Open the actual RTSP channel after login. No substituted camera or detector."""
        import selectors
        from contextlib import ExitStack
        from tests.test_fire_rtsp_duty import connect, gateway
        from tests.test_setup_trial import _ok

        video = Path(os.environ["GA_FIRE_TEMPORAL"]) / "FIRESENSE" / "pos" / "testpos06.822.avi"
        assert sha256(video.read_bytes()).hexdigest() == (
            "fb28263a6215465aaa617ddc52e4f08d498f37dcbc7a80687282f0722fa4975b"
        )
        for active in _station(client, account):
            wid, url, current, change, _ = active
            endpoint = url + "/video-watch"
            _ok(change("stop"))
            with ExitStack() as stack:
                api, rtsp, names, senders = gateway(stack, [video], tmp_path)
                origins = api + "," + rtsp
                monkeypatch.setenv("GA_MEDIA_ALLOWED_ORIGINS", origins)
                monkeypatch.setattr(settings(), "media_allowed_origins", origins)
                subject = current()["subject"]
                channel = connect(client, url, [subject], names, api, rtsp)[subject]
                _ok(change("stop"))
                row = current()
                choice, = [c for c in row["channels"] if c["id"] == channel]
                body = {key: row[key] for key in ("grant_id", "version", "grant_version")}
                _ok(client.put(endpoint, json=dict(body, action="start", channel_id=channel,
                                                   monitoring_consent=choice["monitoring_consent"])))
                desk = stack.enter_context(_workbench(active, monkeypatch))
                browser = stack.enter_context(subprocess.Popen(
                    [os.environ["GA_PLAYWRIGHT_PYTHON"], __file__], text=True,
                    stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                ))
                stack.callback(lambda: browser.kill() if browser.poll() is None else None)
                browser.stdin.write(json.dumps([desk, *account[:2], None, str(tmp_path)]))
                browser.stdin.close()
                selector = stack.enter_context(selectors.DefaultSelector())
                selector.register(browser.stdout, selectors.EVENT_READ)
                assert selector.select(timeout=40) and browser.stdout.readline().strip() == "pending"
                before = current()
                assert before["requested"] and not before["continuous"]
                assert worker.watch_once(wid)
                engine().dispose()
                stored = current()
                receipt = stored["recheck"]
                assert receipt["state"] == "ready", (receipt["state"], stored["issue"], receipt.get("reason"))
                assert stored["latest"]["count"] == 5 and not stored["issue"]
                assert not stored["latest"]["degraded"] and not stored["requested"]
                assert stored["latest"]["signal"] == receipt["signal"]
                assert datetime.fromisoformat(receipt["at"]) >= datetime.fromisoformat(before["recheck"]["at"])
                image = endpoint + "/" + row["grant_id"] + "/frame/" + receipt["signal"]
                raw = client.get(image)
                assert raw.status_code == 200 and raw.content.startswith(b"\xff\xd8")
                process(wid)
                assert browser.wait(timeout=42) == 0 and senders[0].poll() is None
                assert browser.stdout.readline().strip() == sha256(raw.content).hexdigest()
                _ok(change("stop"))
                assert client.get(image).status_code == 404
