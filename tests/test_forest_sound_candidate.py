"""Offline checks for a review-only acoustic classifier. No device or database."""
from hashlib import sha256
import io
import json
import math
import struct
import wave

import pytest

from generic_agents import forest_sound_candidate as sound


def _model():
    weights = {label: [0] * 1042 for label in sound.LABELS}
    for i, row in enumerate(weights.values()):
        row[i] = 1
    return dict(schema=sound.SCHEMA, recipe_hash=sound.local_sound.RECIPE_HASH,
                minimum=0.55, gap=0.05, weights=weights)


def _load(data):
    raw = json.dumps(data).encode()
    return sound.AcousticHead.load(raw, expected_sha256=sha256(raw).hexdigest())


def _row(i):
    return [int(k == i) for k in range(521)]


def test_candidate_uses_all_windows_and_does_not_treat_ambiguity_as_a_negative():
    first = _row(0)
    second = _row(1)
    x = sound.features([first, second])
    assert math.sumprod(x, x) == pytest.approx(1)
    assert x[0] == pytest.approx(math.sqrt(0.5 / 3))
    assert x[522] == pytest.approx(math.sqrt(1 / 3))
    model = _load(_model())
    assert model.evaluate([first]).label == 'chainsaw'
    assert model.evaluate([first, second]).label is None
    assert model.evaluate([_row(6)]).label is None
    assert model.evaluate([[0] * 521]).label is None
    assert model.evaluate([_row(0), _row(0)]).response == model.evaluate([_row(0)]).response


def test_margin_protects_ambiguous_candidates_even_above_threshold():
    obj = _model()
    obj['weights']['bird'][0] = 0.98
    model = _load(obj)
    lead = model.evaluate([_row(0)])
    assert lead.response > model.minimum and lead.margin < model.gap
    assert lead.label is None


@pytest.mark.parametrize('bad', [True, None, 1.01, -0.1, float('nan'), float('inf')])
def test_invalid_feature_fails_closed(bad):
    with pytest.raises(ValueError):
        sound.features([[bad] + [0] * 520])


def test_rejects_digest_pack_label_and_shape_changes():
    obj = _model()
    with pytest.raises(ValueError):
        sound.AcousticHead.load(json.dumps(obj).encode(), expected_sha256='changed')
    for changed in ({'recipe_hash': 'other'}, {'schema': 'unknown'}, {'extra': 0}, {'gap': -1},
                    {'minimum': True}, {'weights': {'other': [0] * 1042}}):
        with pytest.raises(ValueError):
            _load({**obj, **changed})
    obj['weights']['helicopter'][0] = float('nan')
    with pytest.raises(ValueError):
        _load(obj)
    obj = _model()
    for bad in ([], [[0] * 520], [_row(0)] * 125):
        with pytest.raises(ValueError):
            sound.features(bad)
    with pytest.raises(ValueError):
        _load(obj).review({}, b'unverified', {'channel': 'mono', 'threshold': .5})


def _pcm(samples, rate=44100):
    target = io.BytesIO()
    with wave.open(target, 'wb') as stream:
        stream.setparams((1, 2, rate, 0, 'NONE', 'not compressed'))
        stream.writeframes(struct.pack('<' + 'h' * len(samples), *samples))
    return target.getvalue()


def test_half_gain_preserves_original_and_requires_a_valid_pcm_header():
    original = _pcm([-32768, -3, 0, 4, 32767])
    digest = sha256(original).digest()
    derived = sound.half_gain_copy(original)
    assert sha256(original).digest() == digest
    assert derived[:44] == original[:44]
    assert derived == _pcm([-16384, -2, 0, 2, 16384])
    for bad in (original[:-2], original + b'extra', b'other', _pcm([1, 2], 16000),
                original[:22] + b'\x02' + original[23:]):
        with pytest.raises(ValueError):
            sound.half_gain_copy(bad)
