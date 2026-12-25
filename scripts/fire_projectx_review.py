"""Private camera-clock review pack. Not an authorization to run holdout inference."""

from dataclasses import dataclass
from hashlib import sha256
import hmac
import json

from scripts.fire_archive_clips import read
from scripts.fire_blind_archive import Archive, Clip
from scripts.fire_blind_infer import check, encode
from scripts.fire_blind_server import private_folder
from scripts.fire_projectx_views import CROP, RENDER, SEAL, times_for, verify_spans
from scripts.fire_projectx_ptz import PTZ
from scripts.fire_blind_time import difference

VIEWS = "5399e3adc1f5af76a308eba6024d1ae300b9ed2535fb99b0f9a36871af26dd78"
FOLLOWUP = "a964348c3a739517c51535ec446e4d86c333d4fb80edad3528b202a9159af18a"
SUPPLEMENT = "218367ce730f0f608fe1ae32deea203b18f7c12ed317aae925b6452ca6f26b6a"


@dataclass(frozen=True)
class View(Clip):
    start: int
    hashes: tuple
    telemetry: tuple
    allow_model_access = False

    def verified_frame(self, index):
        check(type(index) is int and 0 <= index < len(self.epochs))
        private_folder(self.path)
        path = self.path / f"{self.start + index}.jpg"
        check(not path.is_symlink() and path.is_file())
        return read(path, self.hashes[index])


class ReviewViews(Archive):
    allow_model_access = False
    view_id = VIEWS

    def snapshot(self, store):
        report = super().snapshot(store)
        report.update(
            views=self.view_id,
            allow_model_access=False,
            clock="relative_camera_seconds",
            utc_offset=None,
            source_crop=CROP,
            independent_fires=None,
        )
        for case in report["cases"]:
            clip = self.clips[case["id"]]
            for i in range(len(clip.epochs)):
                clip.verified_frame(i)
            # Never expose identity, absolute time or location to a reviewer. Only
            # the custodian can join a decision back to an original movie frame.
            case["source_frames"] = [
                dict(index=n, pts=pts, displayed=stamp, pose=pose, jpeg=pin)
                for (n, pts, stamp, pose), pin in zip(
                    clip.telemetry, clip.hashes, strict=True
                )
            ]
            case["clock"] = report["clock"]
            case["coverage_after_first"] = None
            if case["first_visible_epoch"] is not None:
                case["coverage_after_first"] = difference(
                    clip.epochs[-1], case["first_visible_epoch"]
                )
        return report


class FollowupViews(ReviewViews):
    view_id = FOLLOWUP


class SupplementViews(ReviewViews):
    view_id = SUPPLEMENT


def load_supplement(root, key, verify_bytes=True):
    return _load(root, key, verify_bytes, SupplementViews)


def load_followup(root, key, verify_bytes=True):
    return _load(root, key, verify_bytes, FollowupViews)


def load_views(root, key, verify_bytes=True):
    return _load(root, key, verify_bytes, ReviewViews)


def _load(root, key, verify_bytes, collection):
    private_folder(root)
    path = root / "views.json"
    check(not path.is_symlink() and isinstance(key, bytes) and len(key) == 32)
    pin = collection.view_id
    data = json.loads(read(path, pin))
    if collection is SupplementViews:
        from scripts.fire_projectx_supplement import CLOCKS, EXPOSURE, PLAN, ORIGINALS
        check(data["archive"] == ORIGINALS and data["clocks"] == CLOCKS)
        check(data["plan"] == PLAN and data["training"] is False and data["exposure"] == EXPOSURE)
        check(len({entry["group"] for entry in data["clips"].values()}) == 2)
        count, frames = 3, 243
    elif collection is FollowupViews:
        from scripts.fire_projectx_followup_views import POSES, PLAN
        from scripts.fire_projectx_followup import ORIGINALS
        check(data["archive"] == ORIGINALS and data["ptz"] == POSES)
        check(data["plan"] == PLAN and data["training"] is False)
        count, frames = 9, 5331
    else:
        check(data["archive"] == SEAL and data["ptz"] == PTZ)
        count, frames = 25, 3115
    check(data["render"] == RENDER)
    check(
        tuple(data["crop"]) == CROP
        and not any(
            data[k] for k in ("allow_model_access", "acceptance", "field_evidence")
        )
    )

    def opaque(kind, value):
        return hmac.new(key, encode([pin, kind, value]), "sha256").hexdigest()[:32]

    cases, clips = [], {}
    for name, info in data["clips"].items():
        folder = root / name
        private_folder(folder)
        rows = info["frames"]
        used = verify_spans(rows, info["spans"])
        check(set(map(str, used)) == info["jpeg"].keys())
        for start, end in info["spans"]:
            cid = opaque("view", [name, start, end])
            part = rows[start : end + 1]
            times = times_for(part)
            hashes = tuple(info["jpeg"][str(i)] for i in range(start, end + 1))
            view = View(
                folder, info["source"], tuple(times), start, hashes, tuple(part)
            )
            if verify_bytes:
                for i in range(len(part)):
                    view.verified_frame(i)
            clips[cid] = view
            cases.append(
                dict(id=cid, group=opaque("group", info["group"]), times=times)
            )
    check(
        len(clips) == len(cases) == count and sum(len(c["times"]) for c in cases) == frames
    )
    cases.sort(key=lambda c: c["id"])
    seal = sha256(encode([pin, cases])).hexdigest()
    return collection(dict(seal=seal, cases=cases), clips)
