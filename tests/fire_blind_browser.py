"""Run against a throwaway 21-frame developer MP4. No holdout paths, labels or keys."""

from contextlib import contextmanager
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory
import json
import os
import re
import subprocess
import sys


def review_archive(work):
    from scripts.fire_blind_archive import Archive, Clip
    from tests.test_fire_blind_server import fixture

    original = fixture(work / "clip.mp4")
    ((cid, clip),) = original.clips.items()
    times = original.manifest["cases"][0]["times"].copy()
    # 105.01 - 45.01 can round up. Include +59.99 and +60.00, exclude +60.01.
    times[1:6] = [45.01, 65.07, 105, 105.01, 105.02]
    cases = [{**original.manifest["cases"][0], "times": times}]
    key = sha256(json.dumps([clip.digest, cases]).encode()).hexdigest()
    marked = Clip(clip.path, clip.digest, tuple(clip.epochs[0] + t for t in times))
    if (work / "after.mp4").is_file():
        from scripts.fire_boundary_review import BoundaryArchive, Window
        after = work / "after.mp4"
        first = Clip(marked.path, marked.digest, marked.epochs[:2])
        second = Clip(after, sha256(after.read_bytes()).hexdigest(), marked.epochs[2:])
        frames = tuple((part, i) for part in (first, second) for i in range(len(part.epochs)))
        identity = sha256((first.digest + second.digest).encode()).hexdigest()
        key = sha256(json.dumps([identity, cases]).encode()).hexdigest()
        return BoundaryArchive(dict(seal=key, cases=cases), {cid: Window(identity, marked.epochs, frames)})
    return Archive(dict(seal=key, cases=cases), {cid: marked})


def serve(work):
    from scripts.fire_blind_server import ReviewServer, credentials, provision, reopen

    archive = review_archive(work)
    state = work / "records"
    if state.exists():
        store = reopen(state, archive)
    else:
        store = provision(state, os.urandom(32), archive)
    with ReviewServer(archive, store, credentials(state)) as server:
        print("http://" + server.host + "/", flush=True)
        server.serve_forever()


def verify(work):
    from scripts.fire_blind_server import provision, reopen

    archive = review_archive(work)
    state = work / "records"
    store = reopen(state, archive)
    provision(work / "backup", (state / "mapping").read_bytes(), archive, store)
    data = archive.snapshot(store)
    assert data == archive.snapshot(reopen(work / "backup", archive))
    row = data["cases"][0]
    assert row["decision"] == "adjudicated" and row["answer"]["verdict"] == "uncertain"
    assert (
        row["first_visible_epoch"] is None
        and not data["acceptance"]
        and not data["field_evidence"]
    )
    a = row["reviews"]["a"]["answer"]
    assert (
        a["note"] == "路边下方"
        and a["first"] == 1
        and a["last_clear"] == 0
        and len(a["boxes"]) == 1
    )
    assert all(
        abs(x - y) < 0.01 for x, y in zip(a["boxes"][0], [0.51, 0.76, 0.81, 0.996])
    )
    smoke, clear, unsure = a["followup"]
    assert smoke["frame"] == 2 and smoke["verdict"] == "smoke"
    assert len(smoke["boxes"]) == 1
    assert all(
        abs(x - y) < 0.01 for x, y in zip(smoke["boxes"][0], [0.25, 0.31, 0.61, 0.55])
    )
    assert clear == dict(frame=3, verdict="clear", boxes=[])
    assert unsure == dict(frame=4, verdict="uncertain", boxes=[])
    assert set(range(5)).issubset(a["seen"])
    assert row["reviews"]["b"]["answer"]["verdict"] == "clear"
    for role in ("b", "judge"):
        assert row["reviews"][role]["answer"]["seen"] == list(range(21))


@contextmanager
def service(python, work):
    proc = subprocess.Popen(
        [python, "-m", "tests.fire_blind_browser", "serve", work],
        stdout=subprocess.PIPE,
        text=True,
    )
    try:
        url = proc.stdout.readline().strip()
        assert url.startswith("http://127.0.0.1:")
        yield url
    finally:
        proc.terminate()
        proc.wait(timeout=10)


def exercise(python, media, shots):
    from playwright.sync_api import sync_playwright, expect

    with TemporaryDirectory() as temp, sync_playwright() as engine:
        work = Path(temp)
        shots.mkdir(parents=True, exist_ok=True)
        if media.is_dir():
            for name in ("clip.mp4", "after.mp4"):
                (work / name).write_bytes((media / name).read_bytes())
        else:
            (work / "clip.mp4").write_bytes(media.read_bytes())
        browser = engine.chromium.launch()
        errors = []

        def login(url, role):
            page = browser.new_page(viewport={"width": 1280, "height": 760})
            page.on("pageerror", lambda error: errors.append(str(error)))
            page.set_default_timeout(5500)
            page.goto(url)
            page.fill("#key", (work / "records" / (role + ".key")).read_text().strip())
            page.click("#login")
            expect(page.locator("#frame")).to_be_visible()
            assert page.locator("#frame").evaluate("v=>v.naturalWidth") > 0
            return page

        def snap(page, name):
            assert page.evaluate("document.documentElement.scrollWidth<=innerWidth")
            page.screenshot(path=str(shots / (name + ".png")))

        def fill_gaps(page):
            action = page.locator("#submit")
            expect(action).to_contain_text("漏看")
            action.click()
            expect(page.locator("#modal")).not_to_be_visible()
            expect(page.locator("#frame")).to_be_visible()
            if page.locator("#play").text_content() == "播放":
                page.click("#play")
            expect(action).to_have_text("提交复核", timeout=24000)
            expect(action).to_be_enabled(timeout=12000)

        def submit(page):
            page.click("#submit")
            page.click("#confirm")
            expect(page.locator("#count")).to_contain_text("1 / 1")

        with service(python, work) as url:
            a = login(url, "a")
            expect(a.locator("#seenCount")).to_contain_text("1 帧")
            a.click("#last")
            a.click("#forward")
            a.click("#first")
            box = a.locator("#frame").bounding_box()

            def point(x, y):
                a.mouse.move(box["x"] + box["width"] * x, box["y"] + box["height"] * y)

            point(0.51, 0.76)
            a.mouse.down()
            point(0.81, 0.996)
            a.mouse.up()
            expect(a.locator("#boxes rect")).to_have_count(1)
            expect(a.locator("#status")).to_have_text("已保存")

            # A server restart invalidates the session. A different reader must
            # never inherit the pending edit, even when using this very tab.
            a.context.clear_cookies()
            a.fill("#note", "尚未确认的修改")
            expect(a.locator("#key")).to_be_visible()
            expect(a.locator("#note")).to_have_value("")
            a.fill("#key", (work / "records" / "b.key").read_text().strip())
            a.click("#login")
            expect(a.locator("#loginError")).to_contain_text("原复核身份")
            expect(a.locator("#note")).to_have_value("")
            a.fill("#key", (work / "records" / "a.key").read_text().strip())
            a.click("#login")
            expect(a.locator("#note")).to_have_value("尚未确认的修改")
            expect(a.locator("#retry")).to_be_visible()
            a.click("#retry")
            expect(a.locator("#status")).to_have_text("已保存")
            a.reload()
            expect(a.locator("#note")).to_have_value("尚未确认的修改")

            stale = login(url, "a")
            expect(stale.locator("#boxes rect")).to_have_count(1)

            # Lose an acknowledgement *after* the database transaction commits.
            def drop(route):
                if route.request.method == "POST":
                    assert route.fetch().ok
                    route.abort()
                else:
                    route.continue_()

            a.route("**/api/cases/*", drop)
            a.fill("#note", "路边下方")
            expect(a.locator("#retry")).to_be_visible()
            a.unroute("**/api/cases/*", drop)
            a.click("#retry")
            expect(a.locator("#status")).to_have_text("已保存")
            stale.fill("#note", "其他窗口的旧稿")
            expect(stale.locator("#reload")).to_be_visible()
            stale.click("#reload")
            stale.click("#confirm")
            expect(stale.locator("#note")).to_have_value("路边下方")
            stale.close()
            a.reload()
            expect(a.locator("#note")).to_have_value("路边下方")
            expect(a.locator("#boxes rect")).to_have_count(1)
            a.close()
        with service(python, work) as url:
            a = login(url, "a")
            expect(a.locator("#note")).to_have_value("路边下方")
            expect(a.locator("#boxes rect")).to_have_count(1)
            a.click("#compare")
            expect(a.locator("#referenceView img")).to_be_visible()
            a.click("#zoomIn")
            a.click("#fit")
            snap(a, "双帧复核")
            a.click("#compare")
            a.set_viewport_size({"width": 807, "height": 636})
            snap(a, "窄屏复核")
            expect(a.locator("#followCount")).to_have_text("待判 3 / 3")
            expect(a.locator("#followFrame option")).to_have_count(4)
            expect(a.locator("#submit")).to_have_text("判断后续画面")
            a.click("#submit")
            expect(a.locator("#time")).to_have_text("01:05.07")
            expect(a.locator("#boxes rect")).to_have_count(0)
            expect(a.locator("#submit")).to_be_disabled()
            a.click('[data-choice="smoke"]')
            expect(a.locator("#submit")).to_be_disabled()
            box = a.locator("#frame").bounding_box()
            point(0.25, 0.31)
            a.mouse.down()
            point(0.61, 0.55)
            a.mouse.up()
            expect(a.locator("#boxes rect")).to_have_count(1)
            expect(a.locator("#followCount")).to_have_text("待判 2 / 3")
            a.click('[data-choice="clear"]')
            a.click("#cancel")
            expect(a.locator("#boxes rect")).to_have_count(1)
            a.click("#first")
            expect(a.locator("#promptBody")).to_contain_text("后续")
            a.click("#cancel")
            expect(a.locator("#gotoFirst")).to_have_text("00:45.01")
            a.click("[name=verdict][value=clear]")
            expect(a.locator("#promptBody")).to_contain_text("后续")
            a.click("#cancel")
            expect(a.locator("#status")).to_have_text("已保存")
            a.reload()
            expect(a.locator("#followFrame")).to_have_value("2")
            expect(a.locator("#boxes rect")).to_have_count(1)
            expect(a.locator("#boxes rect")).to_have_attribute(
                "x", re.compile(r"0\.2[45]")
            )
            a.set_viewport_size({"width": 390, "height": 844})
            expect(a.locator("#submit")).to_be_in_viewport(ratio=1)
            snap(a, "后续画面")
            a.select_option("#followFrame", "4")
            expect(a.locator("#time")).to_have_text("01:45.01")
            a.click('[data-choice="uncertain"]')
            expect(a.locator("#followCount")).to_have_text("待判 1 / 3")
            expect(a.locator("#status")).to_have_text("已保存")
            a.close()
        with service(python, work) as url:
            a = login(url, "a")
            expect(a.locator("#followFrame")).to_have_value("4")
            expect(a.locator('[data-choice="uncertain"]')).to_have_attribute(
                "aria-pressed", "true"
            )
            a.click("#nextPending")
            expect(a.locator("#time")).to_have_text("01:45")
            a.click('[data-choice="clear"]')
            expect(a.locator("#followCount")).to_have_text("已完成 3 帧")
            expect(a.locator("#submit")).to_have_text("提交复核")
            a.click("#gotoFirst")
            expect(a.locator("#boxes rect")).to_have_attribute(
                "x", re.compile(r"0\.5[01]")
            )
            submit(a)
            a.select_option("#followFrame", "2")
            expect(a.locator("#frameChoice")).not_to_be_visible()
            expect(a.locator("#draw")).not_to_be_visible()
            expect(a.locator("#boxes rect")).to_have_count(1)
            a.click("#logout")
            expect(a.locator("#key")).to_be_visible()
            a.close()
            b = login(url, "b")
            expect(b.locator("#note")).to_have_value("")
            expect(b.locator("#opinions article")).to_have_count(0)
            expect(b.locator("#follow")).not_to_be_visible()
            expect(b.locator("#followFrame option")).to_have_count(0)
            expect(b.locator("#seenCount")).to_contain_text("1 帧")
            b.route(
                "**/frames/1", lambda route: route.fulfill(status=503, body=""), times=1
            )
            b.click("#forward")
            expect(b.locator("#view .notice button")).to_be_visible()
            expect(b.locator("#seenCount")).to_contain_text("1 帧")
            expect(b.locator("#submit")).to_be_disabled()
            b.click("#view .notice button")
            expect(b.locator("#seenCount")).to_contain_text("2 帧")
            b.locator("#seek").press("End")
            expect(b.locator("#seenCount")).to_contain_text("3 帧")
            b.check("[name=verdict][value=clear]")
            fill_gaps(b)
            submit(b)
            b.close()
            judge = login(url, "judge")
            expect(judge.locator("#opinions article")).to_have_count(2)
            judge.locator("#opinions article").first.locator("button").first.click()
            expect(judge.locator("#boxes rect")).to_have_count(1)
            expect(judge.locator("#frame")).to_be_visible()
            judge.locator("#opinions button").filter(has_text="01:05.07").click()
            expect(judge.locator("#time")).to_have_text("01:05.07")
            expect(judge.locator("#boxes rect")).to_have_attribute(
                "x", re.compile(r"0\.2[45]")
            )
            expect(judge.locator("#seenCount")).to_contain_text("1 帧")
            snap(judge, "分歧裁定")
            judge.locator("#view").click()
            judge.check("[name=verdict][value=uncertain]")
            fill_gaps(judge)
            submit(judge)
            judge.close()
        assert not errors, errors
        browser.close()
        subprocess.run(
            [python, "-m", "tests.fire_blind_browser", "verify", work], check=True
        )
        print(
            "Browser, lost response, reload, process restart, isolation, adjudication and backup passed."
        )


if __name__ == "__main__":
    if sys.argv[1] == "serve":
        serve(Path(sys.argv[2]))
    elif sys.argv[1] == "verify":
        verify(Path(sys.argv[2]))
    else:
        exercise(sys.argv[1], Path(sys.argv[2]), Path(sys.argv[3]))
