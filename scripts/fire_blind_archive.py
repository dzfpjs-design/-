"""Read-only, metadata-first adapter for a frozen research archive. No field writes."""

from dataclasses import dataclass
from hashlib import sha256
import hmac
import json
from pathlib import Path

from scripts.fire_blind_time import difference
from scripts.fire_archive_clips import CLIPS, chronology, read, require

HOLDOUT = "7aaa621794986c1a34f7780cedcab4a79cbc44a004e220bbad39a182bc438bf6"


@dataclass(frozen=True)
class Clip:
    path: Path
    digest: str
    epochs: tuple[int | float, ...]


def _first_minute(epochs, answer):
    """Use only the mark for that capture. A legacy review stopped at first smoke."""
    first = answer["first"]
    marks = {mark["frame"]: mark for mark in answer.get("followup", [])}
    require(len(marks) == len(answer.get("followup", [])) and first not in marks)
    marks[first] = answer
    rows = []
    for frame in range(first, len(epochs)):
        elapsed = difference(epochs[frame], epochs[first])
        if elapsed > 60:
            break
        mark = marks.pop(frame, None)
        require(mark is not None or "followup" not in answer)
        rows.append(dict(
            frame=frame, epoch=epochs[frame], elapsed=elapsed,
            verdict=mark["verdict"] if mark else "missing",
            boxes=[box.copy() for box in mark["boxes"]] if mark else [],
        ))
    require(not marks)
    return rows


@dataclass(frozen=True)
class Archive:
    manifest: dict
    clips: dict[str, Clip]

    def snapshot(self, store):
        """Offline custodian export. Preserve uncertainty, never infer fire identity."""
        report = store.export()
        require(report["seal"] == self.manifest["seal"])
        expected = {c["id"]: c for c in self.manifest["cases"]}
        require(len(report["cases"]) == len(self.manifest["cases"]) == len(self.clips))
        require(expected.keys() == self.clips.keys() == {c["id"] for c in report["cases"]})
        report.update(acceptance=False, field_evidence=False, independent_fires=None)
        for case in report["cases"]:
            clip = self.clips[case["id"]]
            ref = expected[case["id"]]
            require(case["group"] == ref["group"])
            answer = case["answer"]
            require(case["times"] == ref["times"] == [difference(v, clip.epochs[0]) for v in clip.epochs])
            case.update(
                source_sha256=clip.digest,
                start_epoch=clip.epochs[0],
                first_visible_epoch=None,
                first_minute=[],
                last_clear_epoch=None,
                gap_seconds=None,
                acceptance=False,
                field_evidence=False,
            )
            if answer and answer["verdict"] == "smoke":
                first = clip.epochs[answer["first"]]
                case["first_visible_epoch"] = first
                case["first_minute"] = _first_minute(clip.epochs, answer)
                if answer["last_clear"] is not None:
                    last = clip.epochs[answer["last_clear"]]
                    case.update(last_clear_epoch=last, gap_seconds=difference(first, last))
        return report


def load_pack(root: Path, key: bytes, verify_bytes=True):
    """Never decode a frame here. The source order and identifiers stay off the wire."""
    require(len(key) == 32)
    group_file = root / "林区远景细节-1222" / "同视场分组" / "holdout.json"
    pack = json.loads(read(group_file, HOLDOUT))
    originals = root / "首分钟候选复查-1220" / "archive"
    prior = {
        row["stem"]: row for row in json.loads(read(originals / "index.json", CLIPS))
    }
    require(pack["eligibility"] is False and pack["clips"] == CLIPS)
    require(len(pack["events"]) == 113 and len(prior) == 86)

    def opaque(label):
        return hmac.new(key, label.encode(), "sha256").hexdigest()[:32]

    cases, clips = [], {}
    for event in pack["events"]:
        stem, digest = event["stem"], event["sha256"]
        require(
            event["visible_smoke"] is None
            and event["first_visible"] is None
            and event["acceptance"] is False
            and event["field_evidence"] is False
        )
        if stem in prior:
            base = root / "新火情留出-1221"
            ref = prior.pop(stem)
            require(ref["sha256"] == digest)
            folder = base / "mp4" if ref["prior"] else originals
        else:
            base = root / "新火情补充-1222"
            folder = base / "mp4"
        media = folder / (stem + ".mp4")
        require(media.stat().st_size == event["bytes"])
        if verify_bytes:
            read(media, digest)
        clock = read(base / "clocks" / (stem + ".txt"), event["clock"])
        epochs = chronology(
            clock, event["day"], int(stem.rsplit("_Q", 1)[1]), event["reported"]
        )
        cid = opaque("clip:" + digest)
        group = opaque("group:" + pack["blocks"][event["irwin"]])
        clips[cid] = Clip(media, digest, tuple(epochs))
        cases.append(dict(id=cid, group=group, times=[t - epochs[0] for t in epochs]))
    require(not prior and len(clips) == 113 and len({c["group"] for c in cases}) == 41)
    cases.sort(key=lambda c: c["id"])
    bound = json.dumps([HOLDOUT, cases], sort_keys=True, separators=(",", ":")).encode()
    return Archive(dict(seal=sha256(bound).hexdigest(), cases=cases), clips)
