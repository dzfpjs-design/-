"""Fixed-view smoke study. No downloads or application data needed."""
from pathlib import Path
import unittest

from scripts.fire_pair_data import allocate, catalog, pairs, station, freeze, SPLITS
from scripts.fire_pair_eval import check_splits, summarize, compare
from scripts.fire_pair_consistency import replay, agree, preflight


def example(key, second=0, group='20180603_FIRE_bm-n-mobo', box=None):
    return dict(group=group,event=group[:8],site=station(group),t=second,split='test',box=box,
                current=dict(digest=key,stamp=100000+second),reference=dict(digest='r'+key,stamp=99700+second))


BOX=[.4,.4,.5,.5]


class Protocol(unittest.TestCase):
    def test_prior_camera_separation_and_timing(self):
        groups={'20180601_FIRE_rm-n':100000,'20180604_FIRE_bm-n':420000,
                '20180605_FIRE_bl-n':493000,'20180604_FIRE_rm-s':420200,
                '20180610_FIRE_bl-e':940000,'20190620_FIRE_rm-n':26000000}
        sets=allocate(groups)
        self.assertEqual([len(sets[k]) for k in SPLITS],[1,1,1,1])
        self.assertEqual(sets['train'],['20180601_FIRE_rm-n'])
        self.assertEqual(station('20190825_FIRE-smer-tcs8-mobo-c'),'smer')
        with self.assertRaises(ValueError):
            station('20180601_FIRE_../../other')

    def test_causal_background_does_not_create_fake_registrations(self):
        group='20180603_FIRE_bm-n-mobo'
        html=' '.join('href='+str(1600000000+t)+'_'+(('%2B'+str(t).zfill(5)) if t>=0 else str(t).zfill(6))+'.jpg'
                      for t in (-600,-300,0,60,120,300,600))
        seq=catalog(html)
        rows=pairs(group,seq,{group+'/1600000000_+00000':[1,1,5,5]},set(),'valid')
        self.assertEqual([(r['t'],r['dt']) for r in rows],[(-300,300),(0,300),(600,300)])
        self.assertIsNone(rows[2]['box'])
        with self.assertRaises(ValueError):
            catalog(html.replace('1600000060','1600000061'))

    def test_leakage_by_background_and_by_site(self):
        parts={}
        for i,(split,site) in enumerate(zip(SPLITS,['rm','bl','om','rm'])):
            row=example(str(i),group='201806%02d_FIRE_%s-n'%(i*4+1,site))
            row['current']['stamp']+=i*345600
            parts[split]=[dict(row,split=split)]
        check_splits(parts)
        parts['test'][0]['site']='bl'
        with self.assertRaises(ValueError):
            check_splits(parts)
        parts['test'][0]['site']='om'
        parts['valid'][0]['reference']['digest']='0'
        with self.assertRaises(ValueError):
            check_splits(parts)

    def test_sealed_inputs_are_not_overwritten(self):
        from tempfile import TemporaryDirectory
        with TemporaryDirectory() as tmp:
            out=Path(tmp)/'set.json'
            freeze(out,[1])
            freeze(out,[1])
            with self.assertRaises(ValueError):
                freeze(out,[2])

    def test_early_is_bounded_by_earliest_event_and_not_reset_by_a_second_camera(self):
        rows=[example('one',0,box=BOX),example('two',0,'20180603_FIRE_lp-e',BOX),example('missing',60)]
        rows[1]['current']['stamp']+=61
        result=summarize(rows,dict(selected=[None,BOX,BOX]))
        self.assertEqual((result['labelled'],result['early'],result['frames'],result['negatives']),(1,1,2,0))
        self.assertEqual(result['methods']['selected']['located'],1)
        self.assertEqual(result['methods']['selected']['early'],0)

    def test_clock_and_data_cannot_be_changed_to_count_a_sighting(self):
        rows=[example('a',box=BOX)]
        ref=[dict(key='a',primary=BOX,dual=BOX)]
        with self.assertRaises(ValueError):
            compare(rows,ref,[dict(key='b',box=BOX,score=1.)],.5)
        with self.assertRaises(ValueError):
            compare(rows,ref,[dict(key='a',box=BOX,score=float('nan'))],.5)

    def test_supplement_requires_a_second_frame_and_never_silences_main_alarm(self):
        rows=[example('a',0),example('b',60),example('c',180),example('d',240,'20180603_FIRE_lp-e')]
        ref=[dict(key=k,dual=BOX if k=='c' else None) for k in 'abcd']
        model=[dict(key=k,score=.6,box=BOX) for k in 'abcd']
        outputs=replay(rows,ref,[model]*3,.35)
        self.assertEqual([bool(o['repeated']) for o in outputs],[False,True,True,False])
        for value,expected in zip(outputs[1]['repeated'],BOX,strict=True):
            self.assertAlmostEqual(value,expected)
        self.assertEqual(outputs[2]['repeated'],BOX)
        self.assertEqual(agree([dict(score=.05,box=BOX)]*3,.4),(0,None))
        ref[2]['dual']=None
        self.assertIsNone(replay(rows,ref,[model]*3,.35)[2]['repeated'])
        with self.assertRaises(ValueError):
            replay(rows+rows,ref+ref,[model+model]*3,.35)

    def test_preflight_disallows_prior_frames_or_positive_controls(self):
        from tempfile import TemporaryDirectory
        with TemporaryDirectory() as tmp:
            folder=Path(tmp)
            for k in SPLITS:
                freeze(folder/(k+'.json'),[example('known')])
            r=example('known',-900)
            r['split']='preflight'
            for k in ('current','reference'):
                r[k]['file']='frames/'+r['group']+'/sample.jpg'
            with self.assertRaises(ValueError):
                preflight(folder,[r])
            r['box']=BOX
            with self.assertRaises(ValueError):
                preflight(folder,[r])
