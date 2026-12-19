"""Check a local review on desktop and phone with the browser's network disabled."""

import argparse
from collections import Counter
import json
from pathlib import Path

from playwright.sync_api import sync_playwright, expect


def inspect(file, expected, folder):
    summary = json.loads(expected.read_bytes())["results"]
    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        page = browser.new_page(viewport={"width": 1120, "height": 730}, offline=True)
        errors = []
        page.on("pageerror", lambda error: errors.append(str(error)))
        page.on(
            "request",
            lambda request: errors.append("nonlocal request")
            if not request.url.startswith("file:")
            else None,
        )
        page.goto(file.resolve().as_uri())

        def visible():
            assert not errors, errors[:1]
            page.wait_for_function(
                """()=>[...document.images].every(i=>
                !i.hasAttribute('src') || i.complete && i.naturalWidth>0 && !i.parentNode.hidden)""",
                timeout=5000,
            )
            assert not page.evaluate("document.body.scrollWidth>innerWidth")
            return page.locator("figure").last.locator("img").get_attribute("src")

        def click(selector):
            page.locator(selector).click(timeout=3000)
            return visible()

        first = visible()
        items = page.evaluate("""()=>input.rows.map(r=>({current:r.current,past:r.past,
            choices:Object.fromEntries(Object.entries(r.choices).map(([id,c])=>[id,c.kind]))}))""")
        assert first and len(items) == len({item["current"] for item in items})
        total = summary["timeline"]["inclusive"]
        for method in page.locator("#method option").evaluate_all("opts=>opts.map(o=>o.value)"):
            for kind, series in (("before", summary["timeline"]["earlier"]), ("control", summary["days"])):
                added = 0 if method == "current" else series[method]["added"]
                page.locator("#method").evaluate("(el,value)=>{el.value=value;el.onchange()}", method)
                expect(page.locator(f'#filters button[data-kind="{kind}"]')).to_contain_text(
                    f"{added} / {series['n']}"
                )
            counts = Counter(item["choices"][method] for item in items)
            assert counts["hit"] + counts["miss"] + counts["offset"] == total["n"]
            assert (
                counts["hit"]
                == (total["current"] if method == "current" else total[method]["total"])["correct"]
            )
        assert click("#variants button:nth-child(2)") == first
        images = page.evaluate("""async()=>{
           const paths=[...new Set(input.rows.flatMap(r=>[r.current,r.past]).filter(Boolean))];
           for(let i=0;i<paths.length;i+=8)await Promise.all(paths.slice(i,i+8).map(async path=>{
             const img=new Image();img.src=path;await img.decode();
             if (!img.naturalWidth || !img.naturalHeight)throw Error('missing photo');
           }));
           return paths.length;
        }""")
        folder.mkdir(parents=True, exist_ok=True)
        page.screenshot(path=folder / "full.png")
        click("#zoom")
        page.screenshot(path=folder / "close.png")
        for i in (1, 4, 3, 5, 2):
            assert click(f"#variants button:nth-child({i})") == first
        assert click("#show") == first
        expect(page.locator("#marks")).to_be_hidden()
        click("#show")
        assert click("#next") != first
        assert click("#prev") == first
        click('#filters button[data-kind="offset"]')
        click("#focus")
        page.set_viewport_size(dict(width=390, height=844))
        before = visible()
        page.screenshot(path=folder / "mobile.png", full_page=True)
        page.reload()
        assert visible() == before and page.locator("#category").input_value() == "offset"
        assert page.locator("#zoom").get_attribute("aria-pressed") == "true"
        assert page.locator("#focus").inner_text() == "转到标注"
        page.locator("#method").select_option("current")
        assert visible() == before
        page.locator("#method").select_option("history")
        for field in ("before", "control", "miss", "hit"):
            page.locator("#category").select_option(field)
            visible()
        assert visible() == first
        assert click("#next") != first
        third = click("#next")
        page.reload()
        assert visible() == third
        page.locator("#method").select_option("agreement")
        assert visible() == third
        page.set_viewport_size(dict(width=807, height=636))
        visible()
        page.screenshot(path=folder / "laptop.png", full_page=True)
        browser.close()
        assert not errors, errors[:1]
        print("verified local review", len(items), "pairs", images, "distinct photographs")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("folder", type=Path)
    parser.add_argument("screens", type=Path)
    args = parser.parse_args()
    inspect(args.folder / "首分钟烟羽识别对照.html", args.folder / "outcomes.json", args.screens)
