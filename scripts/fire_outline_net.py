"""Compare human smoke-core supervision against weak rectangles with identical inputs."""
import cv2
import numpy as np
import torch
from torch.nn import functional as F

from scripts import fire_bounds_model as bounds
from scripts.fire_onset import require

METHODS = ('rectangle', 'contour')
N = bounds.N
SIDE = 4 * N


def target(label, rect, points):
    origin, span = np.float32(rect).reshape(2, 2)
    truth = np.float32(label['box']).reshape(2, 2)
    box = (truth - origin) / span
    polygon = None
    if points is not None:
        xy = np.float32(points)
        size = np.float32(label['size'])
        require(xy.ndim == 2 and xy.shape[1] == 2 and len(xy) >= 3 and
                ((xy >= 0) & (xy <= size)).all(), 'Invalid smoke polygon')
        polygon = (xy / size - origin) / span
    return box, polygon


def features(pixels, flip=False, scale=1., shift=(0., 0.), gain=1.):
    # Joint resampling keeps the earlier exposures and the annotation registered.
    width = pixels.shape[0]
    sign = -1 if flip else 1
    m = np.diag([sign, 1]) * (SIDE * scale / width)
    matrix = np.column_stack((m, (SIDE-1)/2 + SIDE*np.asarray(shift) - m.sum(1)*(width-1)/2))
    x = cv2.warpAffine(pixels, matrix, (SIDE, SIDE), borderMode=cv2.BORDER_REFLECT_101).astype(np.float32)
    now, last, middle, oldest, blue, red = x.transpose(2, 0, 1)

    def change(a, b):
        d = a - b
        return (d - d.mean()) * gain / 9

    return np.clip(np.stack([
        (now-120)/64, (blue-red)/32, (now-blue)/24, (now-red)/24,
        change(now, last), change(now, middle), change(now, oldest), change(last, oldest),
        change(middle, oldest), change(now, cv2.GaussianBlur(now, (9, 9), 2)),
        change(oldest, cv2.GaussianBlur(oldest, (9, 9), 2)),
        change(cv2.GaussianBlur(now, (7, 7), 1.5), cv2.GaussianBlur(oldest, (7, 7), 1.5))
    ]), -4., 4.).astype(np.float32)


def transform(box, polygon, use_contours, flip, scale, shift):
    mask = np.zeros((N*4, N*4), np.uint8)
    if box is None:
        return np.zeros(4, np.float32), mask[::4, ::4].astype(np.float32)

    def move(p):
        return (p - .5) * np.float32([-scale if flip else scale, scale]) + .5 + shift

    edges = np.sort(move(box), axis=0).clip(0, 1).ravel().astype(np.float32)
    x, y, u, v = edges
    if use_contours and polygon is not None:
        points = move(polygon)
    else:
        points = np.array([[x, y], [x, v], [u, v], [u, y]])
    cv2.fillPoly(mask, [np.round(points*SIDE-.5).astype(np.int32)], 1)
    small = mask.reshape(N, 4, N, 4).mean((1, 3), dtype=np.float32)
    return edges, small


def loss(output, boxes, masks):
    flag, sides, core = output
    pos = (boxes[:, 2] > boxes[:, 0]).float()
    bce = F.binary_cross_entropy_with_logits(flag, pos, reduction='none')
    presence = (bce * (1 - (-bce).exp())).mean()
    axis = torch.arange(N, device=boxes.device, dtype=torch.float32)
    center = (boxes * N - .5).clamp(0, N - 1)
    soft = (1 - (axis - center.unsqueeze(-1)).abs()).clamp_min(0)
    dfl = -(soft * sides.log_softmax(-1)).sum(-1).mean(-1)
    pred = bounds.decode(sides)
    lo, hi = pred.chunk(2, dim=1)
    a, b = boxes.chunk(2, dim=1)
    overlap = (torch.minimum(b, hi) - torch.maximum(a, lo)).clamp_min(0).prod(1)
    union = ((b-a).prod(1) + (hi-lo).clamp_min(0).prod(1) - overlap).clamp_min(1e-6)
    geometry = 1 - overlap/union + 4 * (pred-boxes).abs().mean(1)
    raw = F.binary_cross_entropy_with_logits(core, masks, reduction='none')
    pixels = (raw * (1 + 12*masks)).mean((1, 2))
    prob = core.sigmoid()
    dice = 1 - (2*(prob*masks).sum((1, 2))+1)/((prob+masks).sum((1, 2))+1)
    main = (pos*(dfl + geometry + .7*dice)).sum()/pos.sum().clamp_min(1)
    return 2*presence + main + pixels.mean()


def project(edges, rect):
    require(np.isfinite(edges).all(), 'Non-finite coordinates')
    x, y, w, h = rect
    a, b, c, d = np.clip(np.float64(edges)*[w, h, w, h]+[x, y, x, y], 0, 1).tolist()
    return [a, b, c, d] if a < c and b < d else None


@torch.inference_mode()
def predict(models, rows, device):
    """Never substitute a training crop or a previous position for a missing peak."""
    results = [dict(key=v['key'], state=v['state'], scores={}) for v in rows]
    valid = [i for i, v in enumerate(rows) if v['state'] == 'ok']
    for start in range(0, len(valid), 48):
        ix = valid[start:start+48]
        x = np.stack([features(rows[i]['observed']['pixels']) for i in ix])
        batch = torch.from_numpy(x).to(device)
        for method, model in models.items():
            flag, sides, _ = model.eval()(batch)
            edges = bounds.decode(sides).cpu().numpy()
            for i, delta, extent in zip(ix, flag.cpu().tolist(), edges, strict=True):
                row = rows[i]
                score = row['peak']['score'] + .5*delta
                require(np.isfinite(score), 'Invalid confidence')
                box = project(extent, row['observed']['rect'])
                if box is not None:
                    results[i]['scores'][method] = dict(score=score, box=box)
    return results
