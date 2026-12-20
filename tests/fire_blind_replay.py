"""Optional real-model integration on the same 21-frame development fixture as the UI."""

from hashlib import sha256
import json
from pathlib import Path
import shutil
import sys
from tempfile import TemporaryDirectory
from unittest.mock import patch

from scripts import fire_blind_compare as compare
from scripts.fire_blind_server import Frames, provision, reopen
from tests.fire_blind_browser import review_archive
from tests.test_fire_blind_store import request


def run(root, media):
    with TemporaryDirectory() as tmp:
        work = Path(tmp)
        shutil.copyfile(media, work / "clip.mp4")
        archive = review_archive(work)
        ((cid, clip),) = archive.clips.items()
        state = work / "state"
        store = provision(state, bytes(32), archive)
        dst = work / "predictions"
        decoder = Frames()
        hashes = []
        try:
            for i in range(21):
                hashes.append(sha256(decoder.get(clip, i)).hexdigest())
                for role in ("a", "b"):
                    store.delivered(role, cid, i)
        finally:
            decoder.close()
        for role in ("a", "b"):
            body = request(
                "smoke",
                first=1,
                last_clear=0,
                frame=4,
                seen=list(range(21)),
                boxes=[[0.1, 0.1, 0.2, 0.2]],
                note="private review text",
                followup=[
                    dict(frame=2, verdict="clear", boxes=[]),
                    dict(frame=3, verdict="uncertain", boxes=[]),
                    dict(frame=4, verdict="smoke", boxes=[[0.4, 0.4, 0.6, 0.6]]),
                ],
            )
            store.save(role, cid, body)
            if role == "a":
                try:
                    compare.compare(root, dst, 1, archive=archive, store=store)
                except ValueError as e:
                    assert "Complete every review" in str(e) and not dst.exists()
                else:
                    raise AssertionError("Opened before second reviewer")
        result = compare.compare(
            root, dst, 1, archive=archive, store=reopen(state, archive)
        )
        assert not result["acceptance"] and not result["field_evidence"]
        assert result["frames"] == dict(smoke=2, clear=1, uncertain=1, unknown=17)
        assert result["first_minute"]["all"]["marked_frames"] == 2
        assert result["details"][cid]["frames"] == 4
        rows = json.loads((dst / (cid + ".json")).read_bytes())["rows"]
        assert [r["sha256"] for r in rows] == hashes
        assert all(
            b"private review text" not in path.read_bytes() for path in dst.iterdir()
        )
        provision(work / "restored", bytes(32), archive, store)
        with patch(
            "scripts.fire_blind_infer.ProcessPoolExecutor",
            side_effect=AssertionError("Reran inference"),
        ):
            restored = compare.compare(
                root, dst, 1, archive=archive, store=reopen(work / "restored", archive)
            )
            assert restored == result
        (work / "clip.mp4").write_bytes(b"modified fixture")
        try:
            compare.compare(root, dst, 1, archive=archive, store=store)
        except ValueError:
            pass
        else:
            raise AssertionError("Cached output accepted changed media")
        print(
            "21 decoded images matched UI, 3 model decisions, separate labels, restore and reuse OK"
        )


if __name__ == "__main__":
    run(*map(Path, sys.argv[1:]))
