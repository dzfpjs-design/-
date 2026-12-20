"""Later observations on an open incident. All historical inputs stay in a disposable DB."""

from datetime import datetime, timedelta
from email.utils import parsedate_to_datetime
from hashlib import sha256
import json
import os
from pathlib import Path
import subprocess
import sys
import time
from urllib.parse import urlsplit


def _watch():
    from playwright.sync_api import expect, sync_playwright

    url, user, password, directory = json.load(sys.stdin)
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
        (folder / "ready").touch()
        for width, height in ((807, 636), (390, 844)):
            if width == 390:
                page.set_viewport_size(dict(width=width, height=height))
                page.reload()
            expect(fusion).to_contain_text("核查期间卫星发现热异常", timeout=30000)
            assert "卫星热异常" not in "".join(
                fusion.locator("small").all_text_contents()
            )
            detail = evidence.locator("details").filter(has_text="多源观测")
            expect(detail).to_contain_text("核查期间连续 3 次热异常", timeout=25000)
            if not detail.evaluate("d=>d.open"):
                detail.locator("summary").click()
            row = detail.locator(".ia-report").filter(has_text="连续 3 次热异常")
            assert all(
                label in row.inner_text()
                for label in ("葵花九号", "观测", "接收", "JMA / NOAA")
            )
            assert evidence.evaluate("e=>e.scrollWidth<=e.clientWidth+1")
            evidence.screenshot(path=str(folder / f"late-{width}.png"))
        (folder / "checked").touch()
        for _ in range(150):
            if (folder / "revoked").exists():
                break
            page.wait_for_timeout(100)
        assert (folder / "revoked").exists()
        page.reload()
        expect(evidence).to_contain_text("暂无可核对的观测", timeout=12000)
        assert all(
            word not in evidence.text_content()
            for word in ("核查期间", "JMA / NOAA", "热异常")
        )
        assert not errors
        browser.close()


if __name__ == "__main__":
    _watch()
else:
    import pytest
    from sqlalchemy import select
    from sqlalchemy.orm import Session
    from generic_agents import models
    from generic_agents.db import engine
    from tests import test_fire_himawari as origin
    from tests.test_fire_hint_browser import _workbench
    from tests.test_setup_trial import _ok

    @pytest.mark.skipif(
        not (os.getenv("GA_PLAYWRIGHT_PYTHON") and os.getenv("GA_H09_ARCHIVE")),
        reason="Requires Chromium, built UI and the historical H09 pairs",
    )
    def test_late_heat_while_task_open(client, account, monkeypatch, tmp_path):
        archive = Path(os.environ["GA_H09_ARCHIVE"])
        raw = (archive / "grampians.json").read_bytes()
        assert (
            sha256(raw).hexdigest()
            == "448042649e5f74347fc65b87feb82e3c0f1f87841f6dd2c9ddad5bde1afc881c"
        )
        manifest = json.loads(raw)
        scans = manifest["scans"][:3]
        instant = datetime.fromisoformat(scans[0]["slot"]) - timedelta(minutes=22)

        class Clock(datetime):
            @classmethod
            def now(cls, tz=None):
                return instant.astimezone(tz)

        monkeypatch.setattr(models, "datetime", Clock)
        monkeypatch.setattr(
            origin, "POINT", {k: manifest[k] for k in ("latitude", "longitude")}
        )
        app, ws, sensor, grants, body = origin.setup_watch(client)
        task = origin.place_fire(client, app, ws, sensor)
        active = (ws, origin.URL + "/" + app["id"], None, None, None)

        def scan(pair):
            nonlocal instant
            slot = datetime.fromisoformat(pair["slot"])
            instant = slot + timedelta(minutes=20)

            def fetch(at, segment, band):
                assert (at, segment) == (slot, 9)
                ref = pair[f"b{band:02d}"]
                data = (archive / ref["file"]).read_bytes()
                assert sha256(data).hexdigest() == ref["sha256"]
                assert parsedate_to_datetime(ref["modified"]) <= instant
                return data

            monkeypatch.setattr(origin.worker, "fetch", fetch)
            origin.due(ws)
            assert origin.worker.watch_once(ws)
            with Session(engine()) as db:
                receipt = db.scalar(
                    select(origin.Receipt).filter_by(workspace_id=ws, slot=slot)
                )
                assert receipt and receipt.data["pixel"] == manifest["pixel"]
                obs = db.get(origin.Observation, receipt.observation_id)
                fields = obs.data["attributes"]
                for key in (
                    "observed_at",
                    "bt07_k",
                    "bt13_k",
                    "delta_k",
                    "quality",
                    "persistent",
                    "anomaly",
                ):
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
                    for pair in scans:
                        scan(pair)
                    wait_for("checked")
                    _ok(client.put(grants, json=dict(body, version=1, bound=False)))
                    (tmp_path / "revoked").touch()
                    assert proc.wait(timeout=20) == 0
                finally:
                    if proc.poll() is None:
                        proc.kill()
