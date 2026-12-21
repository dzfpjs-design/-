from pathlib import Path
import os
from unittest import TestCase, skipUnless

from scripts import fire_cite_incidents as incident
from scripts.fire_occurrence_source import verified_json


def view(name,opening,right=130,id_=None,ready=True):
    return dict(camera=name,event=id_,L=100,R=right,first={'m':opening},ready={'m':ready})


class CameraGroups(TestCase):
    def test_same_registry_id_does_not_skip_intervening_alarm(self):
        result = incident.pairs(dict(a=view('A',140,id_='a'),b=view('B',160),c=view('C',205,id_='a')),'m')
        self.assertEqual([v['relation'] for v in result],['unknown','unknown'])
        self.assertEqual(incident.pairs(dict(a=view('A',100),b=view('B',1001)),'m'),[])

    def test_keep_negative_pairs_and_ties(self):
        result = incident.pairs(dict(a=view('A',120,id_='X'),b=view('B',120,id_='Y')),'m')
        self.assertTrue(result[0]['tie'] and result[0]['premature'])
        self.assertEqual(result[0]['relation'],'different')

    def test_first_alarm_must_be_supported_by_its_own_camera(self):
        for earliest in (110,145,150):
            items=[view('A',150),view('B',earliest,right=200)]
            record=incident.earliest(items,'m')
            self.assertFalse(record['bounded_60'])
            self.assertTrue(record['early'])
        self.assertTrue(incident.earliest([view('A',160),view('B',165)],'m')['bounded_60'])

    def test_waiting_for_second_camera_cannot_restart_clock(self):
        first=view('A',None)
        second=view('B',200,right=199)
        second['L']=180
        result=incident.earliest([first,second],'m')
        self.assertTrue(result['supported'])
        self.assertFalse(result['bounded_60'])
        partial=incident.earliest([view('C',140,ready=False)],'m')
        self.assertFalse(partial['coverage'] or partial['bounded_60'])

    def test_intermediate_clock_is_verified_even_with_correct_endpoints(self):
        series=dict(seq='seq',camera='cam',event='e',first_epoch=100,last_epoch=220,n_frames=3,t0=160)
        row=dict(name='seq',camera='cam',split='train',human={})
        record=dict(row,frames=[dict(epoch=t,original=f'{t}_{t-160:+06d}.jpg') for t in (100,160,220)])
        self.assertEqual(incident.link(row,record,series),'e')
        record['frames'][1]['original']='160_%2B00001.jpg'
        with self.assertRaises(ValueError):
            incident.link(row,record,series)

    @skipUnless(os.getenv('GA_TAS_POLAR_ROOT'),'requires private frozen archives')
    def test_pinned_archival_join(self):
        root=Path(os.environ['GA_TAS_POLAR_ROOT'])
        folder=root/'火场反查与同刻前序-0204'
        incident.run(root,root/'首烟与连续值守实测-0130/人工核验',folder)
        data=verified_json(folder/'camera.json','f474a6d3b089d52b6f22dd206a8e63fbc2d464715e621b046fc499c9497fe326')
        raw=verified_json(folder/'joins.json',data['joins'])
        self.assertEqual((len(raw['registries']),len(raw['views'])),(29,45))
        self.assertEqual(sum(i['irwin_match'] for i in raw['registries'].values()),10)
        self.assertFalse(data['training'] or data['acceptance'] or data['field_evidence'])
        self.assertFalse(any(not v['issues'] and not raw['registries'][v['id']]['issues']
                             for v in raw['views'].values()))
