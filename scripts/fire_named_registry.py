"""Cross-reference named public camera records without opening images or accepting matches."""

import hashlib
import os
import sys
import uuid
from datetime import datetime, timezone
from pathlib import Path

from scripts.fire_cite_archive import check
from scripts.fire_occurrence_source import publish, verified_json

PINS = {
    "InciWeb五州火场-1219/azgcp-dragon-bravo-fire.json": "d861d1361c172ee34ee5856846d308d5b3e8c8e652e2c76e5e3651aaeb8457b1",
    "InciWeb五州火场-1219/checked.json": "e6d9549c772d04d2e09df4677fdcf9f7600b0d149ca15ccaed8ff8e64006f499",
    "InciWeb五州火场-1219/identity.json": "0b3e338d8a74fcfd23a9c31f9721623973d81a0293a1bb575e27756d78ae7bb0",
    "InciWeb五州火场-1219/mtmts-windy-rock-fire.json": "628300ddaeb096787b410930028ab50dabab9a39df7e6385f563c01a15cc127e",
    "InciWeb五州火场-1219/nvccd-new-pass.json": "503fa6b89d60d7513febc94a2c40d5300efecbb133b5b9bf81fcc9f91de04b3c",
    "InciWeb五州火场-1219/txtxs-chalk-mountain-fire.json": "1d484b9a96ddae7d98cf7c2f2bf1e3bc14e76637718d1132323f7209d789999f",
    "InciWeb五州火场-1219/utmlf-black-canyon.json": "7e2ccde0efa56ecceaef1247a4c629b88f140f13211864626494dc8d617594f5",
    "事故核对/WFIGS-geo/wfigs.json": "cd6bb481f26b552fc45f42d4ab0e2531f538f2f7767dea1466ea041e4dd5b4e3",
    "同机位背景与首烟复查-0106/独立来源待核/NIFC.json": "25b52de6f011f3f67fa5f94149015f828bf09bc0ba583031e21da12c254fe38f",
    "同机位背景与首烟复查-0106/独立来源待核/inventory.json": "8bd0d328691121cf7babf7d9edf30a9607af78e4358f231ea686ac666717779e",
    "同机位背景与首烟复查-0106/独立来源待核/prefix-review-v2.json": "7f53d9e17820d81257bbfb22191a73474ea760a863bab0da856358e6ff2c2334",
    "火场边界/incidents.json": "2f6af60250d1b59b2816b3812f0b49eda2ee012c2f7b2896634fb74aad5b4c11",
    "独立火情核实-1218/observations.json": "09c812b8977690f31bb63bbef1bd6e70e6b5b21897bece113450757de3563959",
    "独立火情溯源/事件与画面.json": "dd232b4eedebf3a3881ad57bf9ff3e75bd9562b853a072dec89f036e871b0648",
    "跨机构火情核对-1219/resolved.json": "a06f49c0b15486e91bcaf714d941e4f0610246e8c208c69f5334cf05a00d2077",
}


def cross_reference(folder):
    root = folder.resolve(strict=True)
    inci = "InciWeb五州火场-1219/"
    alert = "同机位背景与首烟复查-0106/独立来源待核/"
    used = set()

    def load(key):
        p = root / key
        check(
            key in PINS and p.resolve() == p and (p.suffix == ".json"),
            "Inconsistent published record",
        )
        used.add(key)
        return verified_json(p, PINS[key])

    def uid(value):
        return str(uuid.UUID(value))

    def match(row, code, irwin):
        check(
            row["UniqueFireIdentifier"] == code and uid(row["IrwinID"]) == uid(irwin),
            "Inconsistent published record",
        )
        check(
            row["IncidentTypeCategory"] == "WF"
            and row["IsValid"] == 1
            and (row["CpxID"] is None),
            "Inconsistent published record",
        )
        return dict(
            incident=row["IncidentName"],
            irwin=uid(irwin),
            dispatch=code,
            discovered=datetime.fromtimestamp(
                row["FireDiscoveryDateTime"] / 1000, timezone.utc
            ).isoformat(),
            compound_parent=row["CpxID"],
            field_evidence=False,
            eligible_for_onset=False,
        )

    videos = {v["slug"]: v for v in load(inci + "checked.json")}
    items = []
    for rec in load(inci + "identity.json"):
        slug = rec["slug"]
        video = videos.pop(slug)
        check(
            video["url"]
            == rec["gallery"]
            == "https://inciweb.wildfire.gov/incident-videos-gallery/" + slug,
            "Inconsistent published record",
        )
        check(
            rec["sha256"] == video["sha256"] and rec["video"] == video["mark"] + ".mp4",
            "Inconsistent published record",
        )
        source = load(inci + slug + ".json")
        check(not source.get("exceededTransferLimit"), "Inconsistent published record")
        (feature,) = source["features"]
        row = feature["attributes"]
        result = match(row, rec["wfigs_id"], rec["irwin"])
        check(
            result["discovered"] == rec["wfigs_discovery"],
            "Inconsistent published record",
        )
        check(
            row["POOState"] == "US-" + slug[:2].upper(), "Inconsistent published record"
        )
        check(
            row["IncidentName"].strip().lower().replace(" ", "-")
            == slug[6:].removesuffix("-fire"),
            "Inconsistent published record",
        )
        ok = slug[:5] == result["dispatch"].split("-")[1].lower()
        check(
            ok == rec["unit_matches"]
            and (not rec["verified_wall_clock"])
            and (not rec["eligible_for_onset"]),
            "Inconsistent published record",
        )
        result.update(
            slug=slug,
            institution_prefix=slug[:5].upper(),
            gallery=rec["gallery"],
            registry=rec["nifc"],
            video_sha256=rec["sha256"],
            origin_distance_km=rec["distance_km"],
            status="agency_metadata_candidate" if ok else "unit_conflict",
        )
        items.append(result)
    check(not videos and len(items) == 5, "Inconsistent published record")

    inventory = load(alert + "inventory.json")
    review = load(alert + "prefix-review-v2.json")
    check(
        review["inventory"] == PINS[alert + "inventory.json"],
        "Inconsistent published record",
    )
    check(
        inventory["registry_sha256"] == PINS[alert + "NIFC.json"],
        "Inconsistent published record",
    )
    code = "2021-CAMEU-008559"
    (case,) = [v for v in review["cases"] if v["incident"] == code]
    (v,) = [v for v in inventory["records"] if v["identifier"] == code]
    (row,) = [
        f["attributes"]
        for f in load(alert + "NIFC.json")["features"]
        if f["attributes"]["UniqueFireIdentifier"] == code
    ]
    item = match(row, code, v["irwin"])
    check(
        item["incident"].upper() == "BROILER" and row["POOCounty"] == "Mendocino",
        "Inconsistent published record",
    )
    check(
        not case["accepted"] and (not review["human_adjudication"]),
        "Inconsistent published record",
    )
    item.update(
        status=case["decision"],
        agency=v["state_url"],
        video_sha256=v["sha256"],
        registry=inventory["registry"],
        station=case["registry"],
        media=v["source"],
        ai_only=case["independent_ai_reviews"],
    )
    items.append(item)
    check(
        all(
            (
                len({v[k] for v in items}) == 6
                for k in ("irwin", "dispatch", "video_sha256")
            )
        ),
        "Inconsistent published record",
    )

    legacy = load("独立火情溯源/事件与画面.json")["events"]
    cross = load("跨机构火情核对-1219/resolved.json")
    broad = load("事故核对/WFIGS-geo/wfigs.json")
    satellite = load("独立火情核实-1218/observations.json")["events"]
    mtbs = [f["attributes"] for f in load("火场边界/incidents.json")["features"]]
    pools = {
        "linked_cameras": legacy,
        "unresolved_alt": [row for v in legacy for row in v["withheld"]],
        "external_index": [v["truth"] for v in cross if v["truth"]],
        "mtbs_development": [
            dict(irwin=v["irwin"], dispatch=v["identifier"], parent=v["parent"])
            for v in satellite
        ],
        "mtbs_catalog": [
            dict(irwin=v["irwinid"], map_id=v["map_id"], fire_id=v["fire_id"])
            for v in mtbs
        ],
        "wfigs_reference": [
            dict(
                irwin=v["IrwinID"],
                dispatch=v["UniqueFireIdentifier"],
                parent=v["CpxID"],
            )
            for v in broad
        ],
    }
    counts = {}
    for name, rows in pools.items():
        counts[name] = dict(
            records=len(rows),
            unique_irwin=len({uid(v["irwin"]) for v in rows}),
            parent_references=sum(bool(v.get("parent")) for v in rows),
        )
        for v in items:
            hits = v.setdefault("hits", [])
            for r in rows:
                if (
                    uid(r["irwin"]) == v["irwin"]
                    or r.get("dispatch") == v["dispatch"]
                    or (r.get("parent") and uid(r["parent"]) == v["irwin"])
                ):
                    hits.append(
                        dict(
                            pool=name,
                            irwin=uid(r["irwin"]),
                            dispatch=r.get("dispatch"),
                            parent=r.get("parent"),
                            map_id=r.get("map_id"),
                            fire_id=r.get("fire_id"),
                        )
                    )
    check(used == set(PINS), "Inconsistent published record")
    report = dict(
        meta_only=True,
        accepted_independent_fires=0,
        records=items,
        pools=counts,
        limitations="No video opened. No wall-clock, line-of-sight or labeling claim. Absence in the listed metadata does not establish independence.",
    )
    return report


if __name__ == "__main__":
    os.umask(0o077)
    dest = Path(sys.argv[2])
    publish(dest, cross_reference(Path(sys.argv[1])))
    print(hashlib.sha256(dest.read_bytes()).hexdigest())
