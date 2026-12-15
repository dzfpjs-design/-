"""Offline acoustic leads for review. No publishing, equipment actions or incident decisions.

The optional ridge head consumes a complete, verified YAMNet classification. It does not
change the pinned runtime or represent a low score as proof that an event did not occur.
"""
from __future__ import annotations

from array import array
from dataclasses import dataclass
from hashlib import sha256
import json
import math
from struct import Struct
import sys

from . import local_sound

LABELS = ('chainsaw', 'crackling_fire', 'helicopter', 'bird', 'rain', 'dog', 'other')
SCHEMA = 'forest-sound-mean-max-ridge-v1'
_CHANNELS = 521
_WIDTH = 2 * _CHANNELS
_HEADER = Struct('<4sI4s4sIHHIIHH4sI')


def _finite_in(value, low, high):
    return type(value) in (int, float) and low <= value <= high


def features(scores):
    """Square-root and normalize concatenated mean and peak scores over full windows."""
    if not isinstance(scores, (list, tuple)) or not 1 <= len(scores) <= 124:
        raise ValueError('需提供完整的声音窗口')
    sums = [0.0] * _CHANNELS
    peaks = [0.0] * _CHANNELS
    for row in scores:
        if not isinstance(row, (list, tuple)) or len(row) != _CHANNELS:
            raise ValueError('声音分类维度不符')
        for i, score in enumerate(row):
            if not _finite_in(score, 0, 1):
                raise ValueError('无效的声音分类分值')
            sums[i] += score
            peaks[i] = max(peaks[i], score)
    values = [x / len(scores) for x in sums] + peaks
    total = math.fsum(values)
    if not total:
        return (0.0,) * _WIDTH
    return tuple(math.sqrt(x / total) for x in values)


@dataclass(frozen=True)
class Lead:
    label: str | None
    response: float
    margin: float
    head_sha256: str


@dataclass(frozen=True)
class AcousticHead:
    coefficients: tuple[tuple[float, ...], ...]
    minimum: float
    gap: float
    digest: str

    @classmethod
    def load(cls, blob: bytes, *, expected_sha256: str) -> AcousticHead:
        """The expected digest is supplied independently by the evaluator."""
        if not isinstance(blob, bytes) or not 0 < len(blob) <= 512_000:
            raise ValueError('声音分类器大小不符')
        digest = sha256(blob).hexdigest()
        if digest != expected_sha256:
            raise ValueError('声音分类器摘要不符')
        try:
            obj = json.loads(blob)
        except (ValueError, RecursionError) as exc:
            raise ValueError('声音分类器格式不符') from exc
        if (not isinstance(obj, dict) or set(obj) != {'schema', 'recipe_hash', 'minimum', 'gap', 'weights'}
                or obj['schema'] != SCHEMA or obj['recipe_hash'] != local_sound.RECIPE_HASH
                or not _finite_in(obj['minimum'], 0, 1) or not _finite_in(obj['gap'], 0, 1)
                or not isinstance(obj['weights'], dict) or set(obj['weights']) != set(LABELS)):
            raise ValueError('声音分类器版本、门槛或配方不符')
        rows = [obj['weights'][label] for label in LABELS]
        for weights in rows:
            if (not isinstance(weights, list) or len(weights) != _WIDTH
                    or not all(_finite_in(w, -100, 100) for w in weights)):
                raise ValueError('声音分类器系数不符')
        return cls(tuple(tuple(row) for row in rows), obj['minimum'], obj['gap'], digest)

    def evaluate(self, scores) -> Lead:
        """Offline scoring of validated rows. Responses are not probabilities."""
        x = features(scores)
        values = [math.sumprod(x, row) for row in self.coefficients]
        first, second = sorted(range(len(values)), key=values.__getitem__, reverse=True)[:2]
        response = values[first]
        margin = response - values[second]
        label = LABELS[first]
        if label == 'other' or response < self.minimum or not margin or margin < self.gap:
            label = None
        return Lead(label, response, margin, self.digest)

    def review(self, result, content: bytes, configuration) -> Lead:
        """Only use a result tied to the signed-off runtime and the matching audio."""
        local_sound.validate(result, content, configuration)
        return self.evaluate([w['scores'] for w in result['classification']['windows']])


def half_gain_copy(original: bytes) -> bytes:
    """Make a separate PCM16 copy for a diagnosed resampling overshoot.

    Never called automatically. Keep the original and both digests. Submit the
    copy to the same guarded decoder and inference pipeline as any new file.
    """
    if (not isinstance(original, bytes) or len(original) <= _HEADER.size
            or len(original) > local_sound.RECIPE['limits']['max_bytes']):
        raise ValueError('需使用完整的单声道 PCM16 原音')
    riff, size, wave, fmt, n, codec, channels, rate, speed, align, bits, data, size_pcm = _HEADER.unpack_from(original)
    if ((riff, size, wave, fmt, n, codec, channels, speed, align, bits, data, size_pcm)
            != (b'RIFF', len(original)-8, b'WAVE', b'fmt ', 16, 1, 1, rate*2, 2, 16, b'data', len(original)-44)
            or size_pcm % 2 or not 16000 < rate <= 96000 or size_pcm > rate*2*60):
        raise ValueError('仅支持可无损读取的标准单声道 PCM16 音频')
    samples = array('h')
    samples.frombytes(original[_HEADER.size:])
    if sys.byteorder == 'big':
        samples.byteswap()
    scaled = array('h', (round(sample / 2) for sample in samples))
    if sys.byteorder == 'big':
        scaled.byteswap()
    return original[:_HEADER.size] + scaled.tobytes()
