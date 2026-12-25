"""Exercise the offline historical viewer with Chromium; no live workspace is used."""

import argparse
from pathlib import Path
from playwright.sync_api import sync_playwright


def verify(page, path, output):
    errors = []
    page.on('pageerror', lambda exc: errors.append(str(exc)))
    page.on('request', lambda req: errors.append(req.url[:50]) if req.url.startswith('http') else None)
    page.goto(path.as_uri())
    loc = page.locator
    groups = [110, 51, 28, 15, 38, 21, 63, 2]
    assert loc('#filter option').count() == len(groups)
    assert loc('#smoke').is_hidden() and loc('#forest').is_hidden()
    assert loc('#pick option').count() == len(set(loc('#pick').evaluate('(p)=>[...p.options].map(o=>o.value)'))) == 110
    for i, count in enumerate(groups):
        loc('#filter').select_option(str(i))
        assert loc('#pick option').count() == count
        assert loc('#prev').is_disabled()
        loc('#next').click()
        assert loc('#num').inner_text() == '2 / ' + str(count)
        loc('#prev').click()
        if i == 5:
            assert loc('#compare').is_hidden() and not loc('#list button').count()
            assert '未匹配到火点' in loc('#note').inner_text()
            assert not loc('#marks .plume').count()
        elif i == 4:
            assert '未匹配到烟区' in loc('#plume').inner_text()
            assert '不代表无烟' in loc('#hint').inner_text()
        elif i in (1, 2, 3, 7):
            assert loc('#marks .plume').count() > 0
            if i == 7:
                assert page.evaluate('slot + 60 <= current.start + 900')
    loc('#filter').select_option('3')
    for i in range(15):
        loc('#pick').select_option(index=i)
        assert '发现前已有烟区' in loc('#hint').inner_text()
        now = loc('#plume').inner_text()
        loc('#yesterday').click()
        assert now != loc('#plume').inner_text() and loc('#marks .plume').count()
        assert page.evaluate("""current.heat.some(h=>h.t===slot && h.current?.length &&
            h.previous.some(id=>data.layers[id].end<current.start))""")
    loc('#pick').select_option(index=0)
    loc('#now').click()
    for width, height in [(1280, 868), (807, 636), (390, 844)]:
        page.set_viewport_size(dict(width=width, height=height))
        assert page.evaluate('document.documentElement.scrollWidth <= innerWidth')
        page.evaluate('window.scrollTo(0,0)')
        page.evaluate('Promise.all([...document.images].map(i=>i.decode()))')
        page.screenshot(path=output / f'烟区-{width}.png')
    loc('#list button').last.click()
    loc('#yesterday').click()
    loc('#layer').click()
    loc('#pre').click()
    assert loc('#edge').is_hidden() and not loc('#marks path').count()
    assert '火前对照' in loc('#caption').inner_text()
    state = [loc('#plume').inner_text(), page.url, loc('#image').get_attribute('src')]
    page.reload()
    assert state == [loc('#plume').inner_text(), page.url, loc('#image').get_attribute('src')]
    assert loc('#edge').is_hidden() and loc('#yesterday').get_attribute('aria-pressed') == 'true'
    loc('#post').click()
    assert loc('#marks .plume').count()
    loc('#filter').select_option('0')
    assert loc('#now').get_attribute('aria-pressed') == 'true'
    # Check all embedded frames, masks and cross-day overlays, including every
    # pass with no matching outlines, without extracting any images or labels.
    stats = page.evaluate("""async () => {
      let frames=0,passes=0,matched=0,points=0;
      for (const [i,c] of visible.entries()) {
        show(i);
        for (const src of c.assets) {
          const image=new Image(); image.src=src; await image.decode();
          if (image.naturalWidth!==512||image.naturalHeight!==512) throw Error('frame');
          frames++;
        }
        for (const button of el('list').children) {
          button.click();
          const pp=c.heat.filter(h=>h.t===slot&&h.current);
          if (!pp.length) continue;
          points+=pp.length;
          matched+=pp.filter(h=>h.current.length).length;
          for (const mode of ['current','previous']) {
            el(mode==='current'?'now':'yesterday').click();
            const expected=[...new Set(pp.flatMap(h=>h[mode]))].map(k=>c.paths[k]);
            const got=[...el('marks').querySelectorAll('path.plume')];
            if (got.length!==expected.length||got.some((p,j)=>p.getAttribute('d')!==expected[j]||
               p.getBBox().width<=0||p.getBBox().height<=0)) throw Error('outline');
          }
          passes++;
        }
      }
      return [frames,passes,matched,points];
    }""")
    assert stats[0] == 330 and stats[2:] == [631, 2494] and not errors, (stats, errors[:2])
    print('Decoded, passes, matches, points', stats)


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument('page', type=Path)
    cli.add_argument('output', type=Path)
    args = cli.parse_args()
    with sync_playwright() as p:
        browser = p.chromium.launch()
        try:
            ctx = browser.new_context(offline=True)
            verify(ctx.new_page(), args.page.resolve(), args.output)
        finally:
            browser.close()


if __name__ == '__main__':
    main()
