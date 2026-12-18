"""No new blind events can be inferred from reused labeled images."""
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from uuid import uuid4

from scripts.fire_corpus import sha
from scripts.fire_history_links import pinned, track


def view(name, event, *, agency='agency-1', boxed=True):
    candidate = dict(irwin=event, agency_id=agency, candidate=True, same_name=True, unique=True)
    return dict(group=name, linked=event, potential=[candidate], early=[dict(boxes=int(boxed))])


class ArchiveLinks(unittest.TestCase):
    def test_unseen_by_catalog_is_still_not_blind(self):
        rows = track([], [view('new', str(uuid4()), boxed=False)])
        self.assertFalse(rows[0]['blind_eligible'])
        self.assertFalse(rows[0]['has_early_box'])
        self.assertEqual(rows[0]['candidates'][0]['reasons'], [])

    def test_irwin_is_shared_even_with_different_format_or_unresolved_prior(self):
        event = str(uuid4())
        old = view('other', '{'+event.upper()+'}')
        old['linked'] = None
        current = view('current', event)
        checked, = track([old], [current])
        candidate, = checked['candidates']
        self.assertIn('shared',candidate['reasons'])
        self.assertEqual(candidate['other_views'], ['other'])
        self.assertFalse(checked['blind_eligible'])

    def test_reused_agency_number_and_multiple_directions_need_review(self):
        old = view('old',str(uuid4()),agency='Agency-1 ')
        current = view('current',str(uuid4()))
        current['potential'] += view('second',str(uuid4()), agency='another')['potential']
        checked, = track([old],[current])
        self.assertIn('identifier',checked['candidates'][0]['reasons'])
        self.assertTrue(all('ambiguous' in m['reasons'] for m in checked['candidates']))
        self.assertFalse(checked['blind_eligible'])

    def test_cross_camera_matches_do_not_give_new_ids(self):
        event = str(uuid4())
        for checked in track([], [view('north',event),view('west',event)]):
            self.assertIn('shared',checked['candidates'][0]['reasons'])
            self.assertFalse(checked['blind_eligible'])

    def test_changed_input_fails_before_association(self):
        with TemporaryDirectory() as d:
            path = Path(d)/'source'
            path.write_bytes(b'changed')
            with self.assertRaises(ValueError):
                pinned(path,sha(b'original'))
