"""Synthetic closed review and released predictions. No blind inputs or custody keys."""
from hashlib import sha256
import json
from pathlib import Path
from uuid import UUID

import pytest

from scripts import fire_shared_scoring as bridge
from scripts.fire_blind_infer import ARMS, digest, freeze
from tests.test_fire_shared_incidents import A, B, LEFT, RIGHT, CLOCK, declaration, synthetic  # noqa: F401


def usage():
    source = [dict(irwin=str(UUID(int=21)),source_sha256=digest("other-camera"),
                   frame_sha256=digest("other-image"),epoch=CLOCK[0],
                   camera="elsewhere",group="1"*32)]
    return dict(weights={k:source for k in bridge.units.WEIGHTS},development=source,calibration=source)


def prepare(synthetic, monkeypatch, change=None, *, metadata=None):
    inv, closed, pin, root = synthetic
    monkeypatch.setattr(bridge.opened,"opened",lambda _: (set(),set(),set()))
    folder = root/"comparison"
    folder.mkdir(mode=0o700)
    sheet = bridge.shared.worksheet(inv,closed,pin)
    links = declaration(sheet)
    used = usage()
    review = bridge.units.locked(closed,pin)
    case, = review["cases"]
    seq = bridge.units.intervals._sequence(case)
    cid = case["id"]
    rows = []
    for i,t in enumerate(CLOCK):
        box = RIGHT if i==1 else LEFT if i==2 else None
        pred = dict(response=box is not None,box=box)
        prior = dict(pred,gap=60,previous=rows[-1]["sha256"]) if i>=2 else None
        rows.append(dict(epoch=t,sha256=digest(t),smokeynet=prior,yolo11n=pred,
                         temporal=dict(response=False,box=None)))
    if change:
        change(links,used,rows)
    recipe = dict(arms=list(ARMS), weights=bridge.units.WEIGHTS, thresholds=[.9, .5],
                  provider="cpu", sources={"fire_bench.py": digest("frozen inference worker")},
                  versions=dict(cv2="4", numpy="2", ort="1", pillow="11", av="15",
                                libav={"libavcodec": [61, 19, 0]}))
    scripts = Path(bridge.__file__).parent
    scorer = {name: sha256((scripts / name).read_bytes()).hexdigest() for name in
              ("fire_blind_compare.py", "fire_blind_intervals.py", "fire_blind_release.py")}
    if metadata:
        metadata(recipe, scorer)
    plan = dict(binding=dict(mode="reviewed",manifest=review["seal"],reviews=digest(review)),
                inputs=[seq.identity()],recipe=recipe,field_evidence=False,acceptance=False)
    run = digest(plan)
    flag = freeze(folder/(cid+".json"), dict(id=cid,run=run,rows=rows))
    freeze(folder/(cid+".sha256"),flag)
    index = freeze(folder/"index.json",dict(run=run,views={cid:digest(rows)}))
    labels = bridge.compare.review_labels(review)
    comparison = bridge.compare.score({cid:rows},labels,"reviewed")
    comparison.update(index=index,labels=digest(labels),commitment=bridge.RECEIPT,scorer=scorer)
    lock = {}
    for name,value in dict(export=review,plan=plan,comparison=comparison,commitment=dict(
            index=bridge.RECEIPT,reviews=pin,run=bridge.PLAN)).items():
        lock[name] = freeze(folder/(name+".json"),value)
    for name,value in dict(links=links,usage=used,associations=bridge.shared.reconcile(sheet,links)).items():
        lock[name] = freeze(inv.parent/(name+".json"),value)
    return root, folder, inv.parent, freeze(inv.parent/"scoring-lock.json",lock), root/"out"


def result(args):
    return bridge.units.locked(args[-1]/"diagnostic.json",bridge.run(*args))


def test_position_and_identity_must_both_match(synthetic,monkeypatch):
    args = prepare(synthetic,monkeypatch)
    report = result(args)
    assert result(args)==report
    assert report["excluded"]==0 and report["new_eligible"]==0
    assert report["independent_fires"] is None and not report["acceptance"] and not report["training"]
    a,b = (report["registrations"][u] for u in (A,B))
    assert a["each"]["yolo11n"]["after_declaration"]==60
    assert b["each"]["yolo11n"]["after_declaration"]==0
    assert a["each"]["temporal"]["status"]=="not_matched_on_marks"
    assert b["each"]["smokeynet"]["status"]=="unavailable"
    assert all(b["common"][k]["status"]=="unavailable" for k in ARMS)
    assert report["summary"]["each"]["yolo11n"]=={"matched":2}
    assert "confidential-review" not in json.dumps(report)


@pytest.mark.parametrize("mode",["pending","shared","duplicate","overlap","usage"])
def test_withhold_unsafe_credits(synthetic,monkeypatch,mode):
    def change(links,used,rows):
        if mode=="pending":
            links["links"][next(iter(links["links"]))] = None
        if mode=="shared":
            for row in links["links"].values():
                row["plume"]=digest("same plume")
        if mode=="usage":
            used["weights"] = {}
        if mode=="overlap":
            used["development"][0]["irwin"] = A
        if mode=="duplicate":
            rows[2]["sha256"] = rows[1]["sha256"]
    if mode=="duplicate":
        with pytest.raises(ValueError):
            result(prepare(synthetic,monkeypatch,change))
        return
    report = result(prepare(synthetic,monkeypatch,change))
    assert report["excluded"]==2
    assert not any(report["summary"]["each"].values())


@pytest.mark.parametrize("name",["links","associations","export","comparison","index","packet","commitment"])
def test_no_tampered_input(synthetic,monkeypatch,name):
    args = prepare(synthetic,monkeypatch)
    folder = args[2] if name in ("links","associations") else args[1]
    target = folder/(("a"*32 if name=="packet" else name)+".json")
    target.write_bytes(b"{}")
    with pytest.raises((ValueError,KeyError)):
        result(args)
    assert not args[-1].exists()


@pytest.mark.parametrize("metadata", [
    lambda recipe, scorer: recipe.pop("provider"),
    lambda recipe, scorer: recipe.update(provider="cuda"),
    lambda recipe, scorer: recipe["versions"].pop("libav"),
    lambda recipe, scorer: recipe["versions"].update(ort=""),
    lambda recipe, scorer: recipe["sources"].clear(),
    lambda recipe, scorer: recipe["sources"].update({"fire_bench.py": "invalid"}),
    lambda recipe, scorer: scorer.pop("fire_blind_release.py"),
    lambda recipe, scorer: scorer.update({"fire_blind_compare.py": digest("different version")}),
])
def test_incompatible_release_even_with_consistent_lock(synthetic, monkeypatch, metadata):
    args = prepare(synthetic, monkeypatch, metadata=metadata)
    with pytest.raises(ValueError):
        result(args)
    assert not args[-1].exists()


def test_one_prediction_cannot_credit_two_distinct_targets(synthetic,monkeypatch):
    args = prepare(synthetic,monkeypatch)
    sheet = bridge.shared.worksheet(*synthetic[:3])
    assoc = bridge.shared.reconcile(sheet,declaration(sheet))
    review = bridge.units.locked(synthetic[1],synthetic[2])
    clip, = {v["clip"] for v in sheet["marks"].values()}
    seq = bridge.units.intervals._sequence(review["cases"][0])
    rows = bridge.cached(args[1],seq,digest(json.loads((args[1]/"plan.json").read_text())))
    # Exercise the assignment kernel on two touching half-width marks.
    for mark in sheet["marks"].values():
        mark["box"] = [0,0,.5,1] if mark["box"]==LEFT else [.5,0,1,1]
    rows[1]["yolo11n"] = dict(response=True,box=[0,0,1,1])
    data = bridge.score(sheet,assoc,review,{clip:rows},{A:[],B:[]})
    assert data["excluded"]==2
    assert all(r["reasons"]==["ambiguous_prediction"] for r in data["registrations"].values())


def test_other_views_never_supply_scores_but_can_exclude_a_group(synthetic,monkeypatch):
    args = prepare(synthetic,monkeypatch)
    monkeypatch.setattr(bridge.opened,"opened",lambda _: (set(),set(),{("view",bridge.units.utc_day(CLOCK[0]))}))
    report = result(args)
    assert report["excluded"]==2
    assert all("camera_day_overlap" in r["reasons"] for r in report["registrations"].values())
