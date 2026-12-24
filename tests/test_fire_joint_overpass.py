"""Public replay and fail-closed timing tests. No held-out or site data."""
from datetime import datetime, timedelta, timezone
from hashlib import sha256
import json
import os
from pathlib import Path
import subprocess
import sys

if __name__ == "__main__":
    from playwright.sync_api import expect, sync_playwright

    folder = Path(sys.argv[1])
    cases = json.loads((folder / "review.json").read_text())["cases"]
    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        for width, height in [(1280, 866), (390, 844)]:
            page = browser.new_page(viewport={"width": width, "height": height}, locale="zh-CN")
            errors = []
            page.on("pageerror", lambda e: errors.append(str(e)))
            page.route("https://**/*", lambda route: route.abort())
            page.goto((folder / "火场观测回看.html").as_uri())
            for event in cases:
                page.get_by_role("button", name=event["name"], exact=True).click()
                expect(page.locator("#sat .lead")).to_have_text("该次未检出热异常")
                assert page.evaluate("document.documentElement.scrollWidth<=innerWidth+1")
                expect(page.locator("#photos figure")).to_have_count(len(event["cameras"]))
                page.locator("#jumps button").last.click()
                expect(page.locator("#sat .lead")).to_have_text("检出热异常")
                expect(page.locator("#sat .tile i:nth-child(5)")).to_have_class("heat")
                page.locator("#prev").click()
                expect(page.locator("#sat .lead")).to_have_text("该次未检出热异常")
                if width==1280:
                    page.screenshot(path=str(folder/(event["name"]+"-before.png")))
                link = page.locator("#early .marks button").filter(has_text="时序").last
                link.click()
                active = page.locator("#photos figure:focus")
                view = event["cameras"][-1]
                t = view["responses"]["temporal"]
                frame, = [r for r in view["frames"] if r["at"] == t]
                expect(active.locator("img")).to_have_attribute("src", frame["file"])
                active.locator("img").evaluate("img=>img.decode()")
                active.get_by_role("button").click()
                large = page.locator("dialog")
                expect(large).to_be_visible()
                expect(large.locator("img")).to_have_attribute("src", frame["file"])
                large.locator("img").evaluate("img=>img.decode()")
                expect(large.locator(".rect").first).to_be_visible()
                page.locator("#boxes").click()
                expect(large.locator(".rect").first).not_to_be_visible()
                page.locator("#boxes").click()
                expect(large.locator(".rect").first).to_be_visible()
                page.locator("#close").click()
                expect(large).not_to_be_visible()
                page.locator("#jumps button").first.click()
                page.screenshot(path=str(folder / f"{event['name']}-{width}.png"),full_page=True)
            assert not errors
            page.close()
        browser.close()
else:
    from types import SimpleNamespace

    import pytest

    from generic_agents.fire_fusion import combine, heat_after, relate
    from scripts import fire_joint_overpass as review
    from scripts.fire_joint_archive import fingerprints
    from tests.test_fire_fusion import _hotspot, NORTH

    @pytest.mark.parametrize("minutes,late", [(14,False),(15,True),(19,True)])
    def test_pass_and_receipt_have_distinct_clocks(minutes, late):
        start = datetime(2026,1,5,2,tzinfo=timezone.utc)
        stamp = start+timedelta(minutes=5)
        received = start+timedelta(minutes=minutes)
        from generic_agents.fire_fusion import project
        item = dict(context=project("thermal_anomaly",_hotspot(stamp),stamp),
                    observed_at=stamp.isoformat(), thermal_received_at=received.isoformat())
        relate(item, NORTH, SimpleNamespace(created_at=start))
        assert item["context_alert"] and item["persistent"]
        assert bool(item.get("thermal_late")) is late
        assert not item.get("thermal_followup")
        assert heat_after(item, stamp+timedelta(minutes=1))
        assert not heat_after(item, received+timedelta(seconds=1))
        result = combine([item], [], None, has_location=True)
        assert bool(result["sources"]) is not late

    def test_creation_time_hides_future_evidence_and_never_interpolates_weather():
        old = dict(start=10,end=80,at=90,kind="quiet")
        hot = dict(start=150,end=220,at=252.5,kind="heat")
        met = [dict(at=110,wind=5,gust=None),dict(at=230,wind=None,gust=16)]
        at = lambda t: review.review_clock([hot,old], met, t)
        assert at(252.49) == dict(satellite=old, weather=met[-1])
        assert at(252.5)["satellite"] == hot and at(852.51)["satellite"] is None
        assert at(1131)["weather"] is None
        assert review.latest([met[-1],dict(met[-1],wind=50)], 230, 900) is None
        assert not review.review_clock([dict(hot,end=280)], [], 260)["satellite"]

    @pytest.mark.parametrize("mask,dqf,kind", [
        (10,0,"heat"),(30,0,"heat"),(32,0,"uncertain"),(15,0,"uncertain"),
        (100,1,"quiet"),(100,2,"gap"),(10,5,"gap"),(120,0,"gap"),(-99,255,"gap")])
    def test_satellite_quality(mask,dqf,kind):
        assert review.classify(mask,dqf) == kind

    def test_archive_rejects_time_swaps_and_changed_bytes(tmp_path):
        with pytest.raises(ValueError):
            review.product_times("OR_ABI-L2-FDCC-M6_G18_s20250071831172_e20250071833545_c20250071830125.nc")
        for name in ["a","b"]:
            (tmp_path / name).write_text(name)
        body = "".join(n+" "+sha256(n.encode()).hexdigest()+"\n" for n in ("a","b"))
        pin = sha256(body.encode()).hexdigest()
        assert len(fingerprints(tmp_path,["a","b"],pin))==2
        with pytest.raises(ValueError):
            fingerprints(tmp_path,["b","a"],pin)
        (tmp_path/"a").write_text("b")
        with pytest.raises(ValueError):
            fingerprints(tmp_path,["a","b"],pin)

    @pytest.mark.skipif(not os.getenv("GA_FIRE_JOINT_ARCHIVE"), reason="Local research archives")
    def test_public_cases_reproduce_and_render(tmp_path):
        folder = Path(os.environ["GA_FIRE_JOINT_ARCHIVE"])
        result = review.run(Path(os.environ["GA_FIRE_RESEARCH"]),folder)
        assert not result["field_evidence"] and result["blind_events"] == 0
        assert review.replay.encode(result) == (folder/"review.json").read_bytes()
        cases = result["cases"]
        assert [e["first_heat"]["at"]-e["registered"] for e in cases] == pytest.approx([252.5,925.3])
        assert [(e["first_heat"]["row"],e["first_heat"]["col"]) for e in cases] == [(587,2050),(582,2067)]
        assert [e["first_heat"]["mw"] for e in cases] == [208.58,218.17]
        frames = [r for e in cases for v in e["cameras"] for r in v["frames"]]
        assert len(frames) == 241
        assert sum(r["smokeynet"] is not None for r in frames) == 238
        assert sum(bool(r["smokeynet"] and r["smokeynet"]["response"]) for r in frames) == 236
        assert sum(bool(r["yolo11n"]["response"]) for r in frames) == 9
        assert sum(bool(r["temporal"]["response"]) for r in frames) == 18
        for case in cases:
            for step in case["steps"]:
                for v,i in zip(case["cameras"],step["views"],strict=True):
                    assert i is None or 0 <= step["at"]-v["frames"][i]["at"] <= 90
                for source in ("weather","satellite"):
                    assert step[source] is None or step[source]["at"]<=step["at"]
        review.render(result,tmp_path)
        assert (tmp_path/"火场观测回看.html").read_bytes() == (folder/"火场观测回看.html").read_bytes()
        subprocess.run([os.environ["GA_PLAYWRIGHT_PYTHON"],__file__,str(folder)],check=True,timeout=65)
