"""Isolated read-only comparison with fixed historical photos and no application sessions."""
import json
import os
from pathlib import Path
import subprocess
import sys


def browse():
    from playwright.sync_api import expect, sync_playwright
    page_file = Path(os.environ["GA_DUAL_RESULTS"]) / "首分钟位置复核.html"
    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        for w, h in [(1152, 720), (807, 636), (390, 810)]:
            p = browser.new_page(viewport=dict(width=w, height=h))
            errors, requests = [], []
            p.on("pageerror", lambda error: errors.append(str(error)))
            p.on("request", lambda req: requests.append(req.url) if req.url.startswith("http") else None)
            p.route("https://**/*", lambda route: route.abort())
            p.goto(page_file.as_uri())
            def photos():
                p.evaluate("Promise.all([...document.images].map(i=>i.decode()))")
                assert p.evaluate("document.documentElement.scrollWidth<=innerWidth+1")
            photos()
            expect(p.locator("#time")).to_contain_text("格林峰南向")
            expect(p.locator("figure").last).to_contain_text("零点后 60 秒")
            expect(p.locator("#result")).to_contain_text("缺少独立位置标注")
            expect(p.locator("#result")).to_be_in_viewport(ratio=.99)
            p.locator("#zoom").click()
            planes = p.locator(".plane")
            transforms = planes.evaluate_all("els=>els.map(el=>el.style.transform)")
            assert len(transforms) == 2 and transforms[0] == transforms[1] and "scale(4)" in transforms[0]
            if folder:=os.getenv("GA_FIRE_ONSET_SCREENSHOTS"):
                p.screenshot(path=str(Path(folder)/f"first-{w}.png"))
            p.locator("#hide").click()
            expect(p.locator("rect").last).not_to_be_visible()
            p.locator("#hide").click()
            p.locator("#new-both").click()
            photos()
            expect(p.locator("rect")).to_have_count(0)
            expect(p.locator("#result")).to_contain_text("未提示")
            p.locator("#all-both").click()
            expect(p.locator("figure").last.locator("rect")).to_have_count(2)
            p.locator("#next").click()
            expect(p.locator("#photos")).to_have_attribute("data-zoom","false")
            p.locator("#prev").click()
            for group, count in (("首分钟",34),("法国同帧",37),("连续两天新增",3),("起烟前提示",13),("后续补查",3)):
                p.locator("#group").select_option(group)
                expect(p.locator("#count")).to_have_text(f"1 / {count}")
                if group == "法国同帧":
                    expect(p.locator("#original")).to_be_disabled()
                if group == "首分钟" and w == 1152:
                    for i in range(count):
                        p.locator("#seek").evaluate("(s,i)=>{s.value=i;s.dispatchEvent(new Event('input'))}", i)
                        photos()
                        expect(p.locator("figure").last.locator("rect[stroke='#24efcf']")).to_have_count(1)
                photos()
            assert not errors and not requests
            p.close()
        browser.close()


if __name__ == "__main__":
    browse()
else:
    import pytest

    @pytest.mark.skipif(not os.getenv("GA_DUAL_RESULTS"), reason="Opened historical CPU research run only")
    def test_execution_and_first_location_results():
        out = Path(os.environ["GA_DUAL_RESULTS"])
        env = {**os.environ, "PYTHONPATH":"src:."}
        script = """
from pathlib import Path
from scripts.fire_plume_dual_review import build
import sys
root, joint, old, archive, out = map(Path, sys.argv[1:])
result = build(root, joint, old, archive, out)
assert result == (out / '首分钟位置复核.html').read_text(encoding='utf8')
"""
        subprocess.run([env["GA_SMOKE_PYTHON"], "-B", "-c", script, env["GA_FIRE_RESEARCH"],
                        env["GA_FIRE_JOINT_ARCHIVE"], env["GA_DUAL_GRID"],
                        str(Path(env["GA_SAGE_DAYS"]).parent), str(out)], env=env, check=True, timeout=60)
        result=json.loads((out / "score.json").read_bytes())
        assert not result["field_evidence"] and not result["acceptance"] and result["false_alarm_rate"] is None
        methods=result["methods"]
        for arm, extra in [("original",0),("new-near",2),("all-both",1),("new-both",0)]:
            stats=methods[arm]
            assert stats["counts"]["first"]["hits"]==1 and stats["first"]["before_60"]==1
            assert stats["counts"]["before"]["n"]==867 and stats["counts"]["before"]["prompts"]==13
            assert stats["days"]["frames"]==53+extra and stats["days"]["added"]==extra
        assert methods["new-both"]["first"]==dict(before_60=1, early=1, wrong=2, missed=16)
        assert methods["new-both"]["counts"]["france"]["hits"]==1
        assert methods["new-both"]["counts"]["all"]["hits"]==methods["original"]["counts"]["all"]["hits"]==32
        subprocess.run([env["GA_PLAYWRIGHT_PYTHON"], __file__], check=True, timeout=80)
