"""Pre-onset selection and leakage checks without remote data or model execution."""
from io import BytesIO
import json
import subprocess

from PIL import Image
import pytest

from scripts import fire_pair_background as background


ONSET = 1_500_000_000
GROUP = '20170714_FIRE_om-n-mobo-c'


def name(t):
    return f'{ONSET+t}_{t:+06d}.jpg'


def test_only_pre_onset_current_and_earlier_real_background():
    offsets = [-1845, -1501, -1500, -1440, -1380, -1180, -1155, -900, -899, -1, 0, 60]
    frames = {t: dict(stamp=ONSET+t) for t in offsets}
    pairs = list(background.select_offsets(frames, ONSET))
    assert pairs[0] == (-1500, -1845)
    assert (-900, -1180) in pairs
    assert len({t for t, _ in pairs}) == len(pairs)
    assert all(-1500 <= t <= -900 and 255 <= t-before <= 345 for t, before in pairs)
    assert -1440 not in {t for t, _ in pairs}
    with pytest.raises(ValueError, match='onset'):
        list(background.select_offsets(frames, ONSET+1))


def image(color):
    buf = BytesIO()
    Image.new('RGB', (640, 480), color).save(buf, 'JPEG')
    return buf.getvalue()


@pytest.fixture()
def archive(tmp_path, monkeypatch):
    catalog = tmp_path/'catalog'/GROUP
    catalog.mkdir(parents=True)
    times = [-1800, -1740, -1500, -1440, -1200, -1140, -300, 0]
    (catalog/'index.html').write_text(''.join(f'<a href={name(t)}>' for t in times))
    labels = tmp_path/'labels'
    labels.mkdir()
    for filename in background.LABELS:
        value = b'{}' if filename.endswith('.json') else b''
        (labels/filename).write_bytes(value)
        monkeypatch.setitem(background.LABELS, filename, background.sha(value))
    frames = tmp_path/'frames'/GROUP
    frames.mkdir(parents=True)
    for i, t in enumerate(times):
        (frames/name(t)).write_bytes(image((i*20, 90, 130)))

    def info(t):
        return dict(stamp=ONSET+t, file='frames/'+GROUP+'/'+name(t),
                    digest=background.sha((frames/name(t)).read_bytes()), size=[640, 480])

    for split in background.INPUTS:
        rows = [] if split != 'test' else [dict(group=GROUP, site='om', event=GROUP[:8],
                                                current=info(0), reference=info(-300), t=0)]
        blob = json.dumps(rows).encode()
        (tmp_path/(split+'.json')).write_bytes(blob)
        monkeypatch.setitem(background.INPUTS, split, background.sha(blob))
    expected = [dict(split='preflight', site='om', group=GROUP, event=GROUP[:8], t=t, dt=300,
                     current=info(t), reference=info(t-300), box=None)
                for t in (-1500, -1440, -1200, -1140)]
    expected_bytes = json.dumps(expected, separators=(',', ':')).encode()
    monkeypatch.setattr(background, 'OUTPUT_SHA256', background.sha(expected_bytes))
    return tmp_path


def test_preflight_is_separate_reproducible_and_sealed(archive):
    original = (archive/'test.json').read_bytes()
    first = background.build(archive, archive)
    assert len(first) == 4
    assert all(r['split'] == 'preflight' and r['box'] is None and r['dt'] == 300 for r in first)
    assert all(r['group'] == GROUP and r['current']['stamp'] == ONSET+r['t'] for r in first)
    assert first[2]['reference'] == first[0]['current']
    assert first == json.loads((archive/'preflight.json').read_text()) == background.build(archive, archive)
    assert (archive/'test.json').read_bytes() == original
    (archive/'test.json').write_text('[]')
    with pytest.raises(ValueError, match='Changed inputs'):
        background.build(archive, archive)


@pytest.mark.parametrize('t', [-1800, -1500])
def test_prior_content_under_another_name_is_rejected(archive, t):
    frames = archive/'frames'/GROUP
    (frames/name(t)).write_bytes((frames/name(-300)).read_bytes())
    with pytest.raises(ValueError, match='digest reused'):
        background.build(archive, archive)
    assert not (archive/'preflight.json').exists()


def test_changed_negative_image_fails_even_before_first_freeze(archive):
    (archive/'frames'/GROUP/name(-1800)).write_bytes(image('blue'))
    with pytest.raises(ValueError, match='Preflight originals'):
        background.build(archive, archive)
    assert not (archive/'preflight.json').exists()


def test_retry_uses_same_source_and_never_fetches_offline(archive, monkeypatch):
    calls = []
    def transient(uri, path, jpeg=False):
        assert jpeg
        calls.append(uri)
        if len(calls) == 1:
            raise subprocess.CalledProcessError(28, 'curl')
        path.write_bytes(image('green'))
        return path.read_bytes()

    monkeypatch.setattr(background, 'request', transient)
    monkeypatch.setattr(background.time, 'sleep', lambda seconds: None)
    file = 'frames/'+GROUP+'/'+name(-900)
    uri = background.BASE+GROUP+'/'+name(-900)
    with pytest.raises(FileNotFoundError):
        background.read(archive, file, uri, ONSET-900, False)
    assert not calls
    frame = background.read(archive, file, uri, ONSET-900, True)
    assert calls == [uri, uri] and frame['size'] == [640, 480]
