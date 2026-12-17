"""No network or smoke scoring required."""
from importlib.util import find_spec
from unittest import TestCase, skipUnless

from scripts.fire_matched import extend,matched,pairs,parse_boxes
from scripts.fire_matched_check import assess


def shot(day,hour=10,blank=False,minute=0,cam='brison-45',shard='train-01'):
    stamp=f'2024-03-{day:02d}T{hour:02d}-{minute:02d}-00'
    return dict(partner='sdis-07',camera=cam,date=stamp,blank=blank,shard=shard,
                image_name=f'sdis-07_{cam}_{stamp}.jpg')


class MatchedTest(TestCase):
    def test_boundary_does_not_relax_station_split_time_or_prior_names(self):
        a=shot(1)
        b=shot(2,11,True,30)
        self.assertEqual(len(pairs([a,b],set(),set())),1)
        for row in (shot(2,11,True,31),shot(1,10,True),shot(3,10,True,cam='brison-99'),
                    shot(2,10,True,shard='val-00'),shot(2,7,True),shot(2,18,True)):
            self.assertFalse(pairs([a,row],set(),set()))
        self.assertFalse(pairs([a,b],{'2024-03-02'},set()))
        self.assertFalse(pairs([a,b],set(),{a['image_name']}))

    def test_maximum_matching_does_not_reuse_dates_across_classes(self):
        rows=[shot(1),shot(2,10,True),shot(2),shot(3,10,True),shot(4)]
        selected=matched(pairs(rows,set(),set()))
        names=[e[k]['date'][:10] for e in selected for k in ('a','b')]
        self.assertEqual((len(names),len(set(names))),(4,4))

    def test_ties_prefer_closer_times(self):
        rows=[shot(1),shot(1,10,False,55),shot(2,10,True,49)]
        self.assertEqual(matched(pairs(rows,set(),set()))[0]['seconds'],360)

    def test_extension_reassigns_for_maximum_unique_images(self):
        rows=[shot(1,8),shot(1,10),shot(2,9,True),shot(3,8,True)]
        selected=extend(pairs(rows,set(),set()))
        names={e[k]['image_name'] for e in selected for k in ('a','b')}
        self.assertEqual((len(selected),len(names)),(2,4))

    def test_boxes_are_normalized_while_rejecting_wrong_classes(self):
        self.assertEqual(len(parse_boxes('0 .5 .5 .2 .2\n0 .2 .4 .1 .2')),2)
        self.assertEqual(parse_boxes(''),[])
        for invalid in ['1 .5 .5 .2 .2','0 .5 NaN .2 .2','0 .3 .3 .8 .8']:
            with self.assertRaises(ValueError):
                parse_boxes(invalid)

    @skipUnless(find_spec('numpy'),'requires local vision Python')
    def test_inconclusive_geometry_does_not_turn_into_a_positive_match(self):
        sample=[(.15+i*.1,.2+j*.1) for i in range(7) for j in range(6)]
        self.assertEqual(assess(sample,sample)['status'],'close')
        self.assertEqual(assess(sample[:2],sample[:2])['status'],'inconclusive')
        self.assertEqual(assess(sample,[(x+.15,y) for x,y in sample])['status'],'inconclusive')
