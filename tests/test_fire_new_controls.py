"""No network access, public samples or detector required."""
from dataclasses import replace
from hashlib import sha256
import json

import pytest
from PIL import Image

from scripts import fire_new_controls as controls


def test_independent_sources_are_bounded_and_attributed():
    clips = controls.CLIPS
    assert len(clips) >= 8 and 4 <= controls.COUNT <= 12
    assert sum(c.size for c in clips) <= 1_000_000_000
    assert [c.group for c in clips] == sorted(set(c.group for c in clips))
    assert len({c.sha for c in clips}) == len({c.site for c in clips}) == len(clips)
    for clip in clips:
        row = controls.record(clip, 10, 0.4, 'd' * 64)
        assert row['site'] and row['group'] and row['scene']
        assert row['truth'] == 0 and row['split'] == 'blind_negative' and row['uncertainty']
        assert row['clock'] == 'playback' and row['time'] == 0.4
        assert clip.artist in row['credit'] and clip.license in row['credit']
        assert row['url'].startswith('https://commons.wikimedia.org/wiki/File:')
        assert row['license_url'].startswith('https://creativecommons.org/')
        assert row['media_url'].startswith('https://upload.wikimedia.org/')
        assert 'nps' not in row['credit'].lower()


def test_sample_uses_display_time_not_assumed_frame_rate():
    times = [n*.01 for n in range(200)] + [2.+n*.4 for n in range(60)]
    chosen = controls.sample(times)
    assert len(chosen) == controls.COUNT and chosen[0][0] > 100
    assert [t for _, t in chosen] == sorted({t for _, t in chosen})
    assert all(times[index] == t for index, t in chosen)
    for bad in ([0.] * 30, [1., 2.], times+[1.], times+[float('nan')]):
        with pytest.raises(ValueError):
            controls.sample(bad)


def test_corrupt_original_never_replaced_or_accepted(tmp_path):
    clip = replace(controls.CLIPS[0], size=3, sha=sha256(b'abc').hexdigest())
    target = tmp_path/'originals'/clip.original
    target.parent.mkdir()
    target.write_bytes(b'xyz')
    with pytest.raises(ValueError):
        controls.obtain(clip, tmp_path, online=True)
    assert target.read_bytes() == b'xyz'


def test_offline_checks_reject_prior_samples_untrusted_paths_and_changed_frames(monkeypatch, tmp_path):
    clip = controls.CLIPS[0]
    monkeypatch.setattr(controls, 'CLIPS', (clip,))
    rows = []
    for n in range(controls.COUNT):
        row = controls.record(clip, n, n*.25, '')
        path = tmp_path/row['file']
        path.parent.mkdir(exist_ok=True, parents=True)
        Image.new('RGB', (64, 48), (n*20, 20, 30)).save(path)
        row['sha256'] = controls.checksum(path)
        rows.append(row)
    digest = sha256(json.dumps(rows, sort_keys=True, separators=(',', ':')).encode()).hexdigest()
    monkeypatch.setattr(controls, 'LOCK', digest)
    assert controls.verify(tmp_path, rows) == digest
    prior = tmp_path/'previous.json'
    prior.write_text(json.dumps([rows[1]]))
    with pytest.raises(ValueError, match='重复'):
        controls.verify(tmp_path, rows, [prior])
    for edit in (dict(file='../other.jpg'), dict(time=rows[1]['time']), dict(truth=1), dict(scene='')):
        with pytest.raises(ValueError):
            controls.verify(tmp_path, [dict(rows[0], **edit), *rows[1:]])
    (tmp_path/rows[-1]['file']).write_bytes(b'truncated')
    with pytest.raises(ValueError, match='校验失败'):
        controls.verify(tmp_path, rows)
