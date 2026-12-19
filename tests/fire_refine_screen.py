"""Exercise the actual offline review at three screen sizes with all network disabled."""

import argparse
from pathlib import Path
import json

from playwright.sync_api import expect, sync_playwright


def inspect(folder):
    shots = folder / "画面对照"
    shots.mkdir(exist_ok=True)
    scores = json.loads((folder / "results.json").read_bytes())["measurements"]
    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        page = browser.new_page(offline=True, viewport={"width": 1120, "height": 696})
        errors = []
        page.on("pageerror", lambda e: errors.append(str(e)))
        page.on(
            "request",
            lambda req: errors.append("nonlocal")
            if not req.url.startswith("file:")
            else None,
        )
        page.set_default_timeout(8000)
        page.goto((folder / "烟羽位置核对.html").resolve().as_uri())

        def ready():
            page.wait_for_function("""()=>[...document.images].every(el=>!el.hasAttribute('src')||
                el.complete&&el.naturalWidth>0&&!el.parentNode.hidden)""")
            assert not errors, errors[:1]
            assert page.evaluate("document.body.scrollWidth<=innerWidth")
            return page.locator("figure:last-child img").get_attribute("src")

        def shot(name):
            ready()
            assert page.evaluate("document.body.scrollHeight<=innerHeight")
            page.screenshot(path=str(shots / (name + ".png")))

        def click(selector):
            page.click(selector)
            return ready()

        frame = ready()
        expect(page.locator("#result")).to_contain_text("参考时刻")
        counts = page.evaluate("""()=>{
          const sets={};
          for (const m of input.options) {
            const shown=input.rows.map(r=>r.choices[m.key]);
            sets[m.key]=shown.filter(c=>c.kind==='hit').length;
          }
          return sets;
        }""")
        additional = json.loads((folder / "supplement.json").read_bytes())["mps"][
            "counts"
        ]
        scores["inclusive"]["methods"].update(additional["inclusive"]["methods"])
        assert set(counts) == set(scores["inclusive"]["methods"])
        for method, count in counts.items():
            assert scores["inclusive"]["methods"][method]["located"] == count
        # Every issued link points to a decodable local picture. Draw one image at a time to keep full-resolution decodes bounded.
        paths = page.evaluate(
            """async()=>{
            const files=Object.entries(input.media).flatMap(([k,v])=>[k,v.full]);
            const canvas=document.createElement('canvas');
            canvas.width=canvas.height=24;
            const ctx=canvas.getContext('2d',{willReadFrequently:true});
            for(let i=0;i<files.length;i++){
              const img=new Image();
              await new Promise((ok,reject)=>{
                img.onload=ok;img.onerror=()=>reject(Error('cannot load '+i));img.src=files[i]
              });
              if(img.naturalWidth<=0)throw Error('broken image '+i);
              ctx.clearRect(0,0,24,24);
              ctx.drawImage(img,0,0,24,24);
              if(ctx.isContextLost())throw Error('lost canvas at '+i);
              img.removeAttribute('src');
            }
            return files.length;
        }""",
        )
        assert paths > 0
        shot("相邻画面")
        page.select_option("#earlier", "1")
        assert ready() == frame
        expect(page.locator("#pastMarks i")).to_have_count(1)
        air = page.locator(".context").all_text_contents()
        assert len(air) == 2 and air[0] != air[1] and all("风速" in a for a in air)
        shot("全景")
        click("#zoom")
        shot("局部")
        click("#show")
        for sel in ("#pastMarks", "#marks"):
            expect(page.locator(sel)).to_be_hidden()
        click("#show")
        assert click("#full") != frame
        page.reload()
        ready()
        expect(page.locator("#full")).not_to_be_checked()
        expect(page.locator("#earlier")).to_have_value("1")
        assert click("#full") == frame
        page.select_option(
            "#earlier", index=page.locator("#earlier option").count() - 1
        )
        assert ready() == frame
        assert page.locator(".context").last.text_content() == air[1]
        assert click("#next") != frame and click("#prev") == frame
        # A correct location can have different lead-in work under each policy.
        # Count the visible choices while holding the very same frame fixed.
        prior = {}
        for name in counts:
            page.select_option("#method", name)
            assert ready() == frame
            picker = page.locator("#earlier")
            prior[name] = (
                picker.locator("option").count() - 1 if picker.is_visible() else 0
            )
            expected = page.evaluate(
                "(name) => input.rows.find(r => r.current === rows[index].current).choices[name].trail.length",
                name,
            )
            assert prior[name] == expected
        assert prior["monitor_fill"] >= max(prior["history"], prior["monitor_joint"])
        print("Prior pictures by policy", prior)
        page.select_option("#method", "monitor_joint")
        page.select_option("#earlier", "1")
        ready()
        page.set_viewport_size({"width": 390, "height": 844})
        shot("小屏局部")
        click("#zoom")
        shot("小屏全景")
        page.set_viewport_size({"width": 807, "height": 636})
        shot("平板全景")
        page.select_option("#category", "control")
        ready()
        assert "暂无同期" in page.locator(".context").last.text_content()
        page.select_option("#category", "hit")
        assert ready() == frame
        # A failed read must hide the previous frame and its evidence. Retry restores it.
        page.evaluate("""()=>{ const key=rows[index].current;window.fullPath=input.media[key].full;
            input.media[key].full="missing-review-image.png";render(); }""")
        retry = page.locator("figure:last-child .note button")
        expect(retry).to_be_visible()
        expect(page.locator("#marks")).to_be_hidden()
        page.evaluate("()=>input.media[rows[index].current].full=window.fullPath")
        retry.click()
        assert ready() == frame
        assert not errors, errors[:1]
        print(len(counts), "methods", paths, "images")
        browser.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("folder", type=Path)
    inspect(parser.parse_args().folder)
