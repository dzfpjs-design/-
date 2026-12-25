"""Synthetic overlay geometry and timing only. No media, annotations or model calls."""
from datetime import datetime, timedelta
from hashlib import sha256
from importlib.util import find_spec
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase, skipUnless
from unittest.mock import patch

from scripts import fire_projectx_followup_ptz as probe

POSE = (-15.43, 1.1, 2.0)


def clock(times):
    start = datetime(2018, 6, 27, 23, 59, 58)
    return [[i, i*100, (start+timedelta(seconds=t)).isoformat() if t is not None else None,
             990 if t is not None else None] for i,t in enumerate(times)]


class FollowupPTZ(TestCase):
    def test_interval_includes_exactly_sixty_seconds_across_midnight(self):
        frames = clock(range(0,61,5))
        out = probe.summarize(frames, [POSE]*13)
        self.assertEqual(out["strict_spans"], [[0,12]])
        self.assertEqual(out["summary"]["at_least_minute"], 1)
        self.assertEqual(out["minutes"][0]["duration_ms"], 60000)
        self.assertEqual(out["minutes"][0]["end"], 12)
        self.assertEqual(out["frames"][12], [*frames[12][:3], POSE])

    def test_no_bridge_over_missing_changed_repeated_or_slow_readings(self):
        for issue in ("pose", "pan", "clock", "duplicate", "slow", "back"):
            with self.subTest(issue=issue):
                times = list(range(0,65,4))
                poses = [POSE]*len(times)
                if issue == "pose":
                    poses[5] = None
                elif issue == "pan":
                    poses[5] = (*POSE[:2], 2.1)
                else:
                    times[5] = dict(clock=None, duplicate=16, slow=21.001, back=15)[issue]
                answer = probe.summarize(clock(times), poses)
                self.assertEqual(answer["minutes"], [])
                if issue == "duplicate":
                    self.assertEqual(answer["strict_spans"], [[0,3],[6,16]])
                if issue == "back":
                    self.assertFalse(answer["spans"])
                if issue == "slow":
                    self.assertEqual(answer["spans"], [[0,16]])

    @skipUnless(find_spec("numpy"), "Needs the offline decoder environment")
    def test_prefix_search_rejects_a_second_position_and_off_grid_pixels(self):
        import numpy as np
        bank = [("X", np.full(208, 255, np.uint8)), (":", np.tile([240,0],104))]
        strip = np.zeros((16,1000), np.uint8)
        for origin in (2+13*8, 2+13*40):
            for j, (_, glyph) in enumerate(bank):
                strip[:,origin+13*j:origin+13*(j+1)] = glyph.reshape(16,13)
            found = probe.locate(strip, 2, bank)
            if origin < 500:
                self.assertEqual(found.shape, (25,208))
                self.assertIsNone(probe.locate(strip,3,bank))
            else:
                self.assertIsNone(found)

    @skipUnless(find_spec("numpy"), "Needs the offline decoder environment")
    def test_two_thresholds_and_capture_identity(self):
        import numpy as np
        key = "X:-15.43 Y:+1.10 Z:2.0"
        with patch.object(probe,"strips",return_value=[(0,np.zeros((32,1280)))]), \
             patch.object(probe,"locate",return_value=np.zeros((25,208))), \
             patch.object(probe.ptz,"decode",side_effect=[[key],[key.replace("15.43","15.45")]]):
            self.assertEqual(probe.scan(b"",False,(13,16,20),clock([0]),[]),[None])
        with patch.object(probe,"strips",return_value=[(1,None)]):
            with self.assertRaises(ValueError):
                probe.scan(b"",True,(13,16,20),clock([0]),[])

    def test_resume_checks_original_clock_and_saved_coordinates(self):
        with TemporaryDirectory() as temp:
            root, stamps, out = [Path(temp)/k for k in ("root","clock","out")]
            for folder in (root,stamps,out):
                folder.mkdir(mode=0o700)
            raw, key, group = b"synthetic", "c"*64, "d"*64
            source = sha256(raw).hexdigest()
            movie = root / (key+".mkv")
            movie.write_bytes(raw)
            probe.freeze(root / (key+".json"),dict(sha256=source,size=len(raw),group=group))
            clock_file = stamps / (key+".json")
            original = dict(source=source,group=group,acceptance=False,utc_offset=None,
                            style=[13,16,20],frames=clock(range(0,61,5)))
            probe.freeze(clock_file,original)
            job = root,stamps,out,key,group
            with patch.dict(probe.BANKS,{(13,16,20):[]}), \
                 patch.object(probe,"scan",return_value=[POSE]*13) as scan:
                result = probe.measure(job)
                self.assertEqual(probe.measure(job),result)
                scan.assert_called_once()
                self.assertTrue(scan.call_args.args[1])
                self.assertEqual(result[1]["at_least_minute"],1)
            movie.write_bytes(raw[::-1])
            with self.assertRaises(ValueError):
                probe.measure(job)
            movie.write_bytes(raw)
            clock_file.unlink()
            probe.freeze(clock_file, dict(original, frames=clock([2,3])))
            with self.assertRaises(ValueError):
                probe.measure(job)
            clock_file.unlink()
            probe.freeze(clock_file, original)
            (out / (key+".json")).write_bytes(b"{}")
            with self.assertRaises(ValueError):
                probe.measure(job)

    def test_unsupported_font_never_reads_the_scene(self):
        with TemporaryDirectory() as temp:
            root, clocks, out = [Path(temp)/k for k in ("raw","clock","out")]
            for folder in (root,clocks,out):
                folder.mkdir(mode=0o700)
            raw = b"no overlay"
            source = sha256(raw).hexdigest()
            (root/"id.mp4").write_bytes(raw)
            probe.freeze(root/"id.json",dict(sha256=source,size=len(raw),group="g"))
            probe.freeze(clocks/"id.json",dict(source=source,group="g",style=None,
                                              utc_offset=None,acceptance=False,frames=clock([None,None])))
            with patch.object(probe,"scan",side_effect=AssertionError):
                _, result = probe.measure((root,clocks,out,"id","g"))
            self.assertFalse(result["supported"])
            self.assertEqual(result["recognized"],0)
