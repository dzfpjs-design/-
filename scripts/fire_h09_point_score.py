"""Single-scan, native-pixel H09 replay. No network, field writes or persistence votes."""
from datetime import datetime, timedelta
from pathlib import Path
import struct

from generic_agents.fire_hsd import (HSDValidationError, MAX_COMPRESSED_BYTES, SolarInterference,
                                     segment_number, thermal_sample)
from generic_agents.fire_thermal import assess_series

_FIELDS = ('observed_at', 'daylight', 'latitude', 'longitude', 'uncertainty_m', 'bt07_k', 'bt13_k', 'delta_k',
           'background07_k', 'background_delta_k', 'excess07_k', 'excess_delta_k', 'background_count')


def _unknown(quality, reason):
    return dict.fromkeys(_FIELDS) | dict(quality=quality, anomaly=None, pixel=None, observed13_at=None,
                                         reason=reason)


def _read(directory, slot, segment, band):
    path = Path(directory) / f'HS_H09_{slot:%Y%m%d_%H%M}_B{band:02d}_FLDK_R20_S{segment:02d}10.DAT.bz2'
    if path.is_symlink():
        raise HSDValidationError('Invalid segment')
    with path.open('rb') as src:
        return src.read(MAX_COMPRESSED_BYTES + 1)


def score(directory, slot, latitude, longitude):
    """Report the current scan at the requested point, without searching nearby pixels or times.

    Timestamps are the actual scan-line clocks. Only an explicit False is a usable
    negative. Fixed-source and external cloud masks are not supplied by this replay.
    """
    if (not isinstance(slot, datetime) or slot.utcoffset() != timedelta(0)
            or slot.minute % 10 or slot.second or slot.microsecond):
        return _unknown('invalid_slot', '请使用 UTC 整十分钟的卫星时次。')
    try:
        segment = segment_number(latitude, longitude)
    except HSDValidationError:
        return _unknown('invalid_point', '超出可核验的卫星观测范围。')
    try:
        b07, b13 = (_read(directory, slot, segment, band) for band in (7, 13))
        sample = thermal_sample(b07, b13, slot, 'Himawari-9', latitude, longitude)
        row, = assess_series([sample])
    except FileNotFoundError:
        return _unknown('missing', '双波段文件不全。')
    except SolarInterference:
        return _unknown('solar_interference', '本次观测可能受太阳光干扰。')
    except (OSError, HSDValidationError, struct.error, ArithmeticError):
        return _unknown('invalid', '卫星资料读取或校验失败。')
    return {key: row.get(key) for key in _FIELDS} | dict(
        pixel=list(sample.pixel), observed13_at=sample.observed13_at.isoformat(),
        quality=row['quality'], anomaly=row['anomaly'], reason=row['reason'])
