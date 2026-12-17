"""Offline repeat-scan support for weak AHI nighttime candidates. No live API."""
import math

from scripts import fire_neighborhood_data as data
from scripts import fire_neighborhood_signal as spatial


def normalized(window):
    """Two independently scaled projections, retaining all three time samples."""
    import numpy as np
    channels = []
    for signal, scale in (('s', 'ss'), ('matched', 'ms')):
        a = window[signal]
        channels.append((a - np.median(a, axis=-1, keepdims=True)) / window[scale])
    return np.stack(channels)


def sample_background(stack):
    """Systematic unlabelled land-area sample, without choosing observed 'negatives'."""
    import numpy as np
    x0, x1, y0, y1 = data.AREA
    views = np.lib.stride_tricks.sliding_window_view(stack, (11, 11), axis=(-2, -1))
    sample = views[:, :, y0-data.Y0-5:y1-data.Y0-4:5, x0-data.X0-5:x1-data.X0-4:5]
    sample = sample.reshape(3, 2, -1, 11, 11)
    valid = np.isfinite(sample).all(axis=(0, 1, 3, 4))
    if valid.sum() < 1024:
        raise ValueError('insufficient complete background samples')
    return normalized(spatial.measure(sample[:, :, valid]))


def daily_correlations(residuals, kernel):
    """Pearson correlations of winsorized projections, pairs 01, 02, 12."""
    import numpy as np
    if (residuals.ndim != 4 or residuals.shape[:2] != (2, 3)
            or residuals.shape[2] < 1024 or residuals.shape[3] != 25):
        raise ValueError('invalid background tensor')
    z = np.clip(np.sum(residuals * kernel.ravel(), axis=-1), -2.5, 2.5)
    if not np.isfinite(z).all() or (np.std(z, axis=-1) < 1e-6).any():
        raise ValueError('invalid background variance')
    return np.stack([np.corrcoef(channel)[np.triu_indices(3, 1)] for channel in z])


def denominators(correlations):
    import numpy as np
    rho = np.asarray(correlations, dtype=float)
    if rho.shape != (2, 3) or not np.isfinite(rho).all() or (np.abs(rho) > 1).any():
        raise ValueError('invalid scan correlations')
    # Do not grant extra sensitivity for anticorrelation.
    return np.sqrt(3. + 2. * np.maximum(0., rho).sum(axis=1))


def support(z, centers, correlations):
    """Limit each scan's leverage. An old peak cannot substitute for current evidence."""
    import numpy as np
    if z.ndim != 3 or z.shape[:2] != (2, 3) or centers.shape != z.shape:
        raise ValueError('need two channels, three scans and aligned centers')
    valid = np.isfinite(z).all(axis=(0, 1)) & np.isfinite(centers).all(axis=(0, 1))
    weak = ((z > 2.) & (centers > 1.)).all(axis=0)
    strong = ((z > 3.) & (centers > 1.)).all(axis=0)
    baseline = strong[-1] & strong[:-1].any(axis=0)
    pooled = np.clip(z, -4., 4.).sum(axis=1) / denominators(correlations)[:, None]
    accept = (valid & ~baseline & weak[-1] & weak[:-1].any(axis=0)
              & (pooled > 3.).all(axis=0))
    return accept, pooled.min(axis=0)


def inspect(stack, box, kernel, correlations):
    """Identical preselection, centering and original scoring. A separate pool only."""
    import numpy as np
    if stack.shape != (3, 2, *data.SHAPE) or kernel.shape != (5, 5):
        raise ValueError('invalid AHI stack or projection kernel shape')
    if (not np.isfinite(kernel).all() or (kernel < 0.).any()
            or not np.isclose(np.linalg.norm(kernel), 1.) or kernel[2, 2] <= 0):
        raise ValueError('invalid AHI projection kernel')
    denominators(correlations)
    # Recheck physical limits even on externally reconstructed stacks.
    if not np.issubdtype(stack.dtype, np.floating):
        raise ValueError('floating Kelvin stack required')
    valid = (stack >= 120.) & (stack <= np.array([500., 400.])[None, :, None, None])
    stack = np.where(valid, stack, np.nan)
    prior, extra = {}, {}
    for xy, patch in spatial.patches(stack, box):
        features = spatial.measure(patch)
        old = spatial.responses(features, kernel)
        z = np.sum(normalized(features) * kernel.ravel(), axis=-1)
        centers = np.stack([features[k][:, :, 12] for k in ('s', 'matched')])
        accepted, pooled = support(z, centers, correlations)
        for j, (x, y) in enumerate(xy):
            point = (int(x) + data.X0, int(y) + data.Y0)
            if old['compact'][j] > 0:
                prior[point] = {'prior': float(old['blend'][j])}
            elif accepted[j]:
                extra[point] = {'pooled': float(pooled[j]),
                                'current': float(z[:, -1, j].min())}
    return prior, extra


def replace_tail(queue, extra, primary, recurring, *, night):
    """Keep every main alarm and >=75% of the prior suggestions, with spatial exclusion."""
    if not night:
        return []
    if len(set(queue)) != len(queue) or set(queue) & set(primary):
        raise ValueError('invalid prior queue')
    fresh = {p: v for p, v in extra.items() if p not in recurring
             and math.isfinite(v['pooled']) and v['pooled'] > 3
             and math.isfinite(v['current']) and v['current'] > 2}
    picks = spatial.pick(fresh, set(primary) | set(queue), len(queue) // 4, 'pooled')
    return queue[:len(queue)-len(picks)] + picks
