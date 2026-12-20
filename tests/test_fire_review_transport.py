"""Check which open development frames enter the paired compression comparison."""
import unittest

from scripts.fire_review_transport import select_frames


def sample(t, *, hit=False, base=False, shown=True):
    return dict(t=t, hit=hit, base=base, shown=shown)


class TransportAudit(unittest.TestCase):
    def test_uncertain_never_counts_as_a_gain(self):
        rows = [sample(-8), sample(-7), sample(0, hit=True), sample(1)]
        self.assertEqual(list(select_frames(rows)), [("gain", 2), ("unknown", 0)])
        rows[3] = sample(1, hit=True, base=True)
        self.assertEqual(list(select_frames(rows)), [("early", 2), ("unknown", 0)])
        rows[1] = sample(-7, base=True)
        self.assertEqual(list(select_frames(rows)), [("early", 2)])

    def test_include_all_labeled_misses_but_not_unchanged_successes(self):
        rows = [sample(-2, shown=False), sample(0, base=True), sample(12)]
        self.assertEqual(list(select_frames(rows)), [("miss", 1), ("miss", 2)])
        rows[1]["hit"] = True
        self.assertEqual(list(select_frames(rows)), [])
