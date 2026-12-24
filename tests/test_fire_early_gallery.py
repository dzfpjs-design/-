"""Read-only browser acceptance on the hash-checked, local, opened early photos."""
import json
import os
from pathlib import Path
import subprocess
import sys


def browser():
    from playwright.sync_api import sync_playwright, expect
    path, expected = json.load(sys.stdin)
    with sync_playwright() as playwright:
        chromium = playwright.chromium.launch()
        page = chromium.new_page(viewport=dict(width=807, height=636), locale="zh-CN")
        page.set_default_timeout(5000)
        errors, network = [], []
        page.on("pageerror", lambda error: errors.append(str(error)))
        page.on("request", lambda request: network.append(request.url.split(":")[0]))
        page.goto(path)
        get = page.locator
        def image():
            assert get("#imageError").is_hidden()
            assert get("canvas").evaluate("""el => new Promise((resolve)=>{
                let tries = 0;
                const check = () => {
                    if(el.getContext('2d').getImageData(el.width/2,el.height/2,1,1).data[3]){
                        resolve(true)
                    } else if (++tries <= 120) requestAnimationFrame(check);
                    else resolve(false)
                }; check()
            })""")
        def layout():
            assert page.evaluate("""() => document.documentElement.scrollWidth <= innerWidth &&
                document.documentElement.scrollHeight <= innerHeight""")
        for name, n in expected.items():
            get("#method").select_option(name)
            expect(get("#total")).to_have_text(f"命中 {n} / 28 组")
        get("#method").select_option("joint")
        get("#filter").select_option("hit")
        assert get("#list button").count() == expected["joint"]
        get("#clock button").filter(has_text="✓").first.click()
        image()
        expect(get("#status")).to_contain_text("命中")
        layout()
        for item in ("#fit", "#focus", "#minus", "#plus", "#truth", "#pred", "#showBox"):
            get(item).click()
        assert get("#pred").is_checked()
        get("#next").click()
        image()
        caption = get("#caption").inner_text()
        page.reload()
        image()
        assert get("#caption").inner_text() == caption and get("#filter").input_value() == "hit"
        get("#filter").select_option("all")
        page.set_viewport_size(dict(width=390, height=844))
        get("#mobile").select_option("27")
        image()
        assert get("#next").is_disabled()
        get("#back").click()
        image()
        assert get("#mobile").input_value() == "26"
        layout()
        page.set_viewport_size(dict(width=1440, height=900))
        get("#filter").select_option("miss")
        assert get("#list button").count() == 28-expected["joint"]
        clocks = 0
        get("#filter").select_option("all")
        for i in range(28):
            get("#list button").nth(i).click()
            for j in range(get("#clock button").count()):
                get("#clock button").nth(j).click()
                image()
                clocks += 1
        layout()
        assert clocks == 49 and not errors and set(network) <= {"file", "data"}
        chromium.close()


if __name__ == "__main__":
    browser()
else:
    import pytest

    @pytest.mark.skipif(not os.getenv("GA_FIRE_EARLY"), reason="Private historical gallery unavailable")
    def test_history_render_and_resume():
        from scripts import fire_early_gallery as gallery
        from scripts.fire_feature_maps import checked
        out = Path(os.environ["GA_FIRE_EARLY"])
        report = json.loads(checked(out/"joint.json", gallery.RESULT))
        counts = {m:report["early"]["60"][m]["hit_groups"] for m in gallery.METHODS}
        path = out/"早期烟羽复核.html"
        checked(path, "5f92c3ec63f92e28597c3ca7ed2db39ab7fa81f29427ee81809e21ba7762aeb2")
        subprocess.run([os.environ["GA_PLAYWRIGHT_PYTHON"],__file__], check=True, timeout=120,
                       input=json.dumps([path.resolve().as_uri(),counts]).encode())
