"""Browser check on the public development gallery produced with --reset."""

import sys
from pathlib import Path
from playwright.sync_api import sync_playwright

where = Path(sys.argv[1]).resolve()
with sync_playwright() as engine:
    browser = engine.chromium.launch()
    page = browser.new_page(viewport={"width": 1280, "height": 816})
    errors = []
    page.on("pageerror", lambda err: errors.append(str(err)))
    page.set_default_timeout(3600)
    page.goto(where.as_uri())
    page.wait_for_function("image && image.complete && image.naturalWidth > 0")

    def read():
        return page.evaluate(
            """() => ({src:image.src,current:idx,boxes:r.arms.map(m=>m.text),table:[...document.querySelectorAll('#body tr')].map(tr=>[...tr.children].slice(1).map(el=>Number(el.textContent)))})"""
        )

    def switch(history):
        page.select_option("#history", index=history)
        return read()

    assert read()["table"] == [[47, 38, 30, 0], [50, 5, 4, 3], [50, 7, 5, 3]]
    page.select_option("#kind", index=2)
    assert page.locator("#which option").count() == 3
    differing = 0
    for i in range(3):
        page.select_option("#which", index=i)
        page.wait_for_function("image.complete && image.naturalWidth > 0")
        a = switch(0)
        assert page.locator(".box.suggest").count() == 1
        b = switch(1)
        assert b["table"] == [[43, 35, 28, 0], [50, 5, 4, 3], [50, 7, 5, 3]]
        assert a["src"] == b["src"] and a["current"] == b["current"]
        assert a["boxes"][1] == b["boxes"][1]
        differing += int(a["boxes"][2] != b["boxes"][2])
        assert page.locator(".box.suggest").count() == 0
        for w, h in [(807, 636), (390, 844), (1280, 816)]:
            page.set_viewport_size({"width": w, "height": h})
            assert page.evaluate("document.documentElement.scrollWidth<=innerWidth"), w
        switch(0)
    assert differing == 1
    page.select_option("#kind", index=1)
    assert page.locator("#which option").count() == 6
    assert read()["table"] == [[4, 1], [6, 0], [6, 1]]
    assert switch(1)["table"] == [[0, 0], [6, 0], [6, 1]]
    page.select_option("#kind", index=0)
    assert page.locator("#which option").count() == 50
    page.locator(".model").nth(2).click()
    assert page.locator(".model").nth(2).get_attribute("aria-pressed") == "true"
    page.select_option("#basis", index=1)
    assert page.evaluate("""async () => {
   let count=0;
   for (const v of data.views) for (const row of v.rows) {
      const p=new Image(); p.src=row.url; await p.decode();
      if(!p.naturalWidth)return false;
      count++;
   }
   return count===208;
 }""")
    assert not errors, errors[:2]
    print(
        "208 public images; all 3 lost prompts, 2 modes, 3 widths; counters checked; no page error"
    )
    browser.close()
