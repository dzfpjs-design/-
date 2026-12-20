"""Verify an isolated historical media inventory. No detection, labels, dispatch or workspace access."""

import argparse
from dataclasses import dataclass
from datetime import datetime
from hashlib import sha256
import json
from pathlib import Path
import subprocess
from zoneinfo import ZoneInfo

from scripts.fire_feature_maps import seal
from scripts.fire_incident_source import SERVICE

ZONE = ZoneInfo("America/Los_Angeles")
CREDIT = "ALERTCalifornia | UC San Diego (original credits retained)"
CDN = "https://upload.wikimedia.org/wikipedia/commons/"


@dataclass(frozen=True)
class Candidate:
    file: str
    digest: str
    frames: int
    incident: str
    irwin: str
    date: str
    county: str
    state_time: str
    anchors: tuple[str, str, str]


# Read the camera clock on frame 0, floor(n/2) and n-1. Do not use an uploader's publication date.
CASES = (
    Candidate(
        "7/74/Broiler_Fire_7-7-21.ogg",
        "e62b62d04ac4d2d22cd7ae4057004d826dad8e3bafedf00185041660559cf2e4",
        7529,
        "2021-CAMEU-008559",
        "899E1C47-7B99-422E-BE52-3DDD7033157D",
        "2021-07-07",
        "Mendocino",
        "14:30:00",
        ("14:40:24.79", "16:19:23.38", "17:59:58.60"),
    ),
    Candidate(
        "f/f5/Caballo_Fire_9-6-21.ogg",
        "61011b7e616010fa2e4b26412b87a3eed476254c5f7e8481b77b5cb289463752",
        2063,
        "2021-CASBC-010947",
        "F6E12077-C96E-48B3-867D-638087B40688",
        "2021-09-06",
        "Santa Barbara",
        "14:54:00",
        ("14:55:10.95", "15:12:21.96", "15:29:32.97"),
    ),
    Candidate(
        "d/d7/Aruba_Fire_9-5-21.ogg",
        "294a8aef153f94475bf556d2a26d5b8912957147060ea5f84cbd9dfe497257ef",
        348,
        "2021-CAMVU-016935",
        "26459249-9F59-4B8C-BCE3-F60D351FA243",
        "2021-09-05",
        "San Diego",
        "15:50:00",
        ("16:01:29.34", "16:30:29.41", "16:59:49.63"),
    ),
)


def match(case, features):
    matched = [
        f["attributes"]
        for f in features
        if f["attributes"]["UniqueFireIdentifier"] == case.incident
    ]
    if len(matched) != 1:
        raise ValueError("An unambiguous registry record is required")
    x = matched[0]
    name = Path(case.file).stem.split("_")[0].lower()
    federal = datetime.fromtimestamp(x["FireDiscoveryDateTime"] / 1000, ZONE)
    if (
        x["IncidentName"].lower() != name
        or x["IrwinID"].strip("{}").upper() != case.irwin
        or x["IncidentTypeCategory"] != "WF"
        or x["POOState"] != "US-CA"
        or x["POOCounty"] != case.county
        or x["IsValid"] != 1
        or x["CpxID"]
        or federal.date().isoformat() != case.date
    ):
        raise ValueError("Candidate and registry metadata differ")

    def stamp(t):
        return datetime.fromisoformat(case.date + "T" + t).replace(tzinfo=ZONE)

    start, mid, end = map(stamp, case.anchors)
    state = stamp(case.state_time)
    if not start < mid < end:
        raise ValueError("Nonmonotonic capture clock")
    return dict(
        identifier=case.incident,
        irwin=case.irwin,
        county=case.county,
        federal_discovery=federal.isoformat(),
        state_start=state.isoformat(),
        state_url=f"https://www.fire.ca.gov/incidents/{state.year}/{state.month}/{state.day}/{name}-fire",
        state_delta_s=(state - federal).total_seconds(),
        first_minus_state_s=(start - state).total_seconds(),
        first_minus_federal_s=(start - federal).total_seconds(),
        frames=case.frames,
        playback_s=round(case.frames / 30, 4),
        capture_span_s=(end - start).total_seconds(),
        anchors=[
            [i, t.isoformat()]
            for i, t in zip(
                (0, case.frames // 2, case.frames - 1), (start, mid, end), strict=True
            )
        ],
        sha256=case.digest,
        source=CDN + case.file,
        assignment="pending_camera_and_visibility_review",
    )


def probe(root, case):
    path = (root / Path(case.file).name).resolve()
    if (
        path.parent != root.resolve()
        or path.stat().st_size > 26_000_000
        or sha256(path.read_bytes()).hexdigest() != case.digest
    ):
        raise ValueError("Different media")
    out = subprocess.run(
        [
            "ffprobe",
            "-v",
            "error",
            "-protocol_whitelist",
            "file",
            "-count_frames",
            "-select_streams",
            "v",
            "-show_entries",
            "stream=codec_name,width,height,avg_frame_rate,nb_read_frames",
            "-of",
            "json",
            str(path),
        ],
        capture_output=True,
        check=True,
        timeout=90,
    )
    if out.stderr or json.loads(out.stdout)["streams"] != [
        dict(
            codec_name="theora",
            width=640,
            height=360,
            avg_frame_rate="30/1",
            nb_read_frames=str(case.frames),
        )
    ]:
        raise ValueError("Unexpected playback metadata")


def verify(root):
    data = (root / "NIFC.json").read_bytes()
    reply = json.loads(data)
    if reply.get("error") or reply.get("exceededTransferLimit"):
        raise ValueError("Incomplete incident response")
    records = []
    for case in CASES:
        record = match(case, reply["features"])
        probe(root, case)
        records.append(record)
    return seal(
        root / "inventory.json",
        dict(
            registry=SERVICE,
            registry_sha256=sha256(data).hexdigest(),
            credit=CREDIT,
            source_restriction="Offline non-commercial study only",
            field_evidence=False,
            scored=False,
            accepted_incidents=0,
            records=records,
        ),
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path)
    print("inventory", verify(parser.parse_args().root))
