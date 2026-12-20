"""Exact differences for validated camera hundredths, preserving legacy integer seals."""

from decimal import Decimal
from math import isfinite


def valid_seconds(t):
    if type(t) not in (int, float) or not 0 <= t < 10**10 or not isfinite(t):
        return False
    return type(t) is int or Decimal(str(t)).as_tuple().exponent >= -2


def difference(end, start):
    if type(end) is type(start) is int:
        return end - start
    return float(Decimal(str(end)) - Decimal(str(start)))


def plus(start, offset):
    if type(start) is type(offset) is int:
        return start + offset
    return float(Decimal(str(start)) + Decimal(str(offset)))
