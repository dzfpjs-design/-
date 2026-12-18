"""Local, additive review ranking from verified event labels.

The primary alarm and existing review rules remain authoritative. The logistic
score only ranks *additional* review requests, not the probability of fire.
No raw media, identities or source records are persisted in a fitted model.
"""
from math import exp, isfinite, sqrt
import re

_VERSION = 1
_DIM = 12
_CUT = .80
_MAX_ROWS = 10_000
_ROUNDS = 120
_L2 = .04
_SHA = re.compile('[0-9a-f]{64}')


def _number(x, lo=0., hi=1.):
    return type(x) in (float, int) and lo <= x <= hi and isfinite(x)


def _weights(hashes):
    if (not isinstance(hashes, list) or len(hashes) != 2
            or not all(isinstance(key, str) and _SHA.fullmatch(key) for key in hashes)
            or hashes[0] == hashes[1]):
        raise ValueError('请核对烟雾主模型与辅助模型的权重版本。')
    return list(hashes)


def _box(value):
    if value is None:
        return 0.
    if (not isinstance(value, list) or len(value) != 4 or not all(_number(x) for x in value)
            or value[0] >= value[2] or value[1] >= value[3]):
        raise ValueError('请核对疑点范围。')
    return (value[2]-value[0]) * (value[3]-value[1])


def localized(row, region, threshold=.5):
    """Evaluate the proposed position, never select a box by consulting the reviewer."""
    if region is None:
        return True  # Earlier reviews only judged the whole frame.
    area = _box(region)
    a, b = row.get('smoke_probability'), row.get('secondary_score')
    box = row.get('box')
    if (_number(a) and a < threshold and not row.get('follow_up')
            and _number(b) and row.get('secondary_box') and (not box or b > a)):
        box = row['secondary_box']
    if not box:
        return False
    other = _box(box)
    intersection = max(0., min(region[2],box[2])-max(region[0],box[0])) * max(
        0., min(region[3],box[3])-max(region[1],box[1]))
    return intersection > 0 and intersection >= .5*(area+other-intersection)


def counts_as_error(report):
    return bool(report and (report['false'] or report.get('misplaced')))


def validate_mark(frame):
    region = frame.data.get('region')
    if region is not None and (frame.label != 'smoke' or not _box(region)):
        raise ValueError('请核对烟羽标记。')


def credit(report,frame):
    """An added review of the wrong area must not pass an independent challenge."""
    if frame.label == 'clear':
        report['false'] += 1
    elif not localized(frame.data['features'],frame.data.get('region'),frame.data['features'].get('threshold',.5)):
        report['misplaced'] = report.get('misplaced',0)+1
    else:
        report['found'] += 1


def _inputs(row, models, threshold):
    if not isinstance(row, dict) or _weights(row.get('models')) != models:
        raise ValueError('识别模型版本不同，请重新核对。')
    if 'threshold' in row and (not _number(row['threshold']) or row['threshold'] != threshold):
        raise ValueError('告警线已变化，请重新评估。')
    a, b = row.get('smoke_probability'), row.get('secondary_score')
    count = row.get('support_count')
    if not _number(a) or not _number(b):
        raise ValueError('缺少有效的双模型分值。')
    if type(count) is not int or not 0 <= count <= 10000 or type(row.get('follow_up')) is not bool:
        raise ValueError('缺少可靠的连续观测或原补查记录。')
    if 'box' not in row or 'secondary_box' not in row:
        raise ValueError('缺少疑点范围记录。')
    primary, auxiliary = row['box'], row['secondary_box']
    area, other = _box(primary), _box(auxiliary)
    overlap = 0.
    if area and other:
        width = max(0., min(primary[2], auxiliary[2])-max(primary[0], auxiliary[0]))
        height = max(0., min(primary[3], auxiliary[3])-max(primary[1], auxiliary[1]))
        intersection = width*height
        overlap = intersection / (area + other - intersection)
    features = (a, b, a*b, abs(a-b), float(area > 0), float(other > 0),
                sqrt(area), sqrt(other), overlap, min(count, 4)/4,
                float(area >= .15), float(other >= .15))
    # Never let this auxiliary head downgrade a primary hit, take credit
    # for an existing review, or promote an unlocalized/broad response.
    baseline = a >= threshold or row['follow_up']
    compact = max(area, other) < .15 and (area > 0 or other > 0)
    eligible = not baseline and compact and max(a, b) >= .2 and (count >= 2 or overlap >= .25)
    return features, baseline, eligible


def _sigmoid(z):
    return 1/(1+exp(-max(-40., min(40., z))))


def _normalize(features, center, scale):
    return [max(-4., min(4., (x-mu)/sd)) for x, mu, sd in zip(features, center, scale, strict=True)]


def _fit(groups, models, threshold):
    # Each class has equal mass. Within a class each incident contributes
    # equally, regardless of clip length or reporting frequency.
    counts = {y:sum(rows[0][0] == y for rows in groups.values()) for y in (False, True)}
    examples = [(int(y), x, .5/(counts[y]*len(groups[g])))
                for g in sorted(groups) for y, x, _, _ in groups[g]]
    center = [sum(w*x[j] for _, x, w in examples) for j in range(_DIM)]
    scale = [max(.1, sqrt(sum(w*(x[j]-center[j])**2 for _, x, w in examples))) for j in range(_DIM)]
    training = [(y, _normalize(x, center, scale), w) for y, x, w in examples]
    bound = .25*sum(w*(1+sum(t*t for t in x)) for _, x, w in training)+_L2
    weights, intercept = [0.]*_DIM, 0.
    for _ in range(_ROUNDS):
        gradient = [_L2*t for t in weights]
        bias = 0.
        for y, x, w in training:
            dz = w*(_sigmoid(intercept+sum(a*b for a, b in zip(weights, x, strict=True)))-y)
            bias += dz
            for j in range(_DIM):
                gradient[j] += dz*x[j]
        intercept -= bias/bound
        for j in range(_DIM):
            weights[j] -= gradient[j]/bound
    return dict(version=_VERSION, models=models, threshold=threshold, cut=_CUT, center=center,
                scale=scale, weights=weights, intercept=intercept)


def _infer(model, features, eligible):
    normalized = _normalize(features, model['center'], model['scale'])
    value = model['intercept']+sum(a*b for a,b in zip(model['weights'], normalized, strict=True))
    score = _sigmoid(value)
    return dict(score=score, follow_up=eligible and score >= _CUT)


def predict(model, row):
    """Return only an incremental review, never an instruction to clear or alert."""
    if (not isinstance(model, dict) or type(model.get('version')) is not int
            or model['version'] != _VERSION or model.get('cut') != _CUT
            or not _number(model.get('threshold')) or not model['threshold']
            or not _number(model.get('intercept'), -100., 100.)):
        raise ValueError('补查模型不可用，请恢复已验证版本。')
    for name, minimum in [('center', -1.), ('scale', .1), ('weights', -100.)]:
        values = model.get(name)
        if (not isinstance(values, list) or len(values) != _DIM
                or not all(_number(x, minimum, 100.) for x in values)):
            raise ValueError('补查参数不完整，请重新核对。')
    features, _, eligible = _inputs(row, _weights(model.get('models')), model['threshold'])
    return _infer(model, features, eligible)


def train(rows, *, threshold=.5):
    """Fit a fixed recipe on train events and assess once on separate events.

    Inputs must already be authorized, human-verified and assigned to a stable
    split upstream. No holdout data participate in fitting or cutoff selection.
    """
    if not _number(threshold) or not threshold:
        raise ValueError('请核对烟雾告警线。')
    training, holdout = {}, {}
    mismatches = set()
    seen = set()
    models = None
    if rows is None:
        raise ValueError('请先积累核查记录。')
    for i, row in enumerate(rows):
        if i >= _MAX_ROWS:
            raise ValueError('样本过多，请分批核对。')
        if not isinstance(row, dict) or type(row.get('positive')) is not bool:
            raise ValueError('请先确认每条记录的核查结论。')
        group = row.get('group')
        split = row.get('split')
        if not isinstance(group, str) or not group.strip() or split not in ('train','holdout'):
            raise ValueError('样本缺少事件归属或验证分组。')
        group = group.strip()
        groups, other = (training, holdout) if split == 'train' else (holdout, training)
        if group in other:
            raise ValueError('同一事件不能同时用于训练和独立验证。')
        if group in groups and groups[group][0][0] != row['positive']:
            raise ValueError('同一事件的核查结论不一致，请先复核。')
        if 'frame_sha256' in row:
            fingerprint = row['frame_sha256']
            if not isinstance(fingerprint, str) or not _SHA.fullmatch(fingerprint) or fingerprint in seen:
                raise ValueError('请核对重复画面或缺失的原图摘要。')
            seen.add(fingerprint)
        if models is None:
            models = _weights(row.get('models'))
        entry = (row['positive'], *_inputs(row, models, threshold))
        if row.get('region') is not None:
            if not row['positive']:
                raise ValueError('只有确认有烟的画面可以标记烟羽。')
            if not localized(row,row['region'],threshold):
                mismatches.add((split,group,len(groups.get(group,()))))
        groups.setdefault(group, []).append(entry)

    report = {}
    # Keep every held-out event in the denominator. Never teach the ranker
    # that a distant high-scoring cloud is a true detection of a marked plume.
    if mismatches:
        for key in list(training):
            good = [x for i,x in enumerate(training[key]) if ('train',key,i) not in mismatches]
            if good:
                training[key] = good
            else:
                del training[key]
    for prefix, batch in [('train', training), ('holdout', holdout)]:
        yes = sum(int(x[0][0]) for x in batch.values())
        report[prefix+'_positive'] = yes
        report[prefix+'_negative'] = len(batch)-yes
    if min(report.values()) < 2:
        raise ValueError('训练与独立验证各需至少两起确认有烟和两起排除烟雾的事件。')
    model = _fit(training, models, threshold)
    report.update(baseline_hits=0, candidate_hits=0, baseline_false=0, candidate_false=0,
                  added_true_frames=0, added_false_frames=0)
    misplaced = 0
    for key,group in holdout.items():
        label = 'hits' if group[0][0] else 'false'
        original, extended = False, False
        for i,(positive, x, baseline, eligible) in enumerate(group):
            added = _infer(model, x, eligible)['follow_up']
            if ('holdout',key,i) in mismatches:
                misplaced += int(added)
                continue
            original |= baseline
            extended |= baseline or added
            if added:
                report['added_true_frames' if positive else 'added_false_frames'] += 1
        report['baseline_'+label] += int(original)
        report['candidate_'+label] += int(extended)
    if misplaced:
        report['misplaced'] = misplaced
        reason = '新增补查位置与标记的烟羽不符，保留原方案。'
    elif report['candidate_false'] > report['baseline_false'] or report['added_false_frames']:
        reason = '新增补查涉及已排除的事件，保留原方案。'
    elif report['candidate_hits'] <= report['baseline_hits']:
        reason = '独立验证没有覆盖更多有烟事件，保留原方案。'
    else:
        reason = ''
    return dict(model=model, report=report, recommended=not reason,
                reason=reason or '独立验证覆盖更多有烟事件，未增加误报，待负责人确认。')
