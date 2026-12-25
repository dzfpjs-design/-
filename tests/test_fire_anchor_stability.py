"""A weak feature count is safe only with a stationary, unobstructed reference."""
from datetime import datetime, timedelta
from types import SimpleNamespace

import pytest

from generic_agents import fire_view_return as views

cv2 = pytest.importorskip('cv2')
import numpy as np


def check(*, shift=(0, 0), scale=1, strict=12, count=24, patch=False, flags=None, change=None):
    def jpeg(image):
        return cv2.imencode('.jpg', image)[1].tobytes()

    image = np.random.default_rng(0).integers(0, 256, (256,384), dtype=np.uint8)
    state = dict(ready=True, return_origin=views.origin(jpeg(image)))
    state.update(flags or {})
    if change == 'blocked':
        image[62:194,126:258] = 127
    elif change == 'inverted':
        image = 255 - image
    points = np.float32([(x,y) for x in (30,145,435,550) for y in range(45,266,40)])[:count]
    if patch:
        points /= 4
    current = (points - (290,155)) * scale + (290,155) + shift
    pairs = [cv2.DMatch(i,i,39 if i < strict else 49) for i in range(count)]
    view = SimpleNamespace(points=np.float32(current))
    return views.stationary(state, points, pairs, view, list(range(strict)), jpeg(image))


def test_small_jitter_on_a_verified_view():
    assert check(shift=(1,1))


def test_peripheral_landmarks_cannot_override_a_blocked_center():
    from generic_agents.fire_backdrop import _step
    from generic_agents.smoke_fixed_view import landmarks

    rng = np.random.default_rng(0)
    scene = rng.integers(0, 256, (256,384), dtype=np.uint8)
    state = None
    for i in range(4):
        image = scene.copy()
        if i < 3:
            image[:12,:] = i * 88
        else:
            assert state.get('ready')
            image = (scene + 29*rng.normal(size=scene.shape)).clip(0,255).astype(np.uint8)
            image[62:194,126:258] = 127
        buf = cv2.imencode('.jpg', image)[1]
        view = SimpleNamespace(**landmarks(cv2.imdecode(buf, cv2.IMREAD_COLOR)))
        row = {'visibility':'detail'}
        stamp = datetime(2026,1,1) + timedelta(milliseconds=i*250)
        state = _step(state, view, row, stamp, buf.tobytes(), False)
    assert not row.get('view_corroborated')
    assert state.get('transition')


@pytest.mark.parametrize('args', [
    dict(shift=(2,2)), dict(scale=1.009), dict(strict=11), dict(count=23),
    dict(patch=True), dict(change='inverted'), dict(change='blocked'),
])
def test_movement_obstruction_or_sparse_matches_are_not_stationary(args):
    assert not check(**args)


@pytest.mark.parametrize('flag', ['transition','guarded','lost','aligning','reentry','ready','return_origin'])
def test_never_establish_or_recover_a_lock(flag):
    assert not check(flags={flag:flag not in ('ready','return_origin')})
