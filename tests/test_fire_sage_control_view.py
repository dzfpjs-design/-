"""Private archive checks. No service, notification, operational observation or blind data."""
import json
import os
from pathlib import Path
import subprocess
import sys


def browser():
    from playwright.sync_api import expect, sync_playwright
    output = Path(os.environ["GA_SAGE_CONTROL"])
    with sync_playwright() as pw:
        b = pw.chromium.launch()
        for width, height in [(1160, 800), (390, 760)]:
            p = b.new_page(viewport=dict(width=width, height=height))
            errors = []
            p.on("pageerror", lambda e: errors.append(str(e)))
            p.route("https://**/*", lambda route: route.abort())
            p.goto((output / "烟羽位置对照.html").as_uri())
            state = p.evaluate("JSON.parse(document.getElementById('data').textContent)")
            assert len(state["frames"]) == 612 + 97
            groups = p.locator("#section option").all_text_contents()
            assert len(groups) == 9
            for i, n in enumerate([33, 104, 188, 12, 37, 80, 79, 79, 97]):
                p.locator("#section").select_option(str(i))
                expect(p.locator("#count")).to_have_text(f"1 / {n}")
                p.locator("#image img").evaluate("i=>i.decode()")
                assert p.evaluate("document.documentElement.scrollWidth <= innerWidth+1")
                if i == 4:
                    p.locator("#new").click()
                    expect(p.locator("#result")).to_contain_text("缺少上一次配对结果")
                if i == 8:
                    expect(p.locator("#still")).to_be_disabled()
                    expect(p.locator("#new")).to_have_attribute("aria-pressed", "true")
                    expect(p.locator("#loc")).to_contain_text("当地时间")
                    assert p.locator("#inner .grid").count()
                    if folder := os.environ.get("GA_FIRE_ONSET_SCREENSHOTS"):
                        p.screenshot(path=str(Path(folder) / f"added-{width}.png"))
                if i == 5:
                    p.locator("#seek").evaluate("i=>{i.value=40;i.dispatchEvent(new Event('input'))}")
                    expect(p.locator("#exposure")).to_have_text("零点后 60 秒")
                    expect(p.locator("#result")).to_contain_text("无位置标注")
                    expect(p.locator("#inner .truth")).to_have_count(0)
                    assert p.locator("#inner .grid").count()
                    p.locator("#image img").evaluate("i=>i.decode()")
                    expect(p.locator("#image img")).to_have_attribute("alt", "格林峰南向 2025-01-07 18:26:32")
            p.locator("#section").select_option("0")
            ca = [v for v in state["frames"] if v["section"] == "首分钟"]
            index, frame = next((i, f) for i,f in enumerate(ca) if f["actual"] and f["still"] and f["new"] is not None)
            p.locator("#seek").evaluate("(i,n)=>{i.value=n;i.dispatchEvent(new Event('input'))}", index)
            for mode in ("actual", "still", "new"):
                p.locator("#"+mode).click()
                expect(p.locator("#inner .grid")).to_have_count(len(frame[mode]))
                expect(p.locator("#inner .truth")).to_be_visible()
                expect(p.locator("#inner img")).to_have_attribute("src", frame["current"])
            p.locator("#actual").click()
            p.locator("#zoom").click()
            transform = p.locator("#inner").evaluate("x=>x.style.transform")
            assert "scale(4)" in transform
            p.locator("#switch").click()
            expect(p.locator("#inner img")).to_have_attribute("src", frame["previous"])
            p.locator("#inner img").evaluate("i=>i.decode()")
            assert p.locator("#inner").evaluate("x=>x.style.transform") == transform
            expect(p.locator("#result")).to_contain_text("虚线")
            p.locator("#toggle").click()
            expect(p.locator("#inner .truth")).not_to_be_visible()
            p.locator("#switch").click()
            p.locator("#toggle").click()
            p.locator("#inner img").evaluate("i=>i.decode()")
            if folder := os.environ.get("GA_FIRE_ONSET_SCREENSHOTS"):
                p.screenshot(path=str(Path(folder) / f"compare-{width}.png"))
            p.locator("#next").click()
            expect(p.locator("#image")).to_have_attribute("data-zoom", "false")
            assert not errors
            p.close()
        b.close()


if __name__ == "__main__":
    browser()
else:
    import pytest
    pytest.importorskip("numpy")
    pytest.importorskip("PIL")
    from scripts import fire_sage_control_days as days, fire_sage_control_view as view

    def test_never_merge_across_missing_history_days_or_an_existing_prompt():
        pairs, saved, base, grids = [], [], [], {}
        for n, (group, hit) in enumerate([("A", False), ("A", True), ("A", True), ("A", True),
                                         ("B", False), ("B", True)]):
            now = dict(group=group, stamp=n*60, digest=str(n))
            prev = pairs[-1][1] if n not in (0, 4) else None
            pairs.append((None, now, prev))
            saved.append(dict(key=str(n), paired=prev is not None))
            base.append(dict(dual=n == 2))
            if hit:
                grids[str(n)] = {4}
        result = days.count(pairs, saved, base, grids)
        assert result["eligible"] == 2 and result["paired"] == 4
        assert result["methods"]["new"] == dict(added=2, frames=3, spans=2, new_spans=1)
        assert result["methods"]["all"]["frames"] == 4

    @pytest.mark.skipif(not os.getenv("GA_SAGE_CONTROL"), reason="Local research checks only")
    def test_reproduce_locked_photo_and_viewport_results():
        output = Path(os.environ["GA_SAGE_CONTROL"])
        page = view.build(Path(os.environ["GA_FIRE_RESEARCH"]), Path(os.environ["GA_FIRE_JOINT_ARCHIVE"]),
                          output, Path(os.environ["GA_SAGE_DAYS"]))
        assert page == (output / "烟羽位置对照.html").read_text(encoding="utf8")
        summary = json.loads((output / "summary.json").read_bytes())
        assert summary["joint_before"]["peak_still"] == 114
        assert summary["ca_first"]["actual"]["centers"] == 15
        assert summary["ca_first"]["residual"]["centers"] == 0
        matched = json.loads((output / "matched.json").read_bytes())
        assert matched["first"]["count"] == 32 and matched["first"]["assisted"]["centers"] == 12
        assert matched["before"]["assisted"]["responses"] == 5
        subprocess.run([os.environ["GA_PLAYWRIGHT_PYTHON"], __file__], check=True, timeout=55)

    @pytest.mark.skipif(not os.getenv("GA_SAGE_CONTROL"), reason="Two opened development days only")
    def test_reproduce_complete_day_workload():
        output, root = Path(os.environ["GA_SAGE_CONTROL"]), Path(os.environ["GA_FIRE_RESEARCH"])
        pairs, saved, baseline = days.inputs(root, Path(os.environ["GA_SAGE_DAYS"]))
        grids = days.recover(root, output, pairs, saved, 0)
        result = days.count(pairs, saved, baseline, grids)
        assert result == json.loads((output / "day-summary.json").read_bytes())
        assert result["false_alarm_rate"] is None and not result["field_evidence"]
        assert result["methods"]["new"] == dict(frames=150, added=97, spans=15, new_spans=12)
