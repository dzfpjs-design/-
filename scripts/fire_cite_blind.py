"""Second readings of public camera sequences, isolated from field and acceptance data."""
import argparse
from dataclasses import dataclass
import hmac
import os
from pathlib import Path
import secrets

from scripts import fire_blind_server as server, fire_cite_score as score
from scripts.fire_archive_clips import read
from scripts.fire_blind_archive import Archive, Clip
from scripts.fire_blind_infer import check, digest, encode
from scripts.fire_cite_spatial import SUMMARY
from scripts.fire_occurrence_source import verified_json

COLLECTION = digest(["cite-second-reading-v1", SUMMARY, score.CLOCK, score.FRAMES])


def unmarked(raw):
    """Pinned baseline JPEGs only. Remove camera clock/device COM without recompressing."""
    from io import BytesIO
    from PIL import Image

    with Image.open(BytesIO(raw)) as image:
        check(image.format == "JPEG" and image.size in ((1280, 853), (1280, 960)))
        check([key for key, _ in image.applist] in (["APP0"], ["APP0", "COM"]))
        has_comment = "comment" in image.info
    check(raw.startswith(b"\xff\xd8\xff\xe0") and raw.endswith(b"\xff\xd9"))
    start = 4 + int.from_bytes(raw[4:6])
    if has_comment:
        check(raw[start:start+2] == b"\xff\xfe")
        end = start + 2 + int.from_bytes(raw[start+2:start+4])
        raw = raw[:start] + raw[end:]
    check(raw[start:start+2] == b"\xff\xdb")
    return raw


@dataclass(frozen=True)
class Camera(Clip):
    files: tuple
    allow_model_access = False

    def verified_frame(self, index):
        check(type(index) is int and 0 <= index < len(self.files))
        server.private_folder(self.path)
        name, pin = self.files[index]
        photo = self.path / name
        check(not photo.is_symlink() and photo.is_file())
        return unmarked(read(photo, pin))


class Readings(Archive):
    allow_model_access = False

    def snapshot(self, store):
        report = super().snapshot(store)
        report.update(collection=COLLECTION, allow_model_access=False, previously_replayed=True)
        return report


def load_views(root, key, verify_bytes=True):
    server.private_folder(root)
    server.private_folder(root / "frames")
    check(isinstance(key, bytes) and len(key) == 32)
    entries, images, _ = score.validate_sources(root)
    review = verified_json(root / "comparison.json", SUMMARY)
    check(review["acceptance"] is False and review["field_evidence"] is False)

    def opaque(kind, value):
        return hmac.new(key, encode([COLLECTION, kind, value]), "sha256").hexdigest()[:32]

    # Keep the full camera sequence. No endpoint, crop, class or score in the queue.
    cases, clips = [], {}
    for item in review["records"]:
        if not item["retained"]:
            continue
        name = item["key"]
        identity = opaque("case", name)
        source = entries[name]
        times = images[name]["time"]
        epochs = tuple(f["epoch"] for f in source["frames"])
        files = tuple((f["file"], f["sha256"]) for f in images[name]["frames"])
        check(identity not in clips and len(files) == len(epochs) == len(times))
        camera = Camera(root / "frames", digest([epochs, files]), epochs, files)
        if verify_bytes:
            for i in range(len(files)):
                camera.verified_frame(i)
        clips[identity] = camera
        cases.append(dict(id=identity, group=opaque("group", source["day_name"]), times=times))
    check(len(cases) == 137 and sum(len(c["times"]) for c in cases) == 10930)
    cases.sort(key=lambda c: c["id"])
    return Readings(dict(seal=digest([COLLECTION, cases]), cases=cases), clips)


def provision(state, key, archive, source=None):
    store = server.provision(state, key, archive, source)
    server.publish(state / "collection", COLLECTION.encode())
    return store


def restore(state, root):
    server.private_folder(state)
    for name in ("collection", "mapping"):
        path = state / name
        check(not path.is_symlink() and path.is_file() and not path.stat().st_mode & 0o077)
    check((state / "collection").read_bytes() == COLLECTION.encode(), "复核资料不匹配")
    key = (state / "mapping").read_bytes()
    archive = load_views(root, key)
    return key, archive, server.reopen(state, archive)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("check", "init", "serve", "backup", "export"))
    parser.add_argument("root", type=Path)
    parser.add_argument("--state", type=Path)
    parser.add_argument("--output", type=Path)
    parser.add_argument("--port", type=int, default=0)
    opt = parser.parse_args()
    os.umask(0o077)
    if opt.action != "check" and opt.state is None:
        parser.error("请指定复核目录 --state")
    if opt.action in ("backup", "export") and opt.output is None:
        parser.error("请指定新的保存位置 --output")
    if opt.action in ("check", "init"):
        key = secrets.token_bytes(32)
        archive = load_views(opt.root, key)
        if opt.action == "init":
            provision(opt.state, key, archive)
        print(f"已核对 {len(archive.clips)} 组画面。")
        return
    key, archive, store = restore(opt.state, opt.root)
    if opt.action == "backup":
        provision(opt.output, key, archive, store)
        print("备份已保存，请使用备份目录中的新口令。")
    elif opt.action == "export":
        report = archive.snapshot(store)
        server.publish(opt.output, encode(report))
        print(f"已定稿 {sum(c['answer'] is not None for c in report['cases'])} 组。")
    else:
        with server.ReviewServer(archive, store, server.credentials(opt.state), opt.port) as app:
            print("http://" + app.host + "/", flush=True)
            try:
                app.serve_forever()
            except KeyboardInterrupt:
                pass


if __name__ == "__main__":
    main()
