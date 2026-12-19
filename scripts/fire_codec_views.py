"""Full-field smoke features, source pixels only. No access to future camera frames."""
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
import cv2
import numpy as np

from scripts.fire_codec_pairs import inputs
from scripts.fire_feature_maps import checked
from scripts.fire_fine_data import align, references
from scripts.fire_prior_cues import require

SIZE = (480, 320)


def evidence(folder, record, mode):
    img = cv2.imdecode(np.frombuffer(checked(folder/(record['digest']+'.'+mode+'.jpg'), record[mode]),
                                    np.uint8), cv2.IMREAD_COLOR | cv2.IMREAD_IGNORE_ORIENTATION)
    require(img is not None and list(img.shape[1::-1]) == record['size'])
    small = cv2.resize(img, SIZE, interpolation=cv2.INTER_AREA)
    gray = cv2.cvtColor(small, cv2.COLOR_BGR2GRAY)
    return small, gray


def features(current, earlier):
    """Align both prior views. Ignore missing borders instead of treating them as motion."""
    now, gray = current
    history = []
    for old, old_gray in earlier:
        if old.shape != now.shape:
            return None
        shift = align(gray, old_gray)
        if shift is None:
            return None
        dx, dy = shift*.5  # align() returns the shift at twice the matching resolution.
        view = cv2.warpAffine(old, np.float32([[1,0,dx],[0,1,dy]]), SIZE, dst=now.copy(),
                              flags=cv2.INTER_LINEAR, borderMode=cv2.BORDER_TRANSPARENT)
        history.append(view)
    recent, distant = history

    def residue(x,y):
        delta = cv2.subtract(x,y,dtype=cv2.CV_16S)
        # Local illumination shifts occur over a much larger area than distant smoke.
        offset = cv2.blur(delta,(55,55))
        return cv2.addWeighted(
            delta, 5., offset, -5., 128., dtype=cv2.CV_8U)

    def texture(x):
        lum = cv2.cvtColor(x, cv2.COLOR_BGR2GRAY)
        return cv2.blur(cv2.absdiff(lum, cv2.blur(lum,(5,5))), (3,3))

    return np.dstack((now, residue(now,recent), residue(recent,distant),
                      texture(now), texture(recent), texture(distant)))


def groups(records):
    result = defaultdict(list)
    for i, rec in enumerate(records):
        result[rec['group']].append(i)
    return [sorted(indices,key=lambda i:records[i]['stamp']) for indices in result.values()]


def samples(root, pin, name, records, *, paired):
    encoded = inputs(root, pin, name, records)
    modes = ('watch','plain') if paired else ('watch',)
    def prepare(indices):
        sequence = [records[i] for i in indices]
        require(len({r['site'] for r in sequence}) == 1)
        by_stamp = {records[i]['stamp']:i for i in indices}
        refs = references(sequence)
        frames = [{i:evidence(root/name,encoded[i],mode) for i in indices} for mode in modes]
        for i in indices:
            at = records[i]['stamp']
            earlier = [by_stamp[k] for k in refs[at]]
            if len(earlier) != 2:
                yield i,'history',None
                continue
            require(all(records[j]['stamp'] < at for j in earlier))
            arrays = [features(f[i], [f[j] for j in earlier]) for f in frames]
            if any(a is None for a in arrays):
                yield i,'alignment',None
                continue
            yield i,'ok',np.stack(arrays)
    result = [None]*len(records)
    def camera(indices):
        return list(prepare(indices))
    with ThreadPoolExecutor(6) as pool:
        for batch in pool.map(camera,groups(records)):
            for i,state,images in batch:
                result[i] = (state,images)
    require(all(r is not None for r in result))
    return result
