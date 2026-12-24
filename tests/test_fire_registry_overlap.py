"""Spatial alternatives must not be turned into independent fire labels."""
import json
import os
from pathlib import Path
import subprocess
import sys


def browser():
    from playwright.sync_api import expect, sync_playwright
    path = Path(sys.argv[1])
    synthetic = sys.argv[2]=='synthetic'
    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True)
        for width in (390,807,1280):
            page = browser.new_page(viewport=dict(width=width,height=790),locale="zh-CN")
            page.set_default_timeout(4000)
            errors,requests = [],[]
            page.on("pageerror",lambda exc:errors.append(type(exc).__name__))
            page.on("request",lambda r:requests.append(r.url))
            page.goto(path.as_uri())
            def tab(label):
                page.locator("nav button").filter(has_text=label).click()
            def no_overflow():
                assert page.evaluate("document.documentElement.scrollWidth<=innerWidth+1")
                assert page.locator("article").evaluate("e=>e.scrollWidth<=e.clientWidth+1")
            entries = page.locator("#list button")
            expect(entries).to_have_count(2 if synthetic else 8)
            expect(page.locator("#sheet")).to_contain_text("画面重叠")
            old = page.locator("#number").inner_text()
            page.locator("#sheet .row button.link").first.click()
            new = page.locator("#number").inner_text()
            assert old!=new
            page.reload()
            expect(page.locator("#number")).to_have_text(new)
            no_overflow()
            if synthetic:
                tab("查看有缺口")
                expect(entries).to_have_count(2)
                for text in ("3 / 60 张","0 / 60 张","首个缺口"):
                    expect(page.locator("#sheet")).to_contain_text(text)
                tab("多个标记框")
                expect(entries).to_have_count(1)
                assert not page.evaluate("window.untrusted")
            else:
                tab("新增线索")
                expect(entries).to_have_count(4)
                for i in range(4):
                    entries.nth(i).click()
                    expect(page.locator("#sheet")).to_contain_text("新增线索")
                    no_overflow()
                entries.first.click()
                buttons = page.locator("#view button")
                assert buttons.count()>=2
                buttons.last.click()
                expect(buttons.last).to_have_attribute("aria-pressed","true")
                page.reload()
                expect(page.locator("#view button").last).to_have_attribute("aria-pressed","true")
                tab("同期缺坐标")
                expect(entries).to_have_count(20)
                expect(page.locator("#sheet")).to_contain_text("原位置待核")
                page.locator("#search").fill(page.locator("#number").inner_text().split()[1])
                expect(entries).to_have_count(1)
            page.locator("#search").fill("not-a-station-0000")
            expect(page.locator("#empty")).to_be_visible()
            page.locator("#reset").click()
            expect(entries).to_have_count(3 if synthetic else 177)
            no_overflow()
            assert not errors and all(url==path.as_uri() for url in requests)
            page.close()
        browser.close()


if __name__=="__main__":
    browser()
else:
    import pytest

    from scripts import fire_boundary_review as boundary
    from scripts import fire_registry_overlap as study
    from scripts.fire_registry_report import display_data, render
    from tests.test_fire_registry_coverage import A, B, C, VIEWS, CLOCK, _snapshot

    def source(key, stamp, point=(117,24.05), mapped=(117,24.05), stop=None):
        return dict(start=stamp, stop=stop, original_end=stop, added=False,
                    name="site",number=key[:5]+'-'+key[-2:],initial=point,mapped=mapped)

    def position(row, **kw):
        view = dict(row, kind="boundary",camera="ridge",block="cluster",station_lat=24,
                    station_lon=117,center_deg=356,hfov=20,other=[],unplaced=[],
                    reported=row["epochs"][30])
        view.update(kw)
        return view

    def test_exact_clock_wraparound_and_earlier_unlocated_rivals():
        v=position(VIEWS[-1])
        t, end = CLOCK[0]*1000,CLOCK[59]*1000
        catalog = {A:source(A,v["reported"]*1000),B:source(B,t-study.DAY_MS,(None,24)),
                   C:source(C,end,(116,24)), "d":source("d",end+1),
                   "e":source("e",t-1000,stop=t-1),"f":source("f",t-study.DAY_MS-1),
                   "g":source("g",t-1000,stop=t)}
        results = study.inspect_view(v,catalog)
        rivals = {r["uid"]:r for r in results["rivals"]}
        assert rivals.keys()=={B,C,"g"}
        assert rivals[B]["prior"] and rivals[B]["initial"]["position"]=="unknown"
        assert rivals[B]["mapped"]["offset"]==4 and rivals[B]["possible"]
        assert rivals[C]["initial"]["position"]=="far" and rivals[C]["possible"]
        assert study.direction(v,117,24)["position"]=="at_camera"
        assert study.direction(v,117.03,24.05)["position"]=="side"
        with pytest.raises(ValueError):
            study.direction(v,float("nan"),24)

    def test_preserve_original_ambiguity_and_report_cross_group_link():
        views=[position(v) for v in VIEWS]
        views[1].update(block="different",unplaced=["x"])
        catalog={v["uid"]:source(v["uid"],v["reported"]*1000) for v in views}
        catalog["x"]=source("x",CLOCK[10]*1000,(0,None),(116,24))
        result=study.inventory(views,catalog)
        assert result["summary"]["mapped"]=={"far":1}
        assert result["links"] and result["summary"]["groups"]==2
        assert result["independent_fires"] is None and not result["acceptance"]
        assert result["views"][1]["unplaced"]==["x"]
        with pytest.raises(ValueError):
            study.inspect_view(dict(views[1],unplaced=[A]),catalog)

    def test_no_silent_replacement_on_time_or_identifier_change():
        record=dict(UniqueFireIdentifier="id",InitialLatitude=24,InitialLongitude=117,
                    IsValid=1,IsQuarantined=0,IsCpxChild=0,CpxID=None,FireDiscoveryDateTime=1001,
                    FireOutDateTime=None,IncidentTypeCategory="WF")
        feature=dict(attributes=record,geometry=dict(x=117,y=24))
        for change in (dict(UniqueFireIdentifier="different"),dict(FireDiscoveryDateTime=1002),
                       dict(InitialLongitude=None)):
            with pytest.raises(ValueError):
                study.candidate(feature,dict(record,**change))
        with pytest.raises(ValueError):
            study.candidate(dict(feature,attributes=dict(record,IsQuarantined=1)))
        old=dict(record,FireOutDateTime=2001)
        assert study.candidate(feature,old)["original_end"]==2001

    def synthetic(tmp_path,monkeypatch):
        rows=[position(v) for v in VIEWS]
        catalog={v["uid"]:source(v["uid"],v["reported"]*1000) for v in rows}
        catalog[A]["name"]="</script><script>window.untrusted=1</script>"
        data=study.inventory(rows,catalog)
        snapshot=_snapshot([0,1,2],[0,1,2],True)
        path=tmp_path/"closed.json"
        pin=study.freeze(path,snapshot)
        monkeypatch.setattr(boundary,"BINDING",study.digest("synthetic"))
        monkeypatch.setattr(boundary,"SHAPE",(2,1))
        with pytest.raises(ValueError):
            study.after_review(data,path,"0"*64)
        study.after_review(data,path,pin)
        return data

    def test_closed_review_keeps_receipt_separate_from_custodian_page(tmp_path,monkeypatch):
        data=synthetic(tmp_path,monkeypatch)
        assert data["summary"]["incomplete_views"]==2
        assert data["summary"]["multi_box"]==1
        assert data["new_eligible"]==0 and not data["acceptance"]
        page=tmp_path/"index.html"
        render(data,page)
        original=page.read_bytes()
        assert b"</script><script>window.untrusted" not in original
        assert not any(x in original for x in (A.encode(),B.encode(),b'"reviews"',b'"answer"',b'"epochs"'))
        render(data,page)
        data["catalog"][A]["name"]="changed"
        with pytest.raises(ValueError):
            render(data,page)
        assert page.read_bytes()==original

    @pytest.mark.skipif(not os.getenv("GA_REGISTRY_ROOT"),reason="Requires pinned public registry and clock archive")
    def test_archived_overlaps():
        data=study.build(Path(os.environ["GA_REGISTRY_ROOT"]))
        assert study.digest(data)=="23d6cf227570fcc8b02034a54bc8d92af69ef6c5a62f02cd01184d7cb7f87de0"
        s=data["summary"]
        assert s["registrations"]==177 and s["groups"]==39 and s["views"]==190
        assert s["shared_windows"]==4 and s["shared_registrations"]==8
        assert s["mapped"]=={"far":23,"inside":1}
        assert s["prior_missing_inside"]==3 and s["moved_inside"]==2
        assert s["cross_group_ids"]==0 and not data["acceptance"]
        assert sum("new" in r["flags"] for r in display_data(data)["records"])==4

    @pytest.mark.skipif(not os.getenv("GA_REGISTRY_CHROMIUM"),reason="Requires Chromium")
    @pytest.mark.parametrize('kind',["synthetic","archive"])
    def test_browser_no_network_or_images(kind,tmp_path,monkeypatch):
        if kind=="archive" and not os.getenv("GA_REGISTRY_ROOT"):
            pytest.skip("Requires pinned registry")
        data=synthetic(tmp_path,monkeypatch) if kind=="synthetic" else study.build(Path(os.environ["GA_REGISTRY_ROOT"]))
        dest=tmp_path/"view.html"
        render(data,dest)
        subprocess.run([os.environ["GA_REGISTRY_CHROMIUM"],__file__,str(dest),kind],
                       check=True,timeout=60)
