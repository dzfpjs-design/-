"""Offline boundary checks for the two unlike control sources."""
from datetime import datetime,timedelta
from unittest import TestCase

from scripts.fire_contrast import available, choose, related, annotate
from scripts.fire_contrast_chile import choose as gupo_history
from scripts.fire_contrast_source import Sparse, SHARDS


def item(stamp, camera='brison-45', blank=True, part=0):
    stem='sdis-07_'+camera+'_'+stamp
    return dict(partner='sdis-07',camera=camera,image_name=stem+'.jpg',date=stamp,
        blank=blank,shard='train-00000-of-00003',part=part,row=0,file=stem+'.jpg',sha256=stem)


POS=[dict(source_date='2024-01-01',site='sdis-07_brison',partner='sdis-07',view='brison-45')]


class ContrastTest(TestCase):
    def test_french_eligibility_rejects_other_dates_sites_and_labelled_members(self):
        eligible=item('2024-01-02T12-00-00')
        rows=[eligible,item('2024-01-01T12-00-00'),item('2024-01-02T12-00-00','unknown-45'),
              item('2024-01-02T12-00-00',blank=False)]
        self.assertEqual(available(rows,POS),[eligible])
        with self.assertRaises(ValueError):
            available([{**eligible,'image_name':'wrong.jpg'}],POS)

    def test_temporal_links_never_cross_headings_or_reuse_a_later_frame(self):
        rows=[item('2024-01-02T12-00-00'),item('2024-01-02T12-05-10'),
              item('2024-01-02T12-15-11'),item('2024-01-02T12-04-00','brison-4')]
        self.assertEqual(sorted(dt for _,_,dt in related(rows)),[310,601])
        result=annotate(rows[:2],POS)
        self.assertFalse(result[0]['history'])
        self.assertEqual(result[1]['history'][0]['dt'],310)
        self.assertEqual(result[1]['truth'],0)

    def test_transfer_budget_and_priority(self):
        rows=[item('2024-01-02T12-00-00'),item('2024-01-02T12-04-15',part=1),
              item('2024-01-03T12-04-15',part=2)]
        costs={(rows[0]['shard'],i):4 for i in range(3)}
        self.assertEqual([p for _,p in choose(rows,POS,costs,8)],[0,1])
        self.assertEqual(choose(rows,POS,costs,3),[])

    def test_gupo_requires_two_windows_and_spacing(self):
        t=datetime(2025,1,1,12,0)
        def pick(gaps):
            return gupo_history([t-timedelta(seconds=g) for g in gaps]+[t])
        self.assertIsNone(pick([345,555]))
        self.assertIsNone(pick([290]))
        self.assertEqual(pick([255,555,855])[2],[255,555,855])
        self.assertEqual(pick([323,598])[2],[323,598])

    def test_sparse_reader_never_fills_unknown_data(self):
        key=next(iter(SHARDS))
        file=Sparse(key,b'abcd')
        self.assertEqual(file.seek(-3,2),SHARDS[key]-3)
        self.assertEqual(file.read(3),b'bcd')
        file.seek(100)
        with self.assertRaises(ValueError):
            file.read(4)
