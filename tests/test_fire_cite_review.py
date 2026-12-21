"""The review page must separate observation time, detector availability and ground truth."""
import json
from os import getenv
from pathlib import Path
from unittest import TestCase, skipUnless

from scripts import fire_cite_review as review
from scripts import fire_cite_score as score


def example(positive=True):
    times=[700000000+60*i for i in range(7)]
    images=dict(frames=[dict(file=f'{i:064x}.jpg',sha256=str(i)) for i in range(len(times))])
    rows=[dict(epoch=t-times[0],sha256=str(i),temporal=dict(response=i==4,alarm=i==4,secondary=.31),
               yolo11n=dict(response=i==4,box=[.1,.2,.3,.4] if i==4 else None),smokeynet=None)
          for i,t in enumerate(times)]
    human=dict(L=times[3],R=times[4],interval_seconds=60,group_first=times[1],group_last=times[5]) if positive else {}
    labels=dict(name='test',human=human,frames=[dict(epoch=t) for t in times])
    methods={}
    for arm in score.METHODS:
        votes=[score.decisions(r,.5)[arm] for r in rows]
        methods[arm]=score.onset(times,votes,human) if positive else score.negative(times,votes)
    entry=dict(name='test',camera='site',retained=True,prior_group_in_range=False,human=human,
               role='onset' if positive else 'no_smoke',methods=methods)
    return entry,labels,images,rows,.5


class Review(TestCase):
    def test_only_display_scored_manual_group_and_no_invented_box(self):
        item=review.view(*example())
        self.assertEqual(len(item['frames']),5)
        self.assertFalse(item['matched'])
        self.assertEqual(item['frames'][3]['t'],item['right'])
        self.assertEqual(item['frames'][3]['flags'],[True,False,True,None])
        self.assertEqual(item['frames'][3]['boxes'],[[.1,.2,.3,.4],None,None,None])
        self.assertTrue(item['status'][0]['within'])
        self.assertFalse(item['status'][3]['paired'])

    def test_negative_episode_does_not_become_onset(self):
        item=review.view(*example(False))
        self.assertIsNone(item['right'])
        self.assertEqual(len(item['frames']),7)
        self.assertEqual(item['status'][0]['episodes'],[700000240])
        self.assertEqual(item['status'][3]['scored'],0)

    def test_changed_time_hash_or_path_is_rejected(self):
        for field,value in [('file','../other.jpg'),('sha256','different')]:
            args=example()
            args[2]['frames'][2][field]=value
            with self.assertRaises(ValueError):
                review.view(*args)
        args=example()
        args[3][2]['epoch']+=1
        with self.assertRaises(ValueError):
            review.view(*args)
        for coords in [[0,0,2,1],[1,0,0,1],[False,0,1,1]]:
            with self.assertRaises(ValueError):
                review.rectangle(coords)

    def test_no_external_script_and_data_cannot_escape(self):
        item=review.view(*example())
        item.update(name='</script><img src="network">')
        page=review.render([item])
        raw=page.split(b'type="application/json">')[1].split(b'</script>')[0]
        self.assertNotIn(b'<img src=',raw)
        self.assertEqual(json.loads(raw),[item])
        self.assertNotIn(b'https://',page)

    @skipUnless(getenv('GA_CITE_FINAL') and getenv('GA_CITE_SCORE'),'Full local replay required')
    def test_complete_private_scores(self):
        data=review.rows(Path(getenv('GA_CITE_FINAL')),getenv('GA_CITE_SCORE'))
        self.assertEqual(len(data),149)
        self.assertEqual(sum(r['retained'] for r in data),137)
        self.assertEqual(sum(r['right'] is None and r['retained'] for r in data),11)
        self.assertTrue(all(r['right']-r['left']<=60 for r in data if r['matched']))
