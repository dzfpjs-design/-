"""Fixed image-level scoring for SAINetset. No event or camera-day inference."""
from numbers import Real
import re


_FIELDS = {'sha', 'primary', 'secondary', 'primary_box', 'secondary_box', 'alarm', 'base', 'visibility'}


def _unit(value):
    # The closed interval also excludes infinities and NaN.
    return isinstance(value, Real) and not isinstance(value, bool) and 0 <= value <= 1


def _box(box):
    if not (isinstance(box, (tuple, list)) and len(box) == 4 and all(map(_unit, box))
            and box[0] < box[2] and box[1] < box[3]):
        raise ValueError('Expected one normalized xyxy box')
    return tuple(map(float, box))


def _iou(a, b):
    x, y, r, s = a
    l, t, u, v = b
    overlap = max(0, min(r, u) - max(x, l)) * max(0, min(s, v) - max(y, t))
    if not overlap:
        return 0.
    return overlap / ((r - x) * (s - y) + (u - l) * (v - t) - overlap)


def _counts(candidate):
    return dict(images=0, positive=0, empty=0, methods={
        name: dict(positive_triggered=0, iou_10=0, iou_50=0, empty_triggered=0)
        for name in (('primary','secondary','candidate','alarm') if candidate else ('primary','secondary','alarm'))
    })


def score(truth, predictions, *, candidate=False):
    """Return image counts, overall and by visibility, for the frozen decisions.

    A positive image has at least one annotated box. Each triggered method can
    match at most once per image, using only its supplied top box against any
    annotation. A trigger without a box counts but cannot localize. The alarm
    decision and its box come directly from the saved operating policy.
    """
    if not isinstance(truth, dict) or not truth or not isinstance(predictions, list):
        raise ValueError('Expected a nonempty truth map and a list of predictions')
    remaining = set(truth)
    if not all(isinstance(key, str) and re.fullmatch('[0-9a-f]{64}', key) for key in remaining):
        raise ValueError('Invalid SHA-256 image key')
    overall = _counts(candidate)
    groups = {}
    for row in predictions:
        if not isinstance(row, dict) or not _FIELDS.issubset(row):
            raise ValueError('Incomplete prediction')
        sha = row['sha']
        if not isinstance(sha, str) or sha not in remaining:
            raise ValueError('Duplicate or unexpected prediction')
        remaining.remove(sha)
        if not isinstance(truth[sha], list):
            raise ValueError('Expected an annotation list, empty for a negative image')
        boxes = [_box(b) for b in truth[sha]]
        visibility = row['visibility']
        if not isinstance(visibility, str) or not visibility or visibility.strip() != visibility:
            raise ValueError('Invalid visibility')
        if not _unit(row['primary']) or not _unit(row['secondary']) or type(row['alarm']) is not bool:
            raise ValueError('Invalid probability or alarm decision')
        if visibility not in groups:
            groups[visibility] = _counts(candidate)
        totals = overall, groups[visibility]
        for counts in totals:
            counts['images'] += 1
            counts['positive' if boxes else 'empty'] += 1
        choices = [
            ('primary', row['primary'] >= .5, row['primary_box']),
            ('secondary', row['secondary'] >= .5, row['secondary_box']),
            ('alarm', row['alarm'], row['base']),
        ]
        if candidate:
            if not _unit(row.get('candidate')) or 'candidate_box' not in row:
                raise ValueError('Incomplete candidate prediction')
            choices.append(('candidate',row['candidate']>=.5,row['candidate_box']))
        for name, fired, raw in choices:
            box = None if raw is None else _box(raw)
            if not fired:
                continue
            best = max((_iou(box, b) for b in boxes), default=0.) if box else 0.
            for counts in totals:
                method = counts['methods'][name]
                method['positive_triggered' if boxes else 'empty_triggered'] += 1
                method['iou_10'] += best >= .1
                method['iou_50'] += best >= .5
    if remaining:
        raise ValueError('Missing predictions')
    return dict(unit='image', **overall, by_visibility=dict(sorted(groups.items())))
