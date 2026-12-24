"""Read-only historical comparison: labels, camera continuity, zoom and navigation."""
import json
import os
from pathlib import Path
import subprocess
import sys


def browser_test():
    from playwright.sync_api import sync_playwright
    target, expected = json.load(sys.stdin)
    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        page=browser.new_page(locale='zh-CN', viewport=dict(width=807,height=636), service_workers='block')
        page.set_default_timeout(6000)
        requests,errors=[],[]
        page.on('pageerror',lambda error:errors.append(type(error).__name__))
        page.on('request',lambda req:requests.append(req.url.split(':')[0]))
        def click(name):
            page.get_by_role('button',name=name,exact=True).click()
        def visible():
            page.wait_for_function("document.querySelector('#image').naturalWidth===3072")
            assert page.evaluate("document.body.scrollWidth===innerWidth && document.body.scrollHeight===innerHeight")
            assert page.locator('#strip .frame').count()==19
            assert page.locator('#strip .frame[aria-pressed=true]').count()==1
        page.goto(target)
        visible()
        for width,height in [(390,844),(1360,830),(807,636)]:
            page.set_viewport_size(dict(width=width,height=height))
            visible()
            assert page.locator('#summary .metric b').all_inner_texts()==['1 / 2','2 / 2']
            click('全图')
            assert page.locator('#zoom').inner_text()=='1.0 ×'
            click('放大')
            assert page.locator('#zoom').inner_text()=='1.5 ×'
            click('缩小')
            click('聚焦位置')
            assert page.locator('#marks .rect').count()==4
            click('公开标注')
            assert page.locator('#marks .rect').count()==2
            click('公开标注')
            click('补充位置')
            assert page.locator('#marks .rect').count()==3
            click('补充位置')
            page.locator('#summary .item').first.click()
            assert page.locator('#marks .on').count()==1
            box=page.locator('#viewport').bounding_box()
            left=page.locator('#scene').bounding_box()['x']
            page.mouse.move(box['x']+60,box['y']+120)
            page.mouse.down()
            page.mouse.move(box['x']+105,box['y']+120)
            page.mouse.up()
            assert page.locator('#scene').bounding_box()['x']>left
            page.keyboard.press('Escape')
            assert page.locator('#marks .on').count()==0
        click('OM 机位')
        assert page.url.endswith('#OM-782~LP-840')
        assert '比 LP 晚30 秒' in page.locator('#label').inner_text()
        page.reload()
        visible()
        assert '比 LP 晚30 秒' in page.locator('#label').inner_text()
        click('LP 机位')
        assert page.url.endswith('#LP-840')
        click('OM 机位')
        click('下一张')
        assert page.url.endswith('#OM-840')
        page.reload()
        visible()
        assert '18:48:35' in page.locator('#label').inner_text()
        page.go_back()
        page.wait_for_function("document.querySelector('#label').innerText.includes('比 LP 晚30 秒')")
        for camera in ('LP','OM'):
            click(camera+' 机位')
            page.locator('#strip .frame').first.click()
            assert page.locator('#prev').is_disabled()
            if camera=='LP':
                click('OM 机位')
                assert '比 LP 晚88 秒' in page.locator('#label').inner_text()
                click('LP 机位')
                assert page.url.endswith('#LP-0')
            for i,entry in enumerate(expected[camera]):
                if i:
                    page.keyboard.press('ArrowRight')
                visible()
                time,labels,regions=entry
                assert page.url.endswith(f'#{camera}-{time}')
                assert page.locator('#marks [data-color=truth]').count()==labels
                assert page.locator('#marks .rect').count()==labels+regions
                assert ('缺少位置标注' in page.locator('#summary').inner_text())==(labels==0)
            assert page.locator('#next').is_disabled()
        assert set(requests) <= {'file','data'} and not errors
        browser.close()


if __name__=='__main__':
    browser_test()
    raise SystemExit


import pytest

pytest.importorskip('numpy')
pytest.importorskip('cv2')
from scripts import fire_springs_review as review, fire_springs_score as evaluation


def frame(t,boxes,group=evaluation.LP):
    return dict(sha=str(t),group=group,stamp=t+123,offset=t,known=False,boxes=boxes)


def test_reference_stops_at_joined_columns_and_keeps_other_position():
    close=[[.25,.6,.28,.62],[.30,.6,.31,.62]]
    separate=[.55,.56,.56,.58]
    a=frame(660,close+[separate])
    b=frame(720,[[.25,.59,.31,.64],separate])
    pairs,counts=evaluation.transitions(dict(a=a,b=b))
    assert counts['ambiguous_combinations']==3
    assert len(pairs)==3 and sum(row['same_plume'] for row in pairs)==1
    assert all(row['b']['index']==1 for row in pairs)


def test_gap_different_camera_and_unknown_annotations_never_create_links():
    box=[[.25,.6,.28,.62]]
    items=[frame(0,None),frame(60,box),frame(180,box),frame(240,None,evaluation.OM)]
    pairs,counts=evaluation.transitions(dict(enumerate(items)))
    assert pairs==[] and counts=={'gap':1,'missing_label':1}


def test_development_viewer_does_not_count_an_unlabelled_frame_as_a_miss():
    item=frame(0,None)
    p=dict(box=[.25,.60,.28,.62],score=.8)
    selection=review.row(item,dict(primary=[],all_strong=[p]))
    assert not selection['labels']
    assert selection['regions'][0]['target'] is None and selection['regions'][0]['overlap'] is None
    with pytest.raises(ValueError,match='Lost original'):
        review.row(item,dict(primary=[p],all_strong=[]))


@pytest.mark.skipif(not all(os.getenv(k) for k in ('GA_SPRINGS_REVIEW','GA_PLAYWRIGHT_PYTHON')),
                    reason='Private historical comparison and Chromium required')
def test_rendered_private_comparison():
    base=Path(os.environ['GA_SPRINGS_REVIEW']).resolve()
    target=base/'烟羽定位对照.html'
    labels=json.loads((base/'springs/source.json').read_bytes())
    predictions=json.loads((base/'springs/selections.json').read_bytes())['predictions']
    expected={'LP':[],'OM':[]}
    for v in labels:
        expected['LP' if v['group']==evaluation.LP else 'OM'].append(
            [v['offset'],len(v['boxes'] or []),len(predictions[v['sha']]['all_strong'])])
    assert [len(v) for v in expected.values()]==[19,19]
    subprocess.run([os.environ['GA_PLAYWRIGHT_PYTHON'],__file__],check=True,timeout=120,
                   input=json.dumps([target.as_uri(),expected]).encode())
