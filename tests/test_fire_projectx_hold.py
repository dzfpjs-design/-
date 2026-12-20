"""Camera time isolation. No connection to a network or production data store."""
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from scripts.fire_blind_infer import encode
from scripts import fire_projectx_hold as hold
from scripts import fire_projectx_hold_clock as audit


def rows(*seconds):
    return [[i, i*42, f'2018-09-04T15:{s//60:02}:{s%60:02}.140' if s is not None else None,
             800 if s is not None else None] for i, s in enumerate(seconds)]


class PrintedCameraTime(TestCase):
    def test_only_parse_actual_dates_and_consistent_separators(self):
        self.assertEqual(audit.parse("2017:07:07 14:59:59.67"), "2017-07-07T14:59:59.670")
        self.assertEqual(audit.parse("2018/06/27 15:00:01.12"), "2018-06-27T15:00:01.120")
        for value in ("2017:07/07 14:59:59.67", "2019/02/29 20:02:04.23", "2018/07/07 24:00:00.00",
                      "2018/07/07 15:00:01", "2018/07/07 15:00:01.2?", "2018/07/07 15:00:01.124"):
            self.assertIsNone(audit.parse(value))

    def test_no_interpolation_joining_freezes_or_large_holes(self):
        result = audit.intervals(rows(0, 4, 5, 5, 5, 6, 9, None, 11, 71, 132, 140))
        self.assertEqual(result, dict(missing=1, ambiguous=3, regressions=[], gaps=[10],
                                      spans=[[0, 1], [5, 6], [8, 9], [10, 11]]))
        self.assertFalse(audit.intervals(rows(1, 3, None, 3, 7))["spans"])
        self.assertFalse(audit.intervals(rows(None, None))["spans"])

    def test_media_time_advancing_does_not_override_a_rewind(self):
        result = audit.intervals(rows(1, 9, None, 5, 6))
        self.assertEqual(result["regressions"], [3])
        self.assertFalse(result["spans"])
        for field, value in ((0, 3), (1, 0), (2, '2018-09-04T15:00:00+08:00'), (3, None)):
            bad = rows(5, 7)
            bad[1][field] = value
            with self.assertRaises(ValueError):
                audit.intervals(bad)

    def test_changed_plan_and_manifest_rejected_before_access(self):
        with TemporaryDirectory() as tmp, patch.object(hold.source, "fetch") as fetch:
            folder = Path(tmp)
            plan = folder / "hold.json"
            plan.write_bytes(encode({"split":"hold","training":False,"acceptance":False}))
            with self.assertRaisesRegex(ValueError, "Changed identity"):
                hold.acquire(plan, folder/"catalog", folder, True)
            (folder/"sealed.json").write_bytes(encode({"plan":hold.PLAN,"clips":{}}))
            with self.assertRaises(ValueError):
                audit.inputs(folder)
            fetch.assert_not_called()

    def test_corrupt_cached_original_or_symbolic_link_fails(self):
        with TemporaryDirectory() as tmp:
            folder = Path(tmp)
            key = 'a'*64
            blob = b'original'
            source = folder/(key+'.mp4')
            source.write_bytes(blob)
            seal = encode(dict(plan=hold.PLAN, training=False, field_evidence=False,
                               clips={key:dict(sha256=hold.sha256(blob).hexdigest(),size=len(blob))}))
            (folder/'sealed.json').write_bytes(seal)
            with patch.object(audit, 'SEAL', hold.sha256(seal).hexdigest()), patch.object(
                    audit, 'STYLES', {key[:12]:None}):
                _,_,read = audit.inputs(folder)
                self.assertEqual(read(key[:12]),blob)
                source.write_bytes(b'changed!')
                with self.assertRaisesRegex(ValueError, "changed"):
                    read(key[:12])
                source.rename(folder/'backup')
                source.symlink_to(folder/'backup')
                with self.assertRaises(ValueError):
                    read(key[:12])
