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

    def snapshot(self, store):
        report = super().snapshot(store)
        report.update(
            views=VIEWS,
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


def load_views(root, key, verify_bytes=True):
    private_folder(root)
    path = root / "views.json"
    check(not path.is_symlink() and isinstance(key, bytes) and len(key) == 32)
    data = json.loads(read(path, VIEWS))
    check(data["archive"] == SEAL and data["ptz"] == PTZ and data["render"] == RENDER)
    check(
        tuple(data["crop"]) == CROP
        and not any(
            data[k] for k in ("allow_model_access", "acceptance", "field_evidence")
        )
    )

    def opaque(kind, value):
        return hmac.new(key, encode([VIEWS, kind, value]), "sha256").hexdigest()[:32]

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
        len(clips) == len(cases) == 25 and sum(len(c["times"]) for c in cases) == 3115
    )
    cases.sort(key=lambda c: c["id"])
    seal = sha256(encode([VIEWS, cases])).hexdigest()
    return ReviewViews(dict(seal=seal, cases=cases), clips)
