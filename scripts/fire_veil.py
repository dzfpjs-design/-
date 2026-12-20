"""Local color and contrast changes on fixed camera proposals, development only."""

import cv2
import numpy as np

from generic_agents.smoke_sequence import _box
from scripts import fire_site_data as scene
from scripts.fire_prior_cues import require

# A region, a narrow margin and a local background. Sample centers in box units.
SIDE = 20
Y, X = np.mgrid[:SIDE, :SIDE].astype(np.float32)
X = (X + 0.5 - SIDE / 2) / 8
Y = (Y + 0.5 - SIDE / 2) / 8
RADIUS = np.maximum(np.abs(X), np.abs(Y))
CORE = RADIUS < 0.5
RING = RADIUS >= 0.875
MODES = {
    "corners": scene.align_map,
    "stationary": scene.stationary,
    "tiles": scene.anchored,
}


def decode(payload, size):
    image = cv2.imdecode(
        np.frombuffer(payload, np.uint8),
        cv2.IMREAD_COLOR | cv2.IMREAD_IGNORE_ORIENTATION,
    )
    require(image is not None and list(image.shape[1::-1]) == size)
    image = cv2.resize(image, (scene.W, scene.H), interpolation=cv2.INTER_AREA)
    y = cv2.cvtColor(image, cv2.COLOR_BGR2GRAY)
    lo = np.minimum(np.minimum(image[:, :, 0], image[:, :, 1]), image[:, :, 2])
    hi = np.maximum(np.maximum(image[:, :, 0], image[:, :, 1]), image[:, :, 2])
    return cv2.pyrDown(y), cv2.merge((y, lo, hi - lo, scene.detail(y)))


def samples(images, boxes, methods):
    """Registration is determined by the whole frame, never by a target or its label."""
    require(
        len(images) == 4
        and len(methods) == 3
        and 0 < len(boxes) <= 40
        and all(map(_box, boxes))
    )
    x, y, right, bottom = np.asarray(boxes, np.float32).T[:, :, None, None]
    u = ((x + right) * 0.5 + X * (right - x)) * scene.W - 0.5
    v = ((y + bottom) * 0.5 + Y * (bottom - y)) * scene.H - 0.5
    inside = np.ones_like(u, dtype=bool)
    stack = []
    for i, (small, image) in enumerate(images):
        a, b = u, v
        if i:
            method = methods[i - 1]
            require(method in MODES)
            transform = MODES[method](images[0][0], small)
            require(
                transform is not None and np.array_equal(transform[:, :2], np.eye(2))
            )
            a = u - transform[0, 2]
            b = v - transform[1, 2]
        inside &= (a >= 0) & (b >= 0) & (a <= scene.W - 1) & (b <= scene.H - 1)
        pixels = cv2.remap(
            image, a.reshape(-1, SIDE), b.reshape(-1, SIDE), cv2.INTER_LINEAR
        )
        stack.append(pixels.reshape(len(boxes), SIDE, SIDE, 4))
    return np.asarray(stack, dtype=np.float32), inside


def corrected(light, inside):
    """Predict subpixel movement, brightness gain and blur on alternating ring pixels.

    Hold out the other half of the ring to estimate residual error. No core pixel
    may enter the fit or its first-order spatial derivatives.
    """
    old = light[1:]
    change = light[0] - old
    left, right = np.roll(old, 1, axis=-1), np.roll(old, -1, axis=-1)
    up, down = np.roll(old, 1, axis=-2), np.roll(old, -1, axis=-2)
    valid = inside.copy()
    for axis in (-1, -2):
        for shift in (-1, 1):
            valid &= np.roll(inside, shift, axis=axis)
    valid[:, (0, -1), :] = False
    valid[:, :, (0, -1)] = False
    parity = (np.indices(CORE.shape).sum(0) % 2) == 0
    fit = valid & RING & parity
    check = valid & RING & ~parity

    def weight(mask):
        return mask / mask.sum((1, 2), keepdims=True, dtype=np.float32).clip(min=1)

    def mean(signal, w):
        return np.einsum("cnij,nij->cn", signal, w)

    w = weight(fit)
    base = mean(old, w)[..., None, None]
    cov = np.stack(
        [
            np.ones_like(old),
            (old - base) / 16,
            (right - left) / 12,
            (down - up) / 12,
            (left + right + up + down - 4 * old) / 12,
        ],
        axis=-1,
    )
    target = change.reshape(*change.shape[:2], -1, 1)
    x = cov.reshape(*change.shape[:2], -1, 5)
    xt = (x * w.reshape(1, len(inside), -1, 1)).swapaxes(-1, -2)
    normal = xt @ x
    diagonal = np.arange(5)
    normal[..., diagonal, diagonal] += np.array(
        [0.01, 0.12, 0.25, 0.25, 0.5], dtype=np.float32
    )
    coeff = np.linalg.solve(normal, xt @ target)
    err = change - (x @ coeff).reshape(change.shape)
    wc = weight(valid & CORE)
    noise = np.sqrt(mean(err**2, weight(check)))
    contrast = mean(err, wc)
    energy = np.sqrt(mean(err**2, wc))
    signal = contrast / (noise + 2)
    stable = abs(mean(err.mean(0, keepdims=True), wc)[0]) / (
        2 + mean(err.std(0, keepdims=True), wc)[0]
    )
    features = [stable]
    for v in (signal, abs(signal), energy / (noise + 2), abs(contrast) / (energy + 1)):
        features.extend([v[0], v.mean(axis=0), v.min(axis=0)])
    usable = (
        (fit.sum((1, 2)) >= 32)
        & (check.sum((1, 2)) >= 32)
        & ((valid & CORE).sum((1, 2)) >= 32)
    )
    values = np.column_stack(features)
    values[~usable] = 0
    return values


def compare(stack, inside):
    """Fit local exposure only to scenery around the candidate, with a shared valid mask."""
    require(
        stack.shape == (4, *inside.shape, 4)
        and inside.shape[1:] == (SIDE, SIDE)
        and inside.dtype == bool
        and np.isfinite(stack).all()
    )
    core = inside & CORE
    ring = inside & RING
    good = (core.sum((1, 2)) >= 32) & (ring.sum((1, 2)) >= 64)

    def weights(mask):
        return mask.astype(np.float32) / mask.sum(
            (1, 2), keepdims=True, dtype=np.float32
        ).clip(min=1)

    wc, wr = weights(core), weights(ring)

    def avg(z, weight=wc):
        return np.einsum("...nij,nij->...n", z, weight)

    def broad(z):
        return z[..., None, None]

    def rms(z, weight=wc):
        return np.sqrt(avg(z * z, weight))

    light, dark, saturation, texture = np.moveaxis(stack, -1, 0)
    # Fit gain with shrinkage toward unit slope on weakly textured backgrounds.
    local = light - broad(avg(light, wr))
    gain = (avg(local[0] * local[1:], wr) + 25) / (avg(local[1:] ** 2, wr) + 25)
    gain = gain.clip(0.65, 1.5)
    diff = local[0] - broad(gain) * local[1:]
    noise = rms(diff, wr)
    core_change = avg(diff)
    intensity = rms(diff)
    center = light - broad(avg(light))
    contrast = rms(center)
    fading = 1 - (contrast[0] + 2) / (gain * contrast[1:] + 2)
    change = diff - broad(core_change)
    corr = avg(change * center[1:]) / (2 + rms(change) * contrast[1:])

    def relative(channel):
        delta = channel[0] - channel[1:]
        return avg(delta) - avg(delta, wr)

    # Consistent signal against different references versus a flickering background.
    jitter = rms(diff - diff.mean(axis=0)).mean(axis=0)
    coherence = abs(core_change) / (intensity + 1)
    profile = avg(abs(diff), weights(inside & (RADIUS >= 0.5) & (RADIUS < 0.875)))
    top = avg(diff, weights(core & (Y < 0)))
    bottom = avg(diff, weights(core & (Y > 0)))
    columns = []
    for feature in (
        core_change / (noise + 2),
        abs(core_change) / (noise + 2),
        coherence,
        np.log((intensity + 2) / (noise + 2)),
        (intensity - profile) / (noise + 2),
        fading,
        corr,
        relative(texture),
        relative(dark) / (noise + 2),
        relative(saturation) / (noise + 2),
        (top - bottom) / (noise + 2),
    ):
        columns.extend((feature[0], feature.mean(axis=0), feature.min(axis=0)))
    columns.extend(
        (
            noise.mean(axis=0),
            jitter,
            intensity.mean(axis=0) / (jitter + 2),
            core_change.mean(axis=0) / (jitter + 2),
            # A uniform exposure change leaves only roundoff. Count direction
            # only above one 8-bit level and the observed ring noise floor.
            abs(
                np.where(
                    abs(core_change) >= np.maximum(1.0, noise),
                    np.sign(core_change),
                    0.0,
                ).sum(axis=0)
            )
            / 3,
            (core_change[0] - core_change[-1]) / (2 + noise.mean(axis=0)),
        )
    )
    result = np.column_stack([*columns, corrected(light, inside)])
    require(np.isfinite(result).all())
    result[~good] = 0
    return result


def describe(images, boxes, methods):
    return compare(*samples(images, boxes, methods))
