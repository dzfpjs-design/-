"""Test fixed-view archive reconstruction without external requests or detector runs."""
from copy import deepcopy
from io import BytesIO
import subprocess

from PIL import Image
import pytest

from scripts import fire_timeline as tl


ONSET = 1_500_000_000
VIEW = '20170714_FIRE_om-n-mobo-c'


def source(t):
    name = f'{ONSET+t}_{t:+06d}.jpg'
    return dict(name=name, href=name.replace('+', '%2B'), stamp=ONSET+t)


def test_actual_timestamps_and_explicit_missing_minutes():
    offsets = [-2460, -2399, -1800, -1739, -1621, -900, -60, 0, 120, 600, 601]
    frames = {k:source(k) for k in reversed(offsets)}
    rows, gaps = tl.schedule(VIEW, ONSET, frames)
    assert [r['t'] for r, _ in rows] == offsets[2:-1]
    assert rows[1][1]['stamp'] == ONSET - 1739
    assert rows[2][0]['gap_before'] == 1
    assert [r['t'] for r in gaps][:2] == [-1680, -1560]
    assert all(row['stamp'] is row['digest'] is row['file'] is row['box'] is None
               and row['box_status'] == 'missing_frame' and row['reason'] for row in gaps)
    assert len(rows) + len(gaps) == 41
    history, history_gaps = tl.schedule(VIEW, ONSET, frames, history=True)
    assert [r['t'] for r, _ in history] == offsets[1:-1]
    assert [r for r in history_gaps if r['t'] >= tl.START] == gaps
    assert len(history) + len(history_gaps) == 51


def test_reject_timebase_drift_and_ambiguous_minutes():
    with pytest.raises(ValueError, match='onset'):
        tl.schedule(VIEW, ONSET+1, {-600:source(-600)})
    with pytest.raises(ValueError, match='More than one'):
        tl.schedule(VIEW, ONSET, {-599:source(-599), -600:source(-600)})


def test_normalized_boxes_do_not_make_unlabeled_positive_times_negative():
    row = dict(group=VIEW, file='frames/'+VIEW+'/'+source(0)['name'], size=[640,480], t=0)
    key = row['file'][7:-4]
    boxes = {key:[64,48,128,96]}
    assert tl.annotation(row, boxes, set()) == ([.1,.1,.2,.2], 'annotated')
    assert tl.annotation(row, boxes, {key}) == (None, 'omitted')
    assert tl.annotation(row, {}, set()) == (None, 'missing_annotation')
    assert tl.annotation(dict(row,t=-60), {}, set()) == (None, 'pre_onset')
    for t, box in [(-60, boxes[key]), (0, [0,0,641,480]), (0, [4,1,4,10])]:
        with pytest.raises(ValueError, match='Conflicting'):
            tl.annotation(dict(row,t=t), {key:box}, set())


@pytest.fixture()
def sequence():
    shared = dict(group=VIEW, site='om', event=VIEW[:8])
    def image(t):
        return dict(file='frames/'+VIEW+'/'+source(t)['name'], stamp=ONSET+t,
                    digest=tl.sha(str(t).encode()), size=[640,480])
    test = dict(shared, current=image(0), reference=image(-301), t=0, dt=301, box=[.1,.1,.2,.2])
    control = dict(shared, current=image(-900), reference=image(-1200), t=-900, dt=300, box=None)
    rows = [dict(shared, **pair[side], box=pair['box'] if side == 'current' else None,
                 t=pair[side]['stamp']-ONSET) for pair in (control,test) for side in ('reference','current')]
    return rows, dict(test=[test], preflight=[control])


@pytest.mark.parametrize('field', ['box','stamp','file','digest','size','t','group'])
def test_compare_every_original_test_sample(sequence, field):
    rows, splits = sequence
    tl.crosscheck(rows, splits)
    rows[-1][field] = None
    with pytest.raises(ValueError, match='differs from test'):
        tl.crosscheck(rows, splits)


def test_reject_train_pixels_even_at_another_path(sequence):
    rows, splits = sequence
    dup = deepcopy(splits['preflight'][0])
    dup['reference']['file'] = 'alias.jpg'
    splits['train'] = [dup]
    with pytest.raises(ValueError, match='Leakage'):
        tl.crosscheck(rows, splits)


def test_checkpoint_limits_retries_and_throttles_requests(tmp_path, monkeypatch):
    raw = BytesIO()
    Image.new('RGB', (640,480), 'green').save(raw, 'JPEG')
    jpeg = raw.getvalue()
    clock, calls = [0.], []
    monkeypatch.setattr(tl.time, 'monotonic', lambda: clock[0])
    monkeypatch.setattr(tl.time, 'sleep', lambda delay: clock.__setitem__(0,clock[0]+delay))
    cached = tl.request
    def request(url, path, jpeg):
        if path.exists():
            return cached(url, path, jpeg=jpeg)
        calls.append(clock[0])
        if len(calls) == 1:
            raise subprocess.CalledProcessError(28, 'curl')
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(raw.getvalue())
        return raw.getvalue()
    monkeypatch.setattr(tl, 'request', request)
    path = tmp_path/'budget.json'
    limit = 2*tl.MAX_JPEG
    ledger = tl.Budget(path, limit)
    with pytest.raises(FileNotFoundError):
        tl.original(tmp_path, VIEW, source(-600))
    assert not calls
    result = tl.original(tmp_path, VIEW, source(-600), ledger)
    assert calls[1]-calls[0] >= 1.25
    assert tl.original(tmp_path, VIEW, source(-600)) == result
    assert result['digest'] == tl.sha(jpeg)
    resumed = tl.Budget(path, limit)
    assert resumed.spent == tl.MAX_JPEG + len(jpeg)
    with pytest.raises(ValueError, match='budget exhausted'):
        tl.original(tmp_path, VIEW, source(-300), resumed)
    assert len(calls) == 2
