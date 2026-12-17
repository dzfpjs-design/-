"""Read-only check for the sealed Commons video corpus, with no inference or labels."""

import argparse
import hashlib
import json
import re
import subprocess
from pathlib import Path


MANIFEST_SHA256 = "43a47713e4e2959f49a38cdb45e2d9237d075b4cdec5b2491373fef5b6e28c5d"


def checked(path: Path, expected: str) -> Path:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1 << 20), b""):
            digest.update(block)
    if digest.hexdigest() != expected:
        raise ValueError(f"文件校验失败 {path.name}")
    return path


def check_frames(text: str, clip: dict, seen: set[str]) -> None:
    if f"#tb 0: {clip['time_base']}" not in text.splitlines():
        raise ValueError("视频时基不符")
    hashes = set()
    pts = []
    for line in text.splitlines():
        if line.startswith("#"):
            continue
        stream, _, timestamp, duration, size, digest = map(str.strip, line.split(","))
        if stream != "0" or int(size) <= 0 or int(duration) <= 0:
            raise ValueError("视频帧参数无效")
        if pts and int(timestamp) <= pts[-1]:
            raise ValueError("画面时间戳未递增")
        if not re.fullmatch("[a-f0-9]{64}", digest):
            raise ValueError("帧摘要无效")
        if digest in hashes or digest in seen:
            raise ValueError("发现重复帧")
        hashes.add(digest)
        pts.append(int(timestamp))
    if not pts or (len(pts), pts[0], pts[-1]) != (
        clip["frames"], clip["first_pts"], clip["last_pts"]
    ):
        raise ValueError("视频帧数或起止时间戳不符")
    seen.update(hashes)


def decode(video: Path) -> bytes:
    # No fps conversion, de-duplication, interpolation or clock rebasing.
    return subprocess.check_output([
        "ffmpeg", "-nostdin", "-loglevel", "error", "-xerror", "-threads", "3",
        "-i", str(video), "-map", "0:v:0", "-an", "-bitexact", "-fps_mode",
        "passthrough", "-enc_time_base", "demux", "-c:v", "rawvideo", "-threads",
        "1", "-f", "framehash", "-hash", "sha256", "-",
    ])


def verify(root: Path, redecode: bool = False) -> tuple[int, int]:
    manifest = json.loads(checked(root / "manifest.json", MANIFEST_SHA256).read_bytes())
    prior = checked(root / "prior_sha256.json", manifest["prior_inventory_sha256"])
    prior_hashes = set(json.loads(prior.read_bytes()))
    seen = set()
    for clip in manifest["clips"]:
        checked(root / clip["source_page"], clip["source_page_sha256"])
        if clip["sha256"] in prior_hashes:
            raise ValueError("历史库已收录此原片")
        video = checked(root / clip["video"], clip["sha256"])
        sidecar = checked(root / clip["framehash"], clip["framehash_sha256"])
        data = sidecar.read_bytes()
        check_frames(data.decode("ascii"), clip, seen)
        if redecode and decode(video) != data:
            raise ValueError(f"原片解码结果与封存记录不符 {video.name}")
    return len(manifest["clips"]), len(seen)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    parser.add_argument("--redecode", action="store_true", help="用 FFmpeg 从原片复算逐帧摘要")
    args = parser.parse_args()
    try:
        clips, frames = verify(args.directory, args.redecode)
    except (OSError, ValueError, subprocess.CalledProcessError) as exc:
        parser.error(str(exc))
    print(f"封存核对通过，共 {clips} 段、{frames} 帧。未做模型推理，不计入现场指标。")
    print("Garnet 原片含截包提示，单独隔离。")


if __name__ == "__main__":
    main()
