"""Small synthetic thermal grids only. No seasonal archive reads."""
from datetime import timedelta
from types import SimpleNamespace
from unittest import TestCase

from generic_agents.fire_hsd import _coordinates, _PROJECTION
from scripts import fire_h09_recurring as study


XY = (2825, 4600)
BOX = (2825, 2825, 4600, 4600)
BASE = SimpleNamespace(projection=_PROJECTION, coordinates=_coordinates)


def scans(hour="1600"):
    x, y = XY
    frames = {}
    for slot in study.source.slots("2024-12-25T" + hour):
        at = slot + timedelta(minutes=8)
        grid = {(i, j): (292., 290.) for i in range(x-2, x+3) for j in range(y-2, y+3)}
        grid[XY] = (307., 292.)
        frames[slot] = ({y: (at, at + timedelta(seconds=1))}, grid)
    return frames


class RecurringHeat(TestCase):
    def test_needs_three_usable_unflagged_nights(self):
        row = dict(daylight="night", quality="usable", anomaly=False)
        self.assertTrue(study.eligible([row] * 3))
        for n in (0, 1, 2, 4):
            self.assertFalse(study.eligible([row] * n))
        for change in (dict(daylight="day"), dict(daylight="twilight"), dict(anomaly=None),
                       dict(anomaly=True), dict(quality="suspect"), dict(quality="fixed_source")):
            with self.subTest(change=change):
                self.assertFalse(study.eligible([row, dict(row, **change), row]))

    def test_same_cell_and_all_other_thresholds_must_pass_in_each_frame(self):
        self.assertEqual(study.scan(BASE, scans(), BOX), [list(XY)])
        self.assertEqual(study.scan(BASE, scans("0200"), BOX), [])
        broken = scans()
        broken.pop(list(broken)[1])
        with self.assertRaises(ValueError):
            study.scan(BASE, broken, BOX)
        for shift in (10, -10, -20):
            broken = scans()
            clock, _ = list(broken.values())[-1]
            clock[XY[1]] = tuple(t + timedelta(minutes=shift) for t in clock[XY[1]])
            with self.assertRaises(ValueError):
                study.scan(BASE, broken, BOX)
        for center, background in (
            (None, (292., 290.)),              # only the neighbouring cell is hot
            ((310., 295.), (292., 290.)),    # at the primary B07 threshold
            ((307., 297.001), (292., 290.)),  # raw band difference below 10 K
            ((307., 292.), (302., 299.)),     # local B07 excess below 8 K
            ((307., 292.), (292., 281.)),     # local difference excess below 6 K
            ((307., 292.), None),             # no usable background
        ):
            frames = scans()
            _, grid = list(frames.values())[1]
            grid.update(dict.fromkeys(grid, background))
            grid[XY], grid[XY[0]+1, XY[1]] = center, (307., 292.)
            with self.subTest(center=center, background=background):
                self.assertEqual(study.scan(BASE, frames, BOX), [])

    def test_overlap_is_not_new_and_adjacent_references_never_count_as_support(self):
        pred = dict(valid=1, primary=[[0, 0]], original=[[4, 4]])
        box = (0, 12, 0, 12)
        row = dict(area=[[4, 4], [1, 1], [5, 4], [8, 8], [8, 8], [11, 11]])
        points = [dict(xy=xy, kind=kind, confidence=confidence) for xy, kind, confidence in (
            ((4, 4), 0, 30), ((1, 1), 0, 50), ((5, 5), 0, 90), ((8, 8), 0, 30),
            ((8, 8), 0, 95), ((11, 11), 0, 29), ((11, 11), 2, 99), ((13, 13), 0, 99))]
        self.assertEqual(study.summarize(row, pred, points, box, "area"), dict(
            valid=1, primary=1, queue=1, candidates=5, overlap=1, new=4, new_supported=2,
            new_fixed=1, remote=2, remote_supported=1, reference=4, base_supported=1))
        for invalid in ([[0, 0]], [[13, 13]]):
            with self.assertRaises(ValueError):
                study.summarize(dict(area=invalid), pred, points, box, "area")
