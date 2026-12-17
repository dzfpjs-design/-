"""Positive-only thermal footprints and robust local multispectral background."""
from scripts.fire_neighborhood_data import X0, Y0


def learn_day(stack, points):
    """Every training point is an independent polar reference. Unlabeled cells are not negatives."""
    import numpy as np
    if not points:
        raise ValueError('没有阳性参考格')
    delta = stack[-1, 0]-stack[-1, 1]
    blocks = np.stack([delta[y-Y0-2:y-Y0+3, x-X0-2:x-X0+3] for x, y in sorted(points)])
    blocks = blocks[np.isfinite(blocks).all(axis=(1, 2))]
    if not len(blocks):
        raise ValueError('参考格影像不完整')
    blocks -= np.median(blocks, axis=(1, 2), keepdims=True)
    scale = np.maximum(1., blocks[:, 1:4, 1:4].max(axis=(1, 2), keepdims=True))
    return np.median(np.clip(blocks/scale, -1., 1.), axis=0)


def template(daily):
    import numpy as np
    w = np.median(np.stack(daily), axis=0)
    w = np.where(w >= .10, w, 0.)
    if w[2, 2] <= 0 or np.count_nonzero(w) < 2:
        raise ValueError('学习到的局地响应不足')
    return w / np.linalg.norm(w)


def _preselect(stack, box):
    import numpy as np
    x0, x1, y0, y1 = box
    yy, xx = np.mgrid[y0-Y0:y1-Y0+1, x0-X0:x1-X0+1]
    bands = stack[-1]
    ring = np.stack([bands[:, yy+j, xx+i] for i in (-3, 0, 3) for j in (-3, 0, 3) if i or j])
    s, l = bands[:, yy, xx]
    d = s-l
    ok = ((s > 255) & (l > 235) & (d >= 1.5)
          & (s-np.median(ring[:, 0], axis=0) >= .75)
          & (d-np.median(ring[:, 0]-ring[:, 1], axis=0) >= .75))
    return np.column_stack((xx[ok], yy[ok]))


def patches(stack, box):
    import numpy as np
    points = _preselect(stack, box)
    indices = np.lib.stride_tricks.sliding_window_view(stack, (11, 11), axis=(-2,-1))
    for start in range(0, len(points), 512):
        xy = points[start:start+512]
        patch = indices[:, :, xy[:, 1]-5, xy[:, 0]-5]
        valid = np.isfinite(patch).all(axis=(0, 1, 3, 4))
        if valid.any():
            yield xy[valid], patch[:, :, valid]


def _robust(a):
    import numpy as np
    mid = np.median(a, axis=-1, keepdims=True)
    spread = 1.4826*np.median(np.abs(a-mid), axis=-1, keepdims=True)
    return mid, np.maximum(.6, spread)


def measure(patch):
    """Fit a per-frame, per-cell local response from two rings with robust slope shrinkage."""
    import numpy as np
    sw, lw = patch[:, 0], patch[:, 1]
    yy, xx = np.mgrid[-5:6, -5:6]
    radius = np.maximum(np.abs(xx), np.abs(yy))
    ring = radius >= 3
    a, b = sw[:, :, ring], lw[:, :, ring]
    sm, ss = _robust(a)
    lm, ls = _robust(b)
    dm, ds = _robust(a-b)
    # Estimate how the spectral gap changes with local longwave temperature.
    # Winsorized covariance and shrinkage toward zero stabilize flat backgrounds.
    dl = np.clip(b-lm, -2.5*ls, 2.5*ls)
    dd = np.clip(a-b-dm, -2.5*ds, 2.5*ds)
    slope = np.clip(np.mean(dl*dd, axis=-1, keepdims=True) /
                    (1 + np.mean(dl*dl, axis=-1, keepdims=True)), -.8, .5)
    match = a-b-slope*(b-lm)
    mm, ms = _robust(match)
    s = sw[:, :, 3:8, 3:8].reshape(*sw.shape[:2], 25)
    l = lw[:, :, 3:8, 3:8].reshape(*sw.shape[:2], 25)
    return dict(s=s-sm, d=s-l-dm, matched=s-l-slope*(l-lm)-mm, l=l-lm, ss=ss, ds=ds, ms=ms)


def responses(data, w):
    import numpy as np
    w = w.ravel()
    def project(arr, scale):
        # Remove any remaining local offset before testing the measured footprint.
        level = np.median(arr, axis=-1, keepdims=True)
        residual = arr-level
        amp = np.sum(residual*w, axis=-1)
        energy = np.sum(residual**2, axis=-1)
        shape = amp / np.sqrt(energy + scale[:, :, 0]**2)
        snr = amp / scale[:, :, 0]
        fit = amp / np.sqrt(scale[:, :, 0]**2 + np.maximum(energy-amp**2, 0)/8)
        return shape, snr, fit
    vs, zs, fs = project(data['s'], data['ss'])
    vd, zd, fd = project(data['matched'], data['ms'])
    center = np.minimum(data['s'][:, :, 12], data['matched'][:, :, 12])
    strength = np.minimum(zd, zs)
    fit = np.minimum(fs, fd)
    cosine = np.maximum(0., np.minimum(vs, vd))
    healthy = (center > 1) & (strength > 3)
    curves = dict(
        compact=fit,
        intensity=strength,
        cosine=cosine*np.minimum(1., strength/8),
        blend=cosine*np.log1p(np.maximum(fit, 0.)),
        power=fit*cosine,
    )
    output = {}
    for name, curve in curves.items():
        a = np.where(healthy,curve,0.)
        stability = np.minimum(a[-1], np.maximum(a[0], a[1]))
        output[name] = stability + .20*a[-1]
        output[name][stability<=0] = 0.
    return output


def candidates(stack, box, kernel):
    result = {}
    for xy, windows in patches(stack, box):
        values = responses(measure(windows), kernel)
        for j, (u, v) in enumerate(xy):
            if values['compact'][j] > 0:
                result[int(u)+X0, int(v)+Y0] = {k: float(a[j]) for k, a in values.items()}
    return result


def pick(scores, primary, budget, method, *, night=True):
    if not night or budget <= 0:
        return []
    selected = []
    old = set(primary)
    for p in sorted(scores, key=lambda q: (-scores[q][method], q)):
        if not scores[p][method] > 0:
            continue
        x, y = p
        if any((x+i, y+j) in old for i in (-1,0,1) for j in (-1,0,1)):
            continue
        selected.append(p)
        old.add(p)
        if len(selected) == budget:
            break
    return selected
