"""Later observations on an open incident. All historical inputs stay in a disposable DB."""

from datetime import datetime, timedelta
from email.utils import parsedate_to_datetime
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import time
from urllib.parse import urlsplit


def _watch():
    from playwright.sync_api import expect, sync_playwright

    url, user, password, directory, update = json.load(sys.stdin)
    folder = Path(directory)
    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        page = browser.new_page(
            locale="zh-CN",
            viewport={"width": 807, "height": 636},
            service_workers="block",
        )
        page.set_default_timeout(12000)
        page.route(
            "**/*",
            lambda r: r.continue_()
            if urlsplit(r.request.url).netloc == urlsplit(url).netloc
            else r.abort(),
        )
        errors = []
        page.on("pageerror", lambda e: errors.append(type(e).__name__))
        page.goto(url)
        page.locator("input[autocomplete=username]").fill(user)
        page.locator("input[type=password]").fill(password)
        page.locator("form button").first.click()
        evidence = page.locator(".ia-incident-evidence")
        fusion = evidence.locator(".ia-fusion")
        fusion.wait_for()
        assert "核查期间" not in evidence.text_content()
        detail = evidence.locator("details").filter(has_text="多源观测")
        thermal = detail.locator(".ia-report").filter(has_text="葵花九号")
        prior = thermal.filter(has_text="热异常").filter(has_not_text="未发现热异常")
        original = evidence.element_handle()
        (folder / "ready").touch()
        if update:
            expect(fusion).to_contain_text("核查期间卫星发现热异常", timeout=30000)
            expect(prior).to_have_count(update["count"], timeout=25000)
            assert "同一像元" not in fusion.inner_text()
            before = set(prior.locator("time").all_text_contents())
            assert len(before) == update["count"]
            if not detail.evaluate("d=>d.open"):
                detail.locator("summary").click()
            evidence.screenshot(path=str(folder / "before-recheck.png"))
            (folder / "alert-shown").touch()
        for width, height in ((807, 636), (390, 844)):
            if width == 390:
                page.set_viewport_size(dict(width=width, height=height))
                page.reload()
            if update:
                expect(fusion).to_contain_text("同一像元", timeout=30000)
                expect(fusion).to_contain_text("复测")
                expect(fusion).to_contain_text(update["text"])
                expect(fusion.locator("strong")).to_contain_text(re.compile(r"热(源|异常).*核"))
                assert "核查期间卫星发现热异常" not in fusion.inner_text()
                if width == 807:
                    # The original task stays mounted through both automatic polls.
                    assert original.evaluate("e=>e.isConnected")
                expect(prior).to_have_count(update["count"])
                assert set(prior.locator("time").all_text_contents()) == before
                assert all("待复测" not in text for text in prior.all_text_contents())
                row = thermal.filter(has_text=update["text"])
                expect(row).to_have_count(1)
                expect(row).to_contain_text("复测")
                assert row.locator("time").text_content() not in before
            else:
                expect(fusion).to_contain_text("核查期间卫星发现热异常", timeout=30000)
                expect(detail).to_contain_text("核查期间连续 3 次热异常", timeout=25000)
                expect(thermal.nth(1)).to_contain_text("热异常")
                expect(detail).not_to_contain_text("待复测")
                row = detail.locator(".ia-report").filter(has_text="连续 3 次热异常")
            assert "卫星热异常" not in "".join(
                fusion.locator("small").all_text_contents()
            )
            if not detail.evaluate("d=>d.open"):
                detail.locator("summary").click()
            assert all(
                label in row.inner_text()
                for label in ("葵花九号", "观测", "接收", "JMA / NOAA")
            )
            assert evidence.evaluate("e=>e.scrollWidth<=e.clientWidth+1")
            evidence.screenshot(path=str(folder / f"late-{width}.png"))
            if update and update["count"] > 1:
                prior.last.scroll_into_view_if_needed()
                expect(prior.last).to_be_in_viewport(ratio=0.9)
                assert "JMA / NOAA" in prior.last.inner_text()
                evidence.screenshot(path=str(folder / f"earlier-{width}.png"))
        (folder / "checked").touch()
        for _ in range(150):
            if (folder / "revoked").exists():
                break
            page.wait_for_timeout(100)
        assert (folder / "revoked").exists()
        if update:
            expect(evidence).to_contain_text("暂无可核对的观测", timeout=25000)
            expect(detail.locator(".ia-report")).to_have_count(0)
            assert "同一像元" not in evidence.text_content()
        page.reload()
        expect(evidence).to_contain_text("暂无可核对的观测", timeout=12000)
        assert all(
            word not in evidence.text_content()
            for word in ("核查期间", "JMA / NOAA", "热异常", "同一像元", "热源")
        )
        if update:
            evidence.screenshot(path=str(folder / "revoked.png"))
        assert not errors
        browser.close()


if __name__ == "__main__":
    _watch()
else:
    import pytest
    from base64 import b64encode
    from zlib import crc32
    from sqlalchemy import select
    from sqlalchemy.orm import Session
    from generic_agents import fire_hsd, models
    from generic_agents.db import engine
    from tests import test_fire_himawari as origin
    from tests.test_fire_hint_browser import _workbench
    from tests.test_setup_trial import _ok

    requires_capture = pytest.mark.skipif(
        not (os.getenv("GA_PLAYWRIGHT_PYTHON") and os.getenv("GA_H09_ARCHIVE")),
        reason="Requires Chromium, built UI and the historical H09 pairs",
    )

    @requires_capture
    def test_late_heat_while_task_open(client, account, monkeypatch, tmp_path):
        _exercise(client, account, monkeypatch, tmp_path)

    # These are assertions on the extracted fields, never inputs to the worker.
    HOT, CLEAR, SUSPECT = ("usable", True), ("usable", False), ("suspect", None)

    @requires_capture
    @pytest.mark.parametrize("pixel, history, text", [
        ((1685, 4453), (SUSPECT, HOT, CLEAR), "未发现热异常"),
        ((1684, 4454), (HOT, HOT, SUSPECT), "存疑"),
    ], ids=["cooling", "uncertain"])
    def test_nannup_recheck_while_task_open(client, account, monkeypatch, tmp_path, pixel, history, text):
        _exercise(client, account, monkeypatch, tmp_path, pixel, history, text)

    def _exercise(client, account, monkeypatch, tmp_path, pixel=None, history=None, text=None):
        archive = Path(os.environ["GA_H09_ARCHIVE"])
        if pixel:
            raw = (archive / "nannup.json").read_bytes()
            assert sha256(raw).hexdigest() == "b8c7875ec6a1a1a46b3a5b9861835193f8559906ea0d61b7b2e68c9e6ddd4ecb"
        else:
            raw = (archive / "grampians.json").read_bytes()
            assert sha256(raw).hexdigest() == "448042649e5f74347fc65b87feb82e3c0f1f87841f6dd2c9ddad5bde1afc881c"
        manifest = json.loads(raw)
        scans = manifest["scans"][:3]
        instant = datetime.fromisoformat(scans[0]["slot"]) - timedelta(minutes=22)

        class Clock(datetime):
            @classmethod
            def now(cls, tz=None):
                return instant.astimezone(tz)

        monkeypatch.setattr(models, "datetime", Clock)
        if pixel:
            # Different real pixels within the same unmodified full-disk segment.
            lat, lon = fire_hsd._coordinates(*pixel)
            assert fire_hsd._pixel(lat, lon) == pixel
            point = dict(latitude=lat, longitude=lon)
        else:
            point = {k: manifest[k] for k in ("latitude", "longitude")}
        monkeypatch.setattr(origin, "POINT", point)
        app, ws, sensor, grants, body = origin.setup_watch(client)
        task = origin.place_fire(client, app, ws, sensor)
        active = (ws, origin.URL + "/" + app["id"], None, None, None)

        def scan(index, pair):
            nonlocal instant
            slot = datetime.fromisoformat(pair["slot"])
            instant = slot + timedelta(minutes=15 if pixel else 20)

            def fetch(at, segment, band):
                assert (at, segment) == (slot, 9)
                ref = pair[f"b{band:02d}"]
                data = (archive / ref["file"]).read_bytes()
                assert sha256(data).hexdigest() == ref["sha256"]
                if pixel:
                    assert b64encode(crc32(data).to_bytes(4, "big")).decode("ascii") == ref["crc32"]
                assert parsedate_to_datetime(ref["modified"]) <= instant
                return data

            monkeypatch.setattr(origin.worker, "fetch", fetch)
            origin.due(ws)
            assert origin.worker.watch_once(ws)
            with Session(engine()) as db:
                receipt = db.scalar(
                    select(origin.Receipt).filter_by(workspace_id=ws, slot=slot)
                )
                assert receipt and receipt.data["pixel"] == (list(pixel) if pixel else manifest["pixel"])
                assert receipt.data["segment"] == 9
                for band in ("b07", "b13"):
                    assert receipt.data[band + "_sha256"] == pair[band]["sha256"]
                obs = db.get(origin.Observation, receipt.observation_id)
                fields = obs.data["attributes"]
                if pixel:
                    quality, anomaly = history[index]
                    assert fields["quality"] == quality
                    assert fields.get("anomaly") is anomaly
                    assert fields["observed_at"] == receipt.data["observed_at"]
                    assert all(fields[key] == point[key] for key in point)
                else:
                    for key in ("observed_at", "bt07_k", "bt13_k", "delta_k", "quality", "persistent", "anomaly"):
                        assert fields[key] == pair[key]
                job = db.scalar(
                    select(origin.Job.id).filter_by(
                        workspace_id=ws, idempotency_key="extract:" + obs.id
                    )
                )
            assert job and origin.process_once(job, workspace_id=ws, deliver=False)
            engine().dispose()

        def wait_for(flag):
            for _ in range(600):
                if (tmp_path / flag).exists():
                    return
                assert proc.poll() is None, flag
                time.sleep(0.1)
            pytest.fail(flag)

        with _workbench(active, monkeypatch) as desk:
            payload = [
                desk + "&task=" + task.rsplit("/", 1)[1],
                account[0],
                account[1],
                str(tmp_path),
                dict(count=history.count(HOT), text=text) if pixel else None,
            ]
            with subprocess.Popen(
                [os.environ["GA_PLAYWRIGHT_PYTHON"], __file__],
                stdin=subprocess.PIPE,
                text=True,
            ) as proc:
                try:
                    proc.stdin.write(json.dumps(payload))
                    proc.stdin.close()
                    wait_for("ready")
                    for index, pair in enumerate(scans):
                        if pixel and index == 2:
                            wait_for("alert-shown")
                        scan(index, pair)
                    wait_for("checked")
                    _ok(client.put(grants, json=dict(body, version=1, bound=False)))
                    (tmp_path / "revoked").touch()
                    assert proc.wait(timeout=45) == 0
                finally:
                    if proc.poll() is None:
                        proc.kill()
