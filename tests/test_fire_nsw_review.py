"""Integrity and isolation checks for the historical viewer. No network or field writes."""
from collections import Counter
from contextlib import redirect_stdout
from importlib.util import find_spec
from io import StringIO
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase, skipUnless
from unittest.mock import patch

if find_spec('shapely'):
    from scripts import fire_nsw_review as review
    from scripts.fire_nsw_review import study, verified_json

ROOT = os.getenv('GA_FIRE_NSW')
PRIOR = os.getenv('GA_NSW_PREVIOUS')


@skipUnless(find_spec('shapely'), 'Private replay requires Shapely')
class ReviewTests(TestCase):
    def test_no_html_injection_or_network(self):
        row = {'name':'</script><img src=x> & <script>alert(1)'}
        html = review.render([row])
        self.assertNotIn(row['name'],html)
        self.assertIn("default-src 'none'", html)
        self.assertNotIn('.innerHTML',html)
        payload = html.split('type="application/json">')[1].split('</script>')[0]
        self.assertEqual(json.loads(payload),[row])

    def test_no_overwrite_or_unknown_supplement(self):
        with TemporaryDirectory() as folder:
            root = Path(folder)
            (root/'rules.json').write_text('{}')
            (root/'handover').mkdir()
            (root/'handover/results.json').write_text('{}')
            with self.assertRaisesRegex(ValueError,'Source changed'):
                review.supplement(root,[])
            target = root/'notes.html'
            target.write_text('saved')
            with patch.object(review,'verified_json',return_value={}):
                with self.assertRaisesRegex(ValueError,'new HTML'):
                    review.build(root,target)
            self.assertEqual(target.read_text(),'saved')

    @skipUnless(ROOT and PRIOR,'Set GA_FIRE_NSW and GA_NSW_PREVIOUS for archived sources')
    def test_reselect_and_check_independent_frozen_results(self):
        root = Path(ROOT)
        prior = Path(PRIOR)
        with redirect_stdout(StringIO()):
            study.cohort.run(root,prior)
        self.assertEqual(study.freeze(root),review.RECIPE)
        plan = verified_json(root/'plan.json',study.archive.PLAN)
        self.assertEqual(len({v['id'] for v in plan['cases']}),388)
        self.assertEqual(Counter(v['role'] for v in plan['cases']),dict(wildfire=234,prescribed=154))
        seen = set(json.loads((prior/'segments.json').read_bytes()))
        outcomes = []
        for part, expected in review.RESULTS.items():
            base = root/part
            result = verified_json(base/'comparison.json',expected)
            prediction = verified_json(base/'predictions.json',result['prediction'])
            self.assertFalse(result['acceptance'] or result['field_evidence'])
            self.assertEqual(prediction['recipe'],review.RECIPE)
            keys = study.samples(root,part)
            self.assertEqual(keys.keys(),prediction['records'].keys())
            names = set(study.archive.requests(study.archive.samples(root,part)))
            self.assertFalse(names & seen)
            seen.update(names)
            for key in sorted(keys)[::97]:
                self.assertEqual(study.evaluate((base,key,keys[key])),prediction['records'][key])
            for row in result['outcomes']:
                record = prediction['records'][row['key']]
                self.assertEqual(record['decisions'],study.screen(record['current'],record['previous']))
                for rule in study.RULES:
                    self.assertEqual(row[rule],record['decisions'][rule] if row['eligible'] else None)
            outcomes.extend(result['outcomes'])
        self.assertEqual(len(outcomes),722)
        expanded = review.supplement(root,outcomes)
        self.assertEqual(len({r['key'] for r in expanded}),761)
        merged = {(r['tag'],r['event']):r for r in expanded if r['part']!='development'}
        self.assertEqual(len(merged),387)
        for tag, expected in [('wildfire',(116,91,5,19)),('control',(179,148,0,1)),('prescribed',(92,80,1,29))]:
            checks = study.count([r for r in merged.values() if r['tag']==tag])
            self.assertEqual((checks['planned'],checks['eligible'],checks['hits']['primary'],
                              checks['hits']['repeat']),expected)
        self.assertEqual(len([r for r in outcomes if r['tag']=='wildfire' and r['season']>202324
                              and r['quality']=='missing']),29)
