"""Run real local models and test custody on one pinned, already opened FIRESENSE clip.

Only the number of test cases is reduced. There is no real fire verdict. No
candidate archive, review credentials or operational service are read here.
"""
import json
from hashlib import sha256
from pathlib import Path
from subprocess import run
import sys
from tempfile import TemporaryDirectory
from unittest.mock import patch

from scripts import fire_blind_commit as commit, fire_blind_release as release
from scripts.fire_alert_video import MANIFEST, checked
from scripts.fire_blind_archive import Archive, Clip
from scripts.fire_blind_infer import digest, freeze, init
from scripts.fire_blind_server import Frames, provision, reopen
from tests.test_fire_blind_store import request


def exercise(root, work):
    source = root/"连续视频/FIRESENSE"
    recordings = json.loads(checked(source/"manifest.json", MANIFEST))
    item, = [r for r in recordings if r["file"] == "neg/testneg04.810.avi"]
    original = source/item["file"]
    checked(original, item["sha256"])
    media = work/"control.mp4"
    # Four sub-sampled images and a controlled clock exercise the paired inference.
    run(["ffmpeg", "-v", "error", "-n", "-i", str(original), "-an", "-vf", "fps=1/20",
         "-frames:v", "4", "-c:v", "libx264", "-pix_fmt", "yuv420p", str(media)], check=True)
    raw = sha256(media.read_bytes()).hexdigest()
    cid = digest("control")[:32]
    case = dict(id=cid, group=digest("fixture")[:32], times=[0,20,57,73])
    manifest = dict(seal=digest([commit.HOLDOUT, [case]]), cases=[case])
    clip = Clip(media, raw, tuple(1500000000+t for t in case["times"]))
    archive = Archive(manifest, {cid:clip})
    vault, state, custody, result = (work/name for name in ("vault", "state", "keys", "result"))
    commit.prepare(vault, custody)
    public = commit.read(vault/"public.key")
    seq, = commit.sequences(archive)
    plan_id = freeze(vault/"plan.json", commit.plan_for([seq], public))
    init(root)
    commit.record(vault, seq, plan_id, commit._predict(seq, plan_id, public))
    receipt = freeze(vault/"index.json", dict(run=plan_id, packets=commit.checkpoint(vault,[seq],plan_id)))
    release.verify(vault, archive, receipt)
    store = provision(state, bytes(32), archive)
    hashes = []
    for role in ("a", "b"):
        reader = Frames()
        try:
            for i in range(4):
                frame = reader.get(clip,i)
                if role == "a":
                    hashes.append(sha256(frame).hexdigest())
                store.delivered(role,cid,i)
        finally:
            reader.close()
        store.save(role,cid,request(verdict="uncertain", note="development control"))
        if role == "a":
            try:
                release.release(archive,store,vault,custody,receipt,result)
            except ValueError as e:
                assert "Complete every review" in str(e) and not result.exists()
            else:
                raise AssertionError("A single opinion revealed sealed predictions")
    provision(work/"backup", bytes(32), archive, store)
    with patch.object(release.units, "ARCHIVE_SHAPE", (1,1)):
        first = release.release(archive,reopen(state, archive),vault,custody,receipt,result)
        second = release.release(archive,reopen(work/"backup", archive),vault,custody,receipt,result)
    assert first == second
    rows = json.loads((result/(cid+".json")).read_bytes())["rows"]
    assert [r["sha256"] for r in rows] == hashes
    assert rows[0]["smokeynet"] is None and rows[2]["smokeynet"] is not None
    assert all(r["temporal"]["secondary"] is not None for r in rows)
    assert not json.loads((result/"comparison.json").read_bytes())["acceptance"]
    print("FIRESENSE: 4/4 hashes, paired inference, early denial and restored review verified")


if __name__ == "__main__":
    with TemporaryDirectory() as temp:
        exercise(Path(sys.argv[1]), Path(temp).resolve())
