"""Private QA. Only anonymous frames are fetched, never mark a real verdict or use review state."""

from contextlib import contextmanager
from hashlib import sha256
import json
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory


@contextmanager
def service(python, root, state, collection):
    cmd = [
        python,
        "-B",
        "-m",
        "scripts.fire_blind_server",
        "--root",
        root,
        "--collection",
        collection,
        "--state",
        state,
    ]
    if not state.exists():
        subprocess.run([*cmd, "init"], check=True, stdout=subprocess.DEVNULL)
    proc = subprocess.Popen([*cmd, "serve"], stdout=subprocess.PIPE, text=True)
    try:
        url = proc.stdout.readline().strip()
        assert url.startswith("http://127.0.0.1:")
        yield url
    finally:
        proc.terminate()
        proc.wait(timeout=10)


def run(python, root, collection="projectx"):
    expected = {"projectx": 25, "projectx-followup": 9, "projectx-supplement": 3}[collection]
    from playwright.sync_api import sync_playwright, expect

    os.umask(0o077)
    with TemporaryDirectory() as space, sync_playwright() as engine:
        state = Path(space) / "ephemeral"
        browser = engine.chromium.launch()
        errors = []

        def login(address, role):
            page = browser.new_page(viewport={"width": 807, "height": 636})
            page.on("pageerror", lambda err: errors.append(type(err).__name__))
            page.set_default_timeout(10000)
            page.goto(address)
            page.fill("#key", (state / (role + ".key")).read_text().strip())
            page.click("#login")
            expect(page.locator("#frame")).to_be_visible()
            return page

        with service(python, root, state, collection) as url:
            export = Path(space) / "initial.json"
            subprocess.run(
                [
                    python,
                    "-B",
                    "-m",
                    "scripts.fire_blind_server",
                    "export",
                    "--collection",
                    collection,
                    "--state",
                    state,
                    "--root",
                    root,
                    "--output",
                    export,
                ],
                check=True,
                stdout=subprocess.DEVNULL,
            )
            clips = {row["id"]: row for row in json.loads(export.read_bytes())["cases"]}
            if collection == "projectx-supplement":
                assert len({row["group"] for row in clips.values()}) == 2
                assert sum(len(row["times"]) for row in clips.values()) == 243
            page = login(url, "a")
            expect(page.locator("#count")).to_have_text(f"已完成 0 / {expected}")
            options = page.evaluate("queue.items.map(item=>item.id)")
            assert set(options) == set(clips)
            target = max(options, key=lambda key: len(clips[key]["times"]))
            # Pre-existing drafts must not override the last saved position,
            # even when the random case order happens to put the target first.
            if target == options[0]:
                target = max(options[1:], key=lambda key: len(clips[key]["times"]))
            page.fill("#note", "前一条尚未完成")
            expect(page.locator("#status")).to_have_text("已保存")
            clip = clips[target]
            epochs = clip["times"]
            position = options.index(target)
            if position:
                page.select_option("#cases", str(position))
            page.wait_for_function(
                "id=>item?.id===id && document.getElementById('frame').naturalWidth===1920",
                arg=target,
            )
            assert page.evaluate("Object.keys(item).sort()") == [
                "answer",
                "id",
                "state",
                "times",
                "version",
            ]
            assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
            n = next(
                i
                for i, t in enumerate(epochs)
                if i > len(epochs) // 2 and type(t) is float
            )
            with page.expect_response(
                lambda response: response.url.endswith(f"/{target}/frames/{n}")
            ) as request:
                page.locator("#seek").evaluate(
                    "(el,i)=>{el.value=i;el.dispatchEvent(new Event('input'))}", n
                )
            response = request.value
            assert (
                response.ok
                and sha256(response.body()).hexdigest()
                == clip["source_frames"][n]["jpeg"]
            )
            page.wait_for_function(
                "document.getElementById('frame').naturalHeight === 1008"
            )
            seconds, fraction = divmod(round(epochs[n] * 100), 100)
            stamp = f"{seconds // 60:02}:{seconds % 60:02}.{fraction:02}"
            expect(page.locator("#time")).to_have_text(stamp)
            page.fill("#note", "定位核对")
            expect(page.locator("#status")).to_have_text("已保存")
            page.reload()
            expect(page.locator("#note")).to_have_value("定位核对")
            expect(page.locator("#time")).to_have_text(stamp)
            page.close()

        with service(python, root, state, collection) as url:
            page = login(url, "a")
            expect(page.locator("#note")).to_have_value("定位核对")
            expect(page.locator("#time")).to_have_text(stamp)
            assert page.evaluate("item.id") == target
            # Check each edge in both directions. Includes several views from the same MP4.
            for key in options:
                segment = clips[key]
                for i in (len(segment["times"]) - 1, 0):
                    url_frame = url + f"api/cases/{key}/frames/{i}"
                    result = page.request.get(url_frame, headers={"X-Review-Role": "a"})
                    assert (
                        result.ok
                        and sha256(result.body()).hexdigest()
                        == segment["source_frames"][i]["jpeg"]
                    )
            page.close()
            other = login(url, "b")
            expect(other.locator("#note")).to_have_value("")
            assert other.evaluate("queue.items.every(c=>c.state==='new')")
            other.close()
        browser.close()
        assert not errors
        print(
            json.dumps(
                dict(
                    cases=len(options),
                    edges=2 * len(options),
                    length=len(epochs),
                    middle=n,
                    relative=stamp,
                    restart=True,
                    verdicts=0,
                )
            )
        )


if __name__ == "__main__":
    run(sys.argv[1], Path(sys.argv[2]), *sys.argv[3:])
