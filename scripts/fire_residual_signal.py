"""Offline, positive-only calibration of AHI footprints at several spatial scales."""
from scripts import fire_neighborhood_signal as source
from scripts.fire_neighborhood_data import X0, Y0


def calibration(stack, singles):
    """One vote per known isolated positive, including missed and weak cases."""
    import numpy as np
    patches = []
    for x, y in sorted(singles):
        x, y = x-X0, y-Y0
        gap = stack[-1, 0, y-2:y+3, x-2:x+3]-stack[-1, 1, y-2:y+3, x-2:x+3]
        if np.isfinite(gap).all():
            patches.append(gap)
    if not patches:
        raise ValueError('没有可定位的独立训练格')
    cubes = np.stack(patches)
    # Use only the positive core, normalise before combining dates of different fire extent.
    core = np.maximum(cubes[:, 1:4, 1:4]-np.median(cubes, axis=(1, 2), keepdims=True), 0.)
    yy, xx = np.mgrid[-1:2, -1:2]
    weight = core / np.maximum(1., core.sum((1, 2), keepdims=True))
    return np.median(np.column_stack([(weight*axis).sum((1, 2)) for axis in (xx, yy)]), axis=0)


def kernels(offset):
    """Compare a subpixel source and more diffuse footprints without shifting any pixel."""
    import numpy as np
    x, y = offset
    yy, xx = np.mgrid[-2:3, -2:3]
    out = {}
    for key, scale in [('narrow', .55), ('medium', .75), ('broad', 1.)]:
        response = np.exp(-((xx-x)**2+(yy-y)**2)/(2*scale**2))
        out[key] = response / np.linalg.norm(response)
    return out


def geometry(patch, offset):
    import numpy as np
    gap = patch[:, 0]-patch[:, 1]
    yy, xx = np.mgrid[-5:6, -5:6]
    radius = np.maximum(np.abs(xx), np.abs(yy))
    annulus = gap[:, :, radius >= 3]
    background = np.median(annulus, axis=-1, keepdims=True)
    excess = np.maximum(0., gap[:, :, radius <= 1]-background-.5)
    weight = excess / np.maximum(1., excess.sum(-1, keepdims=True))
    centres = np.stack([(weight*axis[radius <= 1]).sum(-1) for axis in (xx, yy)], axis=-1)
    shift = np.linalg.norm(centres[-1]-offset, axis=-1)
    drift = np.minimum(*(np.linalg.norm(centres[-1]-earlier, axis=-1) for earlier in centres[:-1]))
    outer = np.maximum(0., gap[-1, :, :, :][:, (radius >= 2) & (radius <= 3)]-background[-1]-.5)
    spill = np.linalg.norm(outer, axis=-1) / np.maximum(1., np.linalg.norm(excess[-1], axis=-1))
    return shift, drift, spill


def score(stack, box, kernel, offset):
    import numpy as np
    result = {}
    bank = kernels(offset)
    centered = kernels((0., 0.))['narrow']
    for xy, patch in source.patches(stack, box):
        data = source.measure(patch)
        prior = source.responses(data, kernel)['blend']
        variants = {k: source.responses(data, w)['blend'] for k, w in bank.items()}
        shift, drift, spill = geometry(patch, offset)
        variants['prior'] = prior
        variants['fitted'] = np.maximum.reduce(list(variants.values()))
        variants['stable'] = variants['fitted'] / np.sqrt(1.+shift**2+drift**2)
        variants['isolated'] = variants['stable'] / np.sqrt(1.+spill**2)
        variants['corrected'] = variants['narrow'] / np.sqrt((1.+shift**2+drift**2)*(1.+spill**2))
        variants['centered'] = source.responses(data, centered)['blend']
        for i, (x, y) in enumerate(xy):
            if variants['fitted'][i] > 0 or variants['centered'][i] > 0:
                result[int(x)+X0, int(y)+Y0] = {k: float(v[i]) for k, v in variants.items()}
    return result
