"""Synthetic register windows and real Store acknowledgements, no camera inputs."""

from copy import deepcopy
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from uuid import UUID, uuid4

from scripts.fire_blind_archive import Archive, Clip
from scripts.fire_blind_infer import digest
from scripts.fire_blind_store import Store
from scripts.fire_incident_units import validate_review_records
from scripts.fire_registry_coverage import coverage


A, B, C = (str(UUID(int=i)) for i in (11, 12, 13))
CLOCK = [1_800_000_000 + i * 60 + (7 if i % 2 else 0) for i in range(103)]
SHARED, SINGLE = digest("overlap"), digest("other")
VIEWS = [
    dict(uid=B, clip=SHARED, epochs=CLOCK[43:]),
    dict(uid=C, clip=SINGLE, epochs=CLOCK[:60]),
    dict(uid=A, clip=SHARED, epochs=CLOCK[:60]),
]
LEFT, RIGHT = [0, 0, .25, .25], [.6, .6, .9, .9]


def _submit(store, key, role, seen, *, smoke=True, pair=False):
    for i in seen:
        store.delivered(role, key, i)
    answer = dict(frame=seen[-1], seen=seen, first=None, last_clear=None,
                  verdict="clear", boxes=[], note="", followup=[])
    if smoke:
        answer.update(verdict="smoke", first=1, last_clear=0, boxes=[LEFT],
                      followup=[dict(frame=2, verdict="smoke", boxes=[LEFT, RIGHT] if pair else [LEFT])])
    store.save(role, key, dict(answer=answer, version=0, request_id=uuid4().hex, submit=True))


def _snapshot(a, b, conflict=False):
    clips = {"1" * 32: Clip(Path("unused"), SHARED, tuple(CLOCK)),
             "2" * 32: Clip(Path("unused"), SINGLE, tuple(CLOCK[:60]))}
    cases = [dict(id=k, group="e" * 32, times=[v - CLOCK[0] for v in clip.epochs])
             for k, clip in clips.items()]
    binding = digest("synthetic")
    manifest = dict(cases=cases, seal=digest([binding, cases]))
    archive = Archive(manifest, clips)
    with TemporaryDirectory() as folder:
        path = Path(folder) / "synthetic.db"
        for role, seen in (("a", a), ("b", b)):
            store = Store(path, manifest)
            _submit(store, cases[0]["id"], role, seen, pair=conflict and role == "a")
            _submit(store, cases[1]["id"], role, list(range(60)), smoke=False)
        if conflict:
            _submit(store, cases[0]["id"], "judge", list(range(103)))
        review = archive.snapshot(Store(path, manifest))
    validate_review_records(review, binding, (2, 1))
    return review


class RegistryCoverage(TestCase):
    @classmethod
    def setUpClass(cls):
        cls.short = _snapshot([0, 1, 2], [0, 1, 2])

    def test_first_minute_complete_does_not_cover_other_registration(self):
        before = deepcopy(self.short)
        result = coverage(VIEWS, self.short)
        self.assertEqual(self.short, before)
        self.assertEqual(result, {
            A: dict(total=60, both=3, first_gap=CLOCK[3], shared=True, multiple=False),
            B: dict(total=60, both=0, first_gap=CLOCK[43], shared=True, multiple=False),
            C: dict(total=60, both=60, first_gap=None, shared=False, multiple=False),
        })

    def test_judge_does_not_fill_gaps_or_hide_disputed_boxes(self):
        a = [i for i in range(103) if i != 43]
        b = [i for i in range(103) if i != 98]
        review = _snapshot(a, b, conflict=True)
        self.assertEqual(review["cases"][0]["decision"], "adjudicated")
        result = coverage(VIEWS, review)
        self.assertEqual(result[A], dict(total=60, both=59, first_gap=CLOCK[43], shared=True, multiple=True))
        self.assertEqual(result[B], dict(total=60, both=58, first_gap=CLOCK[43], shared=True, multiple=False))

    def test_changed_bindings_clocks_and_missing_acknowledgements_fail(self):
        for change in (
            lambda views, cases: views.pop(1),
            lambda views, cases: views.append(views[0]),
            lambda views, cases: views[2].update(uid=A.upper()),
            lambda views, cases: views[0]["epochs"].pop(),
            lambda views, cases: views[0]["epochs"].__setitem__(0, CLOCK[43] + 1),
            lambda views, cases: views[0].update(epochs=[t + 6000 for t in CLOCK[43:]]),
            lambda views, cases: cases.pop(),
            lambda views, cases: cases.append(cases[0]),
            lambda views, cases: cases[0].update(source_sha256=SINGLE),
            lambda views, cases: cases[0].update(source_sha256="wrong"),
            lambda views, cases: cases[0].update(start_epoch=CLOCK[0] + 1),
            lambda views, cases: cases[0]["times"].__setitem__(1, 60),
            lambda views, cases: cases[0]["reviews"].pop("b"),
            lambda views, cases: cases[0]["reviews"]["a"].update(state="draft"),
            lambda views, cases: cases[0]["reviews"]["a"]["answer"].pop("seen"),
            lambda views, cases: cases[0]["reviews"]["a"]["answer"].update(seen=[0, True, 2]),
            lambda views, cases: cases[0]["reviews"]["a"]["answer"].update(seen=[0, 1, 103]),
        ):
            with self.subTest(line=change.__code__.co_firstlineno):
                views, review = deepcopy(VIEWS), deepcopy(self.short)
                change(views, review["cases"])
                with self.assertRaises(ValueError):
                    coverage(views, review)
