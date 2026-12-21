"""Native-grid HSD validation. Set GA_FIRE_HSD to the private 卫星 directory for original files."""
import bz2
from datetime import datetime, timedelta, timezone
from functools import lru_cache
from hashlib import sha256
import os
from pathlib import Path
import struct

import pytest

from generic_agents.fire_hsd import HSDValidationError, MAX_COMPRESSED_BYTES, segment_number, thermal_sample
from generic_agents.fire_thermal import assess_series, distance_m

UTC = timezone.utc
SLOT = datetime(2026, 12, 18, 2, tzinfo=UTC)
HERE = (24.513, 117.66)
SAT = 'Himawari-9'
EPOCH = datetime(1858, 11, 17, tzinfo=UTC)
MJD = (SLOT-EPOCH).total_seconds()/86400
LENGTHS = (282, 50, 127, 139, 147, 259, 47, 81, 85, 47, 259)
HEAD = sum(LENGTHS)
DATA = 5500*550*2


@lru_cache
def _raw(band=7, segment=3):
    """Generate a small-content fixture with the real FLDK dimensions and sparse row clocks."""
    start = 1+(segment-1)*550
    x, y = (1648, 1477) if segment == 3 else (2751, 2751)
    extra = .63 if band == 13 else 0
    times = tuple(MJD+(second+extra)/86400 for second in (100, 120, 150, 150))
    name = f'HS_H09_20261218_0200_B{band:02d}_FLDK_R20_S{segment:02d}10.DAT'.encode()
    coeff = ((3.8289, 14, 65535, 65534, -.000739381908147643, 12.088894198221782,
              -.462794497192785, 1.00143263846873, -9.01426428759167e-7, .46215799104457,
              .998569919085378, 8.98849935615215e-7) if band == 7 else
             (10.4074, 12, 65535, 65534, -.0037525074318633814, 15.197657722429469,
              -.118260812197365, 1.00101143081895, -1.80800453227613e-6, .118211645089097,
              .998989021775474, 1.80702978762378e-6))
    blocks = {
        1: struct.pack('<HB16s16s4s2sHdddIIBBBB32s128s', 11, 0, SAT.encode(), b'MSC', b'FLDK',
                       b'RT', 200, times[0], times[-1], MJD+300/86400, HEAD, DATA,
                       0, 0, 77, 1, b'1.3', name),
        2: struct.pack('<HHHB', 16, 5500, 550, 0),
        3: struct.pack('<dIIff7dHH', 140.7, 20466275, 20466275, 2750.5, 2750.5, 42164.,
                       6378.137, 6356.7523, .0066943844, .993305616, 1.006739501, 1737122264., 0, 4),
        4: struct.pack('<4d', times[0], 140.7, 0., 42160.),
        5: struct.pack('<HdHHH11d', band, *coeff, 299792458., 6.62606957e-34, 1.3806488e-23),
        7: struct.pack('<BBH', 10, segment, start),
        8: struct.pack('<ffdHHffHff', 1., 1., 0., 2, start, 0., 0., start+549, 0., 0.),
        9: struct.pack('<H', 4) + b''.join(struct.pack('<Hd', start+k, time)
                                            for k, time in zip((0, 200, 500, 549), times)),
    }
    raw = bytearray()
    for i, n in enumerate(LENGTHS, 1):
        raw.extend(struct.pack('<BI' if i == 10 else '<BH', i, n))
        raw.extend(blocks.get(i, b''))
        raw.extend(bytes(sum(LENGTHS[:i])-len(raw)))
    raw.extend(b'\xff'*DATA)
    for line in range(max(y-10, start), y+11):
        for col in range(x-10, x+11):
            count = 15960 if band == 7 else 2400
            if (line, col) == (y, x):
                count = 14500 if band == 7 else 2290
            struct.pack_into('<H', raw, HEAD+2*((line-start)*5500+col-1), count)
    return bytes(raw)


@lru_cache
def _blob(band=7, segment=3):
    data = _raw(band, segment)
    return b''.join(bz2.compress(data[i:i+900000]) for i in range(0, len(data), 900000))


def _read(a=None, b=None, slot=SLOT, sat=SAT, coords=HERE):
    return thermal_sample(_blob(7) if a is None else a, _blob(13) if b is None else b, slot, sat, *coords)


def test_geometry_time_calibration_and_actual_native_footprint():
    assert segment_number(*HERE) == 3
    assert segment_number(-37.7, 149.6) == 9
    sample = _read()
    assert (sample.pixel, sample.latitude, sample.longitude, sample.uncertainty_m) == (
        (1648, 1477), 24.512514, 117.67025, 1866)
    assert distance_m(*HERE, sample.latitude, sample.longitude) < sample.uncertainty_m
    assert abs((sample.observed_at-SLOT).total_seconds()-137.6) < .00001
    assert abs((sample.observed13_at-sample.observed_at).total_seconds()-.63) < .00001
    assert len(sample.grid) == 441
    assert sample.grid[sample.pixel][0] > sample.grid[1648, 1478][0]
    assert assess_series([sample])[0]['background_count'] == 16
    assert segment_number(0., 140.7) == 6
    seam = _read(_blob(7, 6), _blob(13, 6), coords=(0., 140.7))
    assert seam.pixel == (2751, 2751) and len(seam.grid) == 231
    assert min(y for _, y in seam.grid) == 2751


@pytest.mark.parametrize('coords', [(0., -40.), (99., 117.), (24., 180.01), (True, 110.), (80., 140.7),
                                    (float('nan'), 110.), (24., float('inf')), ('24', 117.)])
def test_reject_invisible_and_malformed_locations(coords):
    with pytest.raises(HSDValidationError):
        segment_number(*coords)
    with pytest.raises(HSDValidationError):
        _read(coords=coords)


def test_reject_wrong_slot_band_station_and_segment():
    for bad in (SLOT.replace(second=1), SLOT.replace(minute=5), SLOT.replace(tzinfo=None),
                SLOT.astimezone(timezone(timedelta(hours=8))), SLOT+timedelta(days=1)):
        with pytest.raises(HSDValidationError):
            _read(slot=bad)
    for changes in (dict(a=_blob(13)), dict(sat='Himawari-8'), dict(sat='Himawari-7'),
                    dict(coords=(-37.7, 149.6)), dict(b=_blob(13, 6))):
        with pytest.raises(HSDValidationError):
            _read(**changes)


def test_bzip2_members_truncation_trailing_data_crc_and_bombs():
    data = _blob(7)
    bad_crc = data[:55] + bytes([data[55] ^ 0x40]) + data[56:]
    tiny = bz2.compress(b'a')
    for damaged in (b'', b'a'*(MAX_COMPRESSED_BYTES+1), data[:-1], b'garbage', data+b'junk',
                    data+bz2.compress(b''), bad_crc, tiny*17, bz2.compress(bytes(DATA+65537)),
                    bz2.compress(_raw()[:-1]), bz2.compress(_raw()+b'x')):
        with pytest.raises(HSDValidationError):
            _read(a=damaged)


@pytest.mark.parametrize('block,offset,fmt,value', [
    (1, 2, 'B', 1), (1, 3, '10s', b'Himawari-8'), (1, 35, '4s', b'JP01'),
    (1, 41, 'H', 210), (1, 43, 'd', MJD-.001), (1, 59, 'd', float('nan')),
    (1, 67, 'I', HEAD-1), (1, 71, 'I', DATA-1), (1, 75, 'B', 16), (1, 111, 'B', 0),
    (2, 2, 'H', 5499), (2, 6, 'B', 1), (3, 16, 'f', 2751.5), (4, 8, 'd', 115.),
    (5, 0, 'H', 13), (5, 2, 'd', 3.8853), (5, 16, 'd', float('nan')),
    (7, 0, 'B', 9), (7, 1, 'B', 4), (7, 2, 'H', 1102),
    (8, 8, 'd', .001), (8, 16, 'H', 65535), (8, 20, 'f', 1.),
    (9, 0, 'H', 65535), (9, 12, 'H', 1101), (9, 14, 'd', MJD+99/86400),
    (9, 24, 'd', float('inf')), (9, 32, 'H', 1649),
    (10, 0, 'H', 1234), (10, -4, 'I', 2**32-1), (11, -3, 'B', 10),
])
def test_invalid_header_is_rejected_before_use(block, offset, fmt, value):
    bad = bytearray(_raw())
    first = sum(LENGTHS[:block-1]) + (5 if block == 10 else 3)
    struct.pack_into('<'+fmt, bad, first+offset, value)
    with pytest.raises(HSDValidationError):
        _read(a=bz2.compress(bad))


@pytest.mark.parametrize('band',[7,13])
def test_solar_risk_is_identified_only_on_otherwise_valid_segments(band):
    from generic_agents.fire_hsd import SolarInterference
    raw=bytearray(_raw(band))
    def decode():
        blob=bz2.compress(raw)
        return _read(a=blob) if band==7 else _read(b=blob)
    raw[3+75]=0x40
    with pytest.raises(SolarInterference):
        decode()
    raw[3+75]=0xc0
    with pytest.raises(HSDValidationError) as invalid:
        decode()
    assert not isinstance(invalid.value,SolarInterference)
    raw[3+75]=0x40
    raw[3+111]=0
    with pytest.raises(HSDValidationError) as changed:
        decode()
    assert not isinstance(changed.value,SolarInterference)


@pytest.mark.parametrize('band',[7,13])
@pytest.mark.parametrize('flag',[1,4,65])
def test_operational_interruption_never_becomes_temperature_or_bad_configuration(band,flag):
    from generic_agents.fire_hsd import ObservationInterrupted
    raw=bytearray(_raw(band))
    def decode():
        blob=bz2.compress(raw)
        return _read(a=blob) if band==7 else _read(b=blob)
    raw[3+75]=flag
    with pytest.raises(ObservationInterrupted):
        decode()
    for bad in (0x81,0x84,0x11,0x09,0x03):
        raw[3+75]=bad
        with pytest.raises(HSDValidationError) as exc:
            decode()
        assert not isinstance(exc.value,ObservationInterrupted)
    raw[3+75]=flag
    raw[3+111]=0
    with pytest.raises(HSDValidationError) as exc:
        decode()
    assert not isinstance(exc.value,ObservationInterrupted)


def test_invalid_centre_counts_are_unknown_and_not_clear():
    for invalid in (65534, 65535):
        data = bytearray(_raw())
        struct.pack_into('<H', data, HEAD+2*((1477-1101)*5500+1648-1), invalid)
        sample = _read(a=bz2.compress(data))
        assert sample.grid[sample.pixel] is None
        judgement = assess_series([sample])[0]
        assert judgement['quality'] == 'missing' and judgement['anomaly'] is None
    data = bytearray(_raw())
    struct.pack_into('<H', data, HEAD+2*((1477-1101)*5500+1648-1), 1 << 14)
    with pytest.raises(HSDValidationError, match='位数'):
        _read(a=bz2.compress(data))


def test_band_clock_skew_rejected_even_with_good_individual_time_tables():
    bad = bytearray(_raw(13))
    first = sum(LENGTHS[:8])+3
    for addr in (3+43, 3+51, first+4, first+14, first+24, first+34):
        stamp, = struct.unpack_from('<d', bad, addr)
        struct.pack_into('<d', bad, addr, stamp+61/86400)
    with pytest.raises(HSDValidationError, match='同步'):
        _read(b=bz2.compress(bad))


@pytest.mark.skipif(not os.getenv('GA_FIRE_HSD'), reason='Needs NOAA H08/H09 source segments')
@pytest.mark.parametrize('sat,where,slot,coords,hashes,pixel,time,brightness', [
    ('Himawari-8', '', datetime(2020, 1, 4, 1, 50, tzinfo=UTC), (-37.7, 149.6),
     ('3e555219405b3daa98546db56a11ed282c4b63aa673eb1a6cdfa989fbccfab0e',
      '8b9885a2e88bcbf7e275f98f5860f0a6988dba854d7c9ac5dc65625a2664c75b'),
     (3127, 4611), '01:58:55.700951', (297.711333049, 289.238660987)),
    ('Himawari-9', '漳州原始接入', SLOT, HERE,
     ('ace74b3accf425b9b3e77b9f09c90c6cac83970055a5bec4fb797e8b484acdb8',
      '58bcf32f97959110c74a6e6f71e46abf4fb8fcbcbf5c1e83206936fd13134214'),
     (1648, 1477), '02:02:37.491574', (295.319835876, 282.849456168)),
])
def test_noaa_source_segments(sat, where, slot, coords, hashes, pixel, time, brightness):
    directory = Path(os.environ['GA_FIRE_HSD'])/where
    segment = segment_number(*coords)
    inputs = []
    for band in (7, 13):
        path = directory/f'HS_H0{sat[-1]}_{slot:%Y%m%d_%H%M}_B{band:02d}_FLDK_R20_S{segment:02d}10.DAT.bz2'
        raw = path.read_bytes()
        assert sha256(raw).hexdigest() == hashes[len(inputs)]
        inputs.append(raw)
    sample = _read(*inputs, slot=slot, sat=sat, coords=coords)
    assert sample.pixel == pixel and sample.observed_at.strftime('%H:%M:%S.%f') == time
    assert sample.grid[pixel] == pytest.approx(brightness, abs=1e-8)
    assert len(sample.grid) == 441 and assess_series([sample])[0]['quality'] == 'usable'
