"""Synthetic checks for spatial scoring, fixed time limits and retained baseline alarms."""

import unittest

try:
    import numpy as np
    from scripts import fire_region_model as model
except ModuleNotFoundError as exc:
    if exc.name != "numpy":
        raise
    raise unittest.SkipTest("requires the smoke image environment") from exc

A = [.1, .1, .2, .2]
B = [.6, .6, .7, .7]


def candidate(box=A, p=.4, q=.4, score=.5, top=True):
    return dict(box=box, p=p, q=q, overlap=.7, local=score, global_match=top)


class RegionModel(unittest.TestCase):
    def test_decode_every_cell_and_break_ties_by_location(self):
        peaks = np.zeros((5, 10, 10))
        peaks[0, 1, 1] = 3
        peaks[0, 6, 6] = 1
        result = model.attach([dict(box=A), dict(box=B)], peaks, 1.)
        self.assertTrue(np.allclose(result["box"], A))
        self.assertEqual(result["top"], 3.)
        a, b = result["records"]
        self.assertEqual((a["local"], a["cell"], a["global_match"]), (3., 11, True))
        self.assertEqual((b["local"], b["cell"], b["global_match"]), (1., 66, False))
        peaks[0, 6, 6] = np.nan
        with self.assertRaises(ValueError):
            model.attach([], peaks, 1.)

    def test_lower_ranked_agreement_can_rescue_second_location(self):
        raw = dict(raccoon=[[.8, A], [.4, B]], quokka=[[.7, A], [.4, B]])
        self.assertEqual(len(model.proposals(**raw)), 2)
        first = candidate(A, .8, .7, score=.4, top=False)
        second = candidate(B, .4, .4, score=.8)
        cuts = dict(fixed=.4, enabled=False)
        self.assertEqual(model.decisions([first, second], cuts, None)["ordered"], B)
        self.assertEqual(model.decisions([first], cuts, None)["local"], None)
        first["local"] = .5
        result = model.decisions([first, second], cuts, None)
        self.assertEqual(result["ordered"], B)
        self.assertEqual(result["local"], A)
        self.assertEqual(result["ranked"], result["local"])

    def test_pair_admission_and_invalid_scores(self):
        self.assertFalse(model.proposals([[.9, A]], [[.8, B]]))
        self.assertFalse(model.proposals([[.9, A]], [[.019, A]]))
        self.assertEqual(len(model.proposals([[.9, A]], [[.02, A]])), 1)
        self.assertFalse(model.proposals([[.8, [0., 0., .8, .8]]], [[.7, [0., 0., .8, .8]]]))
        with self.assertRaises(ValueError):
            model.proposals([[.2, A], [.5, B]], [])
        for score in (None, float("nan"), float("inf")):
            with self.assertRaises((ValueError, TypeError)):
                model.decisions([candidate(score=score)], dict(fixed=.1, enabled=False), None)

    def test_equal_vote_per_site_day_and_no_surprise_extra_input(self):
        rows = [dict(site="camera", digest=k, event=k, box=box)
                for k, box in zip("xyz", (A, None, B), strict=True)]
        samples = {"x":[candidate()], "y":[candidate(score=-1.)], "z":[candidate(B, .6, .5, 2.)]}
        baseline = model.fit(rows, samples)
        more = rows + [dict(rows[1], digest="w")]
        duplicate = dict(samples, w=samples["y"] * 12)
        result = model.fit(more, duplicate)
        self.assertTrue(np.allclose(result["coef"], baseline["coef"]))
        self.assertAlmostEqual(result["bias"], baseline["bias"])
        self.assertGreater(model.rank(samples["x"][0], result), model.rank(samples["y"][0], result))
        with self.assertRaises(ValueError):
            model.fit(rows, duplicate)
        with self.assertRaises(ValueError):
            model.fit(rows[:1], {"x": samples["x"]})

    def test_one_peak_per_background_and_fallback_for_limited_coverage(self):
        weights = dict(bias=0., coef=[0., 0., 0., 1.])
        rows = [dict(site=i % 3, digest=str(i), box=None) for i in range(10)]
        rows.append(dict(digest="smoke", site=4, box=A))
        data = {r["digest"]: [candidate(score=.3)] * 5 for r in rows}
        data["smoke"] = [candidate(score=200.)]
        data["8"].append(candidate(score=.4))
        limits = model.calibrate(rows, data, weights, .8)
        self.assertEqual((limits["regional"], limits["learned"], limits["matched"]), (.4, .4, 10))
        self.assertFalse(any(model.decisions(data["8"], limits, weights).values()))
        one = model.calibrate([dict(r, site="same") for r in rows], data, weights, .8)
        self.assertFalse(one["enabled"])
        data["1"] = []
        self.assertFalse(model.calibrate(rows, data, weights, .8)["enabled"])


if __name__ == "__main__":
    unittest.main()
