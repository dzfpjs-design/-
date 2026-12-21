"""Check cloud evidence against synthetic observation keys only, entirely offline."""
from contextlib import redirect_stdout
from importlib.util import find_spec
from io import StringIO
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase, skipUnless
from unittest.mock import patch

if find_spec('shapely'):
    from scripts import fire_nsw_review as review


@skipUnless(find_spec('shapely'), 'Historical viewer requires Shapely')
class CloudLayerTests(TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.path = self.root/'cloud.json'
        self.rows, self.masks = [], {}
        for n in range(319):
            backup = n >= 288
            key = ('H08-' if backup else '') + str(n)
            slot = '2025-10-16T04:00:00+00:00'
            self.rows.append(dict(key=key, part='backup' if backup else 'later', slot=slot, eligible=True,
                                  primary=True, repeat=True, previous=dict(grid=[]), current=dict(grid=[])))
            self.masks[key] = dict(slot=slot, satellite=8 if backup else 9, mask='cloudy', flag=0,
                                   probability=1.0, lag_s=273, private_note='not for rendering')
        self.masks['H08-318'].update(mask='unknown', flag=None, probability=None, lag_s=None)
        self.rows.extend([dict(key='first',part='development',eligible=True),
                          dict(key='absent',part='later',eligible=False)])
        self.data = dict(acceptance=False, field_evidence=False, comparison=review.RESULTS['later'],
                         handover=review.HANDOVER, records=self.masks)

    def save(self):
        self.path.write_text(json.dumps(self.data))
        return review.digest(self.path.read_bytes())

    def test_only_current_evidence_added_to_eligible_later_observations(self):
        merged = review.annotate(self.rows, review.load_masks(self.path, self.save()))
        self.assertEqual(merged[0]['cloud'],dict(mask='cloudy',flag=0,probability=1,lag_s=273))
        self.assertIsNone(merged[318]['cloud']['probability'])
        for original, display in zip(self.rows, merged, strict=True):
            self.assertNotIn('cloud', original)
            self.assertEqual({k:v for k,v in display.items() if k!='cloud'}, original)
        self.assertNotIn('cloud',merged[-1])
        self.assertNotIn('cloud',merged[-2])

    def test_wrong_digest_or_study_cannot_supply_clouds(self):
        pin = self.save()
        self.path.write_bytes(b'{}')
        with self.assertRaisesRegex(ValueError,'Source changed'):
            review.load_masks(self.path,pin)
        for change in (dict(acceptance=True),dict(field_evidence=True),dict(handover='other'),
                       dict(comparison='prior season'),dict(acceptance=0)):
            with self.subTest(change=change), patch.dict(self.data,change), self.assertRaises(ValueError):
                review.load_masks(self.path,self.save())

    def test_missing_extra_or_duplicate_observations_fail_closed(self):
        self.path.write_bytes(b'{"records":{},"records":{}}')
        with self.assertRaisesRegex(ValueError,'Duplicate key'):
            review.load_masks(self.path,review.digest(self.path.read_bytes()))
        with self.assertRaises(ValueError):
            review.annotate(self.rows+[self.rows[0]],self.masks)
        value = self.masks.pop('H08-318')
        with self.assertRaises(ValueError):
            review.load_masks(self.path,self.save())
        self.masks['absent'] = value
        with self.assertRaises(ValueError):
            review.annotate(self.rows,self.masks)

    def test_wrong_slot_or_platform_cannot_move_a_mask(self):
        for update in (dict(slot='earlier'), dict(satellite=8), dict(satellite=9.0)):
            with patch.dict(self.masks['0'],update), self.assertRaisesRegex(ValueError,'mismatch'):
                review.annotate(self.rows,self.masks)

    def test_unknown_or_malformed_conditions_never_appear_as_clear(self):
        for change in (dict(flag=7),dict(flag=False),dict(lag_s=-1),dict(lag_s=True),dict(probability=True),
                       dict(mask='wet'),dict(mask='unknown'),dict(probability=None),
                       dict(probability=float('nan')),dict(probability=1.01)):
            with self.subTest(change=change), patch.dict(self.masks['0'],change), self.assertRaises(ValueError):
                review.annotate(self.rows,self.masks)

    def test_build_is_optional_and_never_adds_fields_to_legacy_data(self):
        (self.root/'rules.json').write_bytes(b'{}')
        def payload(page):
            return json.loads(page.read_text().split('type="application/json">')[1].split('</script>')[0])
        with (patch.object(review,'RECIPE',review.digest(b'{}')), patch.object(review,'panels',return_value=[]),
              patch.object(review,'supplement',return_value=self.rows), redirect_stdout(StringIO())):
            old, new = self.root/'old.html', self.root/'new.html'
            review.build(self.root,old)
            self.assertEqual(payload(old),self.rows)
            with self.assertRaises(ValueError):
                review.build(self.root,new,self.path)
            self.assertFalse(new.exists())
            review.build(self.root,new,self.path,self.save())
            self.assertEqual(payload(new),review.annotate(self.rows,self.masks))
            self.assertNotIn('private_note',new.read_text())
            self.assertNotIn('.innerHTML',new.read_text())
