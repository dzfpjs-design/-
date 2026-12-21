"""Strict JMA HSD 1.3 reader for NOAA AHI FLDK R20 B07/B13 thermal samples.

The archive transport must independently establish provenance. File names alone
never supply a measurement or its time. See JMA's HSD User's Guide sections 3–5.
"""
import bz2
from datetime import datetime, timedelta, timezone
from math import (atan2, ceil, cos, degrees, floor, hypot, isclose, isfinite, log1p,
                  radians, sin, sqrt)
from struct import unpack_from

from .fire_thermal import ThermalSample, distance_m

MAX_COMPRESSED_BYTES = 8 * 1024 * 1024
_WIDTH, _LINES = 5500, 550
_PAYLOAD = 2 * _WIDTH * _LINES
_MAX_HEADER = 65536
_MAX_MEMBERS = 16
_MJD = datetime(1858, 11, 17, tzinfo=timezone.utc)
_SATELLITES = {'Himawari-8': 'H08', 'Himawari-9': 'H09'}
_PROJECTION = (140.7, 20466275, 20466275, 2750.5, 2750.5, 42164., 6378.137, 6356.7523)
_WAVELENGTH = {('H08', 7): 3.8853, ('H08', 13): 10.4073, ('H09', 7): 3.8289, ('H09', 13): 10.4074}


class HSDValidationError(ValueError):
    """Unsupported geometry, corrupt segment or mismatched observations."""


class SolarInterference(HSDValidationError):
    """JMA HSD quality flag 1, bit 2 (MSB first). Never valid thermal evidence."""


class ObservationInterrupted(HSDValidationError):
    """Unloading or eclipse in a valid JMA operation flag. Do not score the pair."""


def _require(condition, message):
    if not condition:
        raise HSDValidationError(message)


def _pixel(latitude, longitude):
    for v, limit in ((latitude, 90), (longitude, 180)):
        _require(type(v) in (int, float) and -limit <= v <= limit and isfinite(v), '观测位置经纬度无效')
    lon0, cf, lf, cx, cy, height, a, b = _PROJECTION
    lat, dl = radians(latitude), radians(longitude-lon0)
    k = (b/a)**2
    n = a / sqrt(cos(lat)**2 + k*sin(lat)**2)
    x, y, z = n*cos(lat)*cos(dl), n*cos(lat)*sin(dl), n*k*sin(lat)
    _require(height*x > a*a, '观测位置不在葵花卫星可见范围内')
    col = floor(cx + cf*degrees(atan2(y, height-x))/65536 + .5)
    line = floor(cy + lf*degrees(atan2(-z, hypot(height-x, y)))/65536 + .5)
    _require(1 <= col <= _WIDTH and 1 <= line <= _WIDTH, '观测位置超出全圆盘范围')
    return col, line


def segment_number(latitude, longitude):
    """NOAA segment 1..10, for example 3 for S0310. Coordinates in degrees."""
    pixel, _, _ = _footprint(latitude, longitude)
    return (pixel[1]-1)//_LINES + 1


def _coordinates(col, line):
    lon0, cf, lf, cx, cy, height, a, b = _PROJECTION
    x, y = radians((col-cx)*65536/cf), radians((line-cy)*65536/lf)
    k = (a/b)**2
    scale = cos(y)**2 + k*sin(y)**2
    along = height*cos(x)*cos(y)
    disc = along*along - scale*(height*height-a*a)
    _require(disc >= 0, '像元跨越地球边缘，无法确定足迹')
    d = (along-sqrt(disc))/scale
    u, v = height-d*cos(x)*cos(y), d*sin(x)*cos(y)
    lat = degrees(atan2(-k*d*sin(y), hypot(u, v)))
    lon = (lon0 + degrees(atan2(v, u)) + 180) % 360 - 180
    return round(lat, 6), round(lon, 6)


def _footprint(latitude, longitude):
    # Enforce the same geometry at registration and ingestion. A location
    # near the limb can be visible but outside the incident evidence contract.
    x, y = _pixel(latitude, longitude)
    center = _coordinates(x, y)
    radius = ceil(max(distance_m(*center, *_coordinates(x+dx, y+dy))
                      for dx in (-.5, .5) for dy in (-.5, .5)))
    _require(1 <= radius <= 10000, '目标像元足迹过大，无法用于现场核对')
    return (x, y), center, radius


def _expand(blob):
    _require(isinstance(blob, bytes) and 0 < len(blob) <= MAX_COMPRESSED_BYTES, '卫星分段压缩文件大小或类型无效')
    # NOAA files can have multiple bzip2 members. bz2.decompress silently
    # accepts trailing junk and offers no aggregate expansion bound.
    data = bytearray()
    for _ in range(_MAX_MEMBERS):
        decoder = bz2.BZ2Decompressor()
        remaining = _PAYLOAD + _MAX_HEADER - len(data)
        try:
            part = decoder.decompress(blob, max_length=remaining+1)
        except OSError as exc:
            raise HSDValidationError('卫星分段压缩数据损坏') from exc
        _require(decoder.eof and 0 < len(part) <= remaining, '卫星分段不完整或超过展开上限')
        data.extend(part)
        if not decoder.unused_data:
            return data
        blob = decoder.unused_data
    raise HSDValidationError('卫星分段压缩成员过多')


def _blocks(raw):
    """Bound every unpack to its own block, including its 40-byte spare."""
    size = len(raw)-_PAYLOAD
    _require(0 < size <= _MAX_HEADER, '卫星分段实际长度不符')
    pos = 0
    blocks = {}
    for i, fixed in enumerate((282, 50, 127, 139, 147, 259, 47, None, None, None, 259), 1):
        prefix = 5 if i == 10 else 3
        _require(pos+prefix <= size and raw[pos] == i, '卫星头部顺序不符')
        length = unpack_from('<I' if i == 10 else '<H', raw, pos+1)[0]
        _require(pos+length <= size and length >= prefix+42 and (not fixed or length == fixed),
                 '卫星头部长度不符')
        blocks[i] = memoryview(raw)[pos+prefix:pos+length-40]
        pos += length
    _require(pos == size and len(blocks[8]) >= 18, '卫星头部与影像大小不符')
    return blocks, size


def _records(block, start, stride, fmt):
    count = unpack_from('<H', block, start)[0]
    _require(count <= _LINES and len(block) == start+2+count*stride, '卫星分段行记录长度不符')
    return [unpack_from(fmt, block, start+2+i*stride) for i in range(count)]


def _clock(block, first, target, start, end):
    times = _records(block, 0, 10, '<Hd')
    _require(len(times) >= 2 and times[0] == (first, start) and times[-1] == (first+_LINES-1, end),
             '卫星扫描时钟未覆盖本段')
    result = None
    for (low, a), (high, b) in zip(times, times[1:]):
        # A valid HSD can repeat the final acquisition time at the last line.
        _require(low < high and start <= a <= b <= end, '卫星扫描行号或采集时刻倒序')
        if low <= target <= high:
            result = _MJD + timedelta(days=a+(b-a)*(target-low)/(high-low))
    _require(result is not None, '缺少目标扫描行的采集时间')
    return result


def _calibration(block, sat, band):
    actual, um, bits, bad, space, gain, offset, c0, c1, c2, d0, d1, d2, c, h, k = unpack_from('<HdHHH11d', block)
    _require(actual == band and um == _WAVELENGTH[sat, band] and bits == (14 if band == 7 else 12)
             and (bad, space) == (65535, 65534), '卫星红外波段或编码不匹配')
    _require(-.001 < gain < -.0005 if band == 7 else -.005 < gain < -.003,
             '卫星辐射增益异常')
    _require((10 < offset < 14 if band == 7 else 14 < offset < 17)
             and -1 < c0 < 0 and 1 < c1 < 1.01 and -1e-5 < c2 < 0
             and 0 < d0 < 1 and .99 < d1 < 1 and 0 < d2 < 1e-5
             and c == 299792458. and isclose(h, 6.62607e-34, rel_tol=1e-6)
             and isclose(k, 1.380649e-23, rel_tol=1e-6), '卫星红外定标参数异常')
    wave = um*1e-6
    numerator, factor = h*c/(k*wave), 2*h*c*c/(wave**5*1e6)

    def kelvin(count):
        if count in (bad, space):
            return None
        _require(count < 1 << bits, '卫星像元计数超出有效位数')
        radiance = gain*count + offset
        if radiance <= 0:
            return None
        effective = numerator/log1p(factor/radiance)
        return c0+c1*effective+c2*effective*effective

    return kelvin


def _band(blob, band, satellite, slot, pixel):
    data = _expand(blob)
    blocks, size = _blocks(data)
    col, line = pixel
    index = (line-1)//_LINES + 1
    first = (index-1)*_LINES + 1
    sat = _SATELLITES[satellite]
    expected = f'HS_{sat}_{slot:%Y%m%d_%H%M}_B{band:02d}_FLDK_R20_S{index:02d}10.DAT'
    (count, endian, name, center, region, status, timeline, start, end, created,
     header, payload, quality, version, filename) = unpack_from('<HB16s16s4s2sHdddIIB3x32s128s', blocks[1])
    _require((count, endian, region, header, payload) == (11, 0, b'FLDK', size, _PAYLOAD)
             and center.rstrip(b'\0 ') == b'MSC' and status == b'RT'
             and not (quality & ~0x45) and version.rstrip(b'\0 ') == b'1.3', '卫星产品版本、状态或影像范围不支持')
    _require(name.rstrip(b'\0 ') == satellite.encode() and filename.rstrip(b'\0 ') == expected.encode()
             and timeline == slot.hour*100+slot.minute, '卫星、时次、波段或分段身份不符')
    offset = (slot-_MJD).total_seconds()/86400
    _require(offset <= start < end < offset+600/86400 and isfinite(created) and end <= created,
             '卫星实际采集时间不在指定时次内')
    _require(unpack_from('<HHHB', blocks[2]) == (16, _WIDTH, _LINES, 0)
             and unpack_from('<BBH', blocks[7]) == (10, index, first), '卫星分段起始行或分辨率不一致')
    projection = unpack_from('<dIIff7d', blocks[3])
    _require(projection[:8] == _PROJECTION and projection[8:] == (.0066943844, .993305616, 1.006739501, 1737122264.),
             '卫星投影网格不匹配')
    nav, lon, lat, height = unpack_from('<4d', blocks[4])
    _require(abs(nav-start) < 600/86400 and abs(lon-_PROJECTION[0]) < 1
             and abs(lat) < 1 and abs(height-42164) < 100, '卫星导航位置异常')
    corrections = _records(blocks[8], 16, 10, '<Hff')
    _require(unpack_from('<ffd', blocks[8]) == (1., 1., 0.)
             and all(first <= y < first+_LINES and dx == 0 and dy == 0 for y, dx, dy in corrections)
             and all(a[0] < b[0] for a, b in zip(corrections, corrections[1:])), '卫星像元存在偏移或旋转')
    _require(not _records(blocks[10], 0, 4, '<HH'), '卫星分段含有错误扫描行')
    stamp = _clock(blocks[9], first, line, start, end)
    kelvin = _calibration(blocks[5], sat, band)
    # Never wrap to the previous row or manufacture background at a segment seam.
    values = {}
    for y in range(max(first, line-10), min(first+_LINES, line+11)):
        for x in range(max(1, col-10), min(_WIDTH+1, col+11)):
            count = unpack_from('<H', data, size+2*((y-first)*_WIDTH+x-1))[0]
            values[x, y] = kelvin(count)
    return stamp, values, quality


def thermal_sample(b07, b13, slot, satellite, latitude, longitude):
    """Read two compressed segments and return the centre and observed 10-pixel halo."""
    _require(isinstance(slot, datetime) and slot.utcoffset() == timedelta(0)
             and (slot.minute % 10, slot.second, slot.microsecond) == (0, 0, 0), '请使用 UTC 整十分钟的卫星时次')
    _require(isinstance(satellite, str) and satellite in _SATELLITES, '仅支持葵花 8 号和 9 号卫星')
    pixel, center, radius = _footprint(latitude, longitude)
    stamp, sw, first = _band(b07, 7, satellite, slot, pixel)
    other, lw, second = _band(b13, 13, satellite, slot, pixel)
    _require(abs((other-stamp).total_seconds()) <= 60, '两个波段未同步采集')
    # Validate both complete segments before attributing a gap to the satellite.
    # JMA HSD 1.3, basic information block, quality flag 1, bits 6 and 8 (MSB first).
    if (first | second) & 0x05:
        raise ObservationInterrupted('卫星运行状态影响本次观测')
    if (first | second) & 0x40:
        raise SolarInterference('卫星影像可能受太阳光干扰')
    grid = {p: (value, lw[p]) if value is not None and lw[p] is not None else None
            for p, value in sw.items()}
    return ThermalSample(satellite, pixel, stamp, other, *center, radius, grid,
                         satellite_longitude=_PROJECTION[0])
