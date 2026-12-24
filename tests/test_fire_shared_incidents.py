"""Synthetic metadata, independent answers and an adjudicator. No archive or model."""
from copy import deepcopy
import json
from pathlib import Path
from uuid import UUID

import pytest

from scripts import fire_boundary_review as boundary, fire_shared_incidents as shared
from scripts.fire_blind_archive import Archive, Clip
from scripts.fire_blind_infer import digest, freeze
from scripts.fire_blind_store import Store


A, B = str(UUID(int=11)), str(UUID(int=12))
LEFT, RIGHT = [.1, .1, .2, .2], [.6, .6, .9, .9]
CLOCK = [1_800_000_000 + i*60 for i in range(61)]


@pytest.fixture
def synthetic(tmp_path, monkeypatch, request):
    root = tmp_path.resolve()
    custody = root/"custody"
    custody.mkdir(mode=0o700)
    clip, cid = digest("merged"), "a"*32
    collection = dict(summary={}, catalog={A:dict(number="fire-A"), B:dict(number="fire-B")},
                      views=[dict(kind="boundary", block=1, uid=uid, camera="view",
                                  clip=clip, epochs=epochs, shared=True, cross_group=False)
                             for uid, epochs in [(A,CLOCK[:-1]),(B,CLOCK[1:])]])
    inventory = custody/"registry.json"
    monkeypatch.setattr(shared, "INVENTORY", freeze(inventory, collection))
    monkeypatch.setattr(boundary, "BINDING", digest("synthetic"))
    monkeypatch.setattr(boundary, "SHAPE", (1,1))
    cases = [dict(id=cid, group="e"*32, times=[t-CLOCK[0] for t in CLOCK])]
    manifest = dict(cases=cases, seal=digest([boundary.BINDING, cases]))
    archive = Archive(manifest, {cid:Clip(Path("unused"), clip, tuple(CLOCK))})
    store = Store(custody/"synthetic.db", manifest)
    labels = [LEFT, RIGHT, LEFT] if getattr(request, "param", None) == "duplicate" else [LEFT, RIGHT]
    for i, role in enumerate(("a","b","judge"), start=1):
        for frame in range(3):
            store.delivered(role, cid, frame)
        answer = dict(frame=2, verdict="smoke", first=1, last_clear=0, seen=[0,1,2],
                      note="confidential-review", boxes=labels if role != "b" else [LEFT],
                      followup=[dict(frame=2, verdict="smoke", boxes=[LEFT])])
        store.save(role, cid, dict(answer=answer, version=0, request_id=str(i)*32, submit=True))
    closed = custody/"closed.json"
    receipt = freeze(closed, archive.snapshot(store))
    return inventory, closed, receipt, root


@pytest.mark.parametrize("synthetic", ["duplicate"], indirect=True)
def test_duplicate_final_geometry_does_not_require_reopening_an_export(synthetic):
    sheet = shared.worksheet(*synthetic[:3])
    assert len(sheet["marks"]) == 3
    assert sorted(m["duplicates"] for m in sheet["marks"].values()) == [0, 0, 1]


def declaration(sheet):
    links = {}
    for key, mark in sheet["marks"].items():
        uid = A if mark["box"] == LEFT else B
        links[key] = dict(irwin=uid, dispatch=sheet["windows"][uid]["dispatch"],
                          plume=digest(uid), evidence_sha256=digest(["source", uid]))
    return dict(worksheet=digest(sheet), links=links)


def test_shared_window_preserves_distinct_plumes_and_counts_one_link_per_irwin(synthetic):
    inventory, closed, receipt, root = synthetic
    pin = shared.run(inventory, closed, receipt, root/"sheet")
    sheet = shared.units.locked(root/"sheet/worksheet.json", pin)
    assert len(sheet["marks"]) == 3 and all(m["candidates"] == [A,B] for m in sheet["marks"].values())
    links = inventory.parent/"links.json"
    link_pin = freeze(links, declaration(sheet))
    args = (inventory, closed, receipt, root/"links", links, link_pin)
    result = shared.units.locked(root/"links/associations.json", shared.run(*args))
    assert shared.run(*args) == digest(result)
    assert result["summary"] == {"declared":2} and result["evidence_verified"] is False
    assert result["registrations"][A]["coverage"] == dict(total=60, both=3, first_gap=CLOCK[3])
    assert result["registrations"][B]["coverage"] == dict(total=60, both=2, first_gap=CLOCK[3])
    assert result["registrations"][A]["clip_verdict"] == "smoke"
    assert result["references"].keys() == sheet["marks"].keys()
    assert result["registrations"][A]["observed_epochs"] == CLOCK[1:3]
    assert result["registrations"][B]["observed_epochs"] == CLOCK[1:2]
    assert not result["acceptance"] and result["independent_fires"] is None and result["new_eligible"] == 0
    raw = json.dumps([sheet, result])
    assert not any(secret in raw for secret in ("confidential-review", '"reviews"', '"answer"', "a"*32))


def test_competing_and_unknown_claims_stay_out_of_links(synthetic):
    sheet = shared.worksheet(*synthetic[:3])
    signed = declaration(sheet)
    right = next(key for key,v in signed["links"].items() if v["irwin"] == B)
    signed["links"][right]["plume"] = digest(A)
    result = shared.reconcile(sheet, signed)
    assert result["summary"] == {"conflict":2}
    assert all(not r["observed_epochs"] for r in result["registrations"].values())
    signed["links"][right] = None
    unresolved = shared.reconcile(sheet, signed)
    assert unresolved["pending"] == [right] and unresolved["summary"] == {"declared":1, "unassigned":1}
    assert all(r["pending"] == [right] for r in unresolved["registrations"].values())
    assert right not in unresolved["references"]
    signed["links"].pop(right)
    with pytest.raises(ValueError):
        shared.reconcile(sheet, signed)


def test_track_alias_cannot_duplicate_a_plume_across_clocks(synthetic):
    sheet = shared.worksheet(*synthetic[:3])
    signed = declaration(sheet)
    n = next(k for k,m in sheet["marks"].items() if m["epoch"] == CLOCK[2])
    signed["links"][n].update(irwin=B, dispatch="fire-B", plume=digest("alias"))
    assert shared.reconcile(sheet, signed)["summary"] == {"conflict":2}


def test_wrong_time_dispatch_receipt_and_exposure_are_rejected(synthetic):
    inventory, closed, receipt, root = synthetic
    sheet = shared.worksheet(inventory, closed, receipt)
    signed = declaration(sheet)
    k = next(iter(signed["links"]))
    change = deepcopy(sheet)
    change["marks"][k]["candidates"] = []
    with pytest.raises(ValueError):
        shared.reconcile(change, signed)
    with pytest.raises(ValueError):
        shared.reconcile(change, dict(signed, worksheet=digest(change)))
    signed["links"][k]["dispatch"] = "not-this-fire"
    with pytest.raises(ValueError):
        shared.reconcile(sheet, signed)
    with pytest.raises(ValueError):
        shared.run(inventory, closed, digest("wrong"), root/"outside")
    with pytest.raises(ValueError):
        shared.run(inventory, closed, receipt, inventory.parent/"disclosure")
    snapshot = shared.units.locked(closed, receipt)
    snapshot["cases"][0]["first_minute"][0]["boxes"] = [RIGHT]
    wrong = closed.parent/"altered.json"
    with pytest.raises(ValueError):
        shared.worksheet(inventory, wrong, freeze(wrong, snapshot))
