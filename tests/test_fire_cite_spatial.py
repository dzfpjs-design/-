"""A missing label cannot validate an alarm. Earlier boxes must remain visible to the reviewer."""
from os import getenv
from pathlib import Path
from unittest import TestCase, skipUnless
from unittest.mock import patch

from scripts import fire_cite_review as viewer
from scripts import fire_cite_localize as compare
from scripts import fire_cite_spatial as source
from scripts.fire_occurrence_source import digest, verified_json

PIN='e5eec1f399a24c816c5ff9584e499ca6a533ba4242426586f89b0a3ed6613ac7'


class Geometry(TestCase):
    def test_reference_format_and_missing_spatial_evidence(self):
        a=compare.annotation(b'0 .5 .5 .5 .5')
        self.assertEqual(a,[.25,.25,.75,.75])
        for item in [b'1 .5 .5 .5 .5',b'0 inf .5 .5 .5',b'0 .7 .9 .8 .1',b'0 .5 .5 0 .5',b'']:
            with self.assertRaises(ValueError):
                compare.annotation(item)
        for b in [None,[]]:
            self.assertIsNone(compare.locate(True,b,a))
            self.assertIsNone(compare.locate(True,a,b))
        self.assertFalse(compare.locate(True,[0,0,1,1],a)['aligned'])
        self.assertTrue(compare.locate(True,[.25,.25,.5,.75],a)['aligned'])

    def test_no_unpaired_time_interval_or_different_photo(self):
        episode=dict(matched=False)
        with self.assertRaises(ValueError):
            viewer.attach(episode,{})
        episode.update(matched=True,left=1,right=2,frames=[dict(t=1,file='photo')])
        with self.assertRaises(ValueError):
            viewer.attach(episode,dict(L=dict(file='other')))

    @skipUnless(getenv('GA_CITE_FINAL'),'Private full evaluation required')
    def test_annotation_integrity_and_score_coverage(self):
        folder=Path(getenv('GA_CITE_FINAL'))
        cache=folder/'首烟标注'
        with patch.object(source.source,'request',side_effect=AssertionError('Offline check')):
            source.acquire(folder,cache)
        evidence=viewer.spatial_evidence(folder,PIN)
        data=verified_json(cache/'localization.json',PIN)
        self.assertEqual(compare.summary(list(evidence.values())),data['totals'])
        result=viewer.rows(folder,source.SUMMARY,geometry=evidence)
        candidates=[v for v in result if v['matched']]
        self.assertEqual(len(candidates),59)
        self.assertEqual(sum(c['reference'] for c in candidates),56)
        self.assertEqual(sum(c['conflict'] for c in candidates),42)
        self.assertEqual(sum(c['reference'] and not c['conflict'] for c in candidates),14)
        self.assertEqual([data['totals']['at_reference'][m]['aligned_clean'] for m in source.ARMS],[8,14,10,0])
        self.assertTrue(all('reference' not in v for v in result if not v['matched']))
        archived=(folder/'首烟位置复核.html').read_bytes()
        current=viewer.render(result)
        if archived != current:
            # b7728bc precedes the dual-review UI. Its sealed HTML cannot be replaced.
            # Require that exact historical template AND the current byte-for-byte data.
            self.assertEqual(digest(archived),
                             '5a38d2b9534cdffbb53812b2e8bb7474b5345c11b4d3661777238e9539552af0')
            data=current.split(b'type="application/json">',1)[1].split(b'</script>',1)[0]
            self.assertEqual(archived.count(data),1)
            self.assertEqual(digest(archived.replace(data,b'@@RECORDS@@')),
                             '7e7c7f1c6121b01204bf91185fb8c52f43e3c525571f7ecca7468add3844fc73')
