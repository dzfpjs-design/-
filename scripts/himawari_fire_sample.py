"""Offline HSD night-time thermal anomaly replay near Mallacoota, Australia.

python scripts/himawari_fire_sample.py --directory ./ahi --download > fire.json
Run without --download to repeat from local files. No database or network
access in replay mode. The thresholds describe this case, not a calibrated
fire classifier. Detection of a thermal anomaly cannot establish its cause.
"""
import argparse
import bz2
from datetime import datetime, timedelta, timezone
import hashlib
import json
from math import atan2, cos, degrees, hypot, log1p, radians, sin, sqrt
from pathlib import Path
from struct import unpack_from
from urllib.request import urlopen

GUIDE = ('https://www.data.jma.go.jp/mscweb/en/himawari89/space_segment/'
         'hsd_sample/HS_D_users_guide_en_v13.pdf')
ARCHIVE = 'https://noaa-himawari8.s3.amazonaws.com/AHI-L1b-FLDK/2019/12/30'
REFERENCE = ('https://www.ssec.wisc.edu/jpss-sdoc/posts/2019-australian-wildfires/'
             'fires-near-mallacoota-over-31-december-to-1-january/')
SLOTS = ('1350', '1400', '1410', '1420', '1430')
DIGESTS = {
    ('1350', 7): '7e81aeb860e91d8bd8b91a27cc6035bb72e73caba18379998fd4ae33cde56ff7',
    ('1350', 13): '2cfaedad2d4db687013f9f06658e1a4bb95bc96e792ee6d541f09554aa643d54',
    ('1400', 7): '1e94cf0ad6d8981e389cf1a9ee5fe00a9480189bc1fad7c79e45fa0d2a05cba0',
    ('1400', 13): '214de6cc1c5157bcaea8726e86add0b717926585cdbce6dfb78d1c145dfc1d5b',
    ('1410', 7): '769512d2a9efd5b1a3e33e221b716b6c84b74843c1786fff2c81ac8244d5ead5',
    ('1410', 13): '6c26d63d2c7e2e8852d20971b5ea06ed324e260ff8f86a59c9779881ca79b522',
    ('1420', 7): 'f67dafa7877f719e0c7c6e3c4b0e63cd8789bca88301d36a3c79f0e32a700589',
    ('1420', 13): 'dd1f2ee6f025794211dcaf5a9d4cccd5fc4afddb8839771791f5a00136533249',
    ('1430', 7): 'c67e68efec5db1f215e1a7e2f248ba68e371dcc9d185f694d157626934b7cec8',
    ('1430', 13): '68e0df75e9c16d8c9947e9adefa7c492317a7f239675dacb2aef3504360d00aa',
}
MJD = datetime(1858, 11, 17, tzinfo=timezone.utc)
MIN_BT07, MIN_DELTA = 320, 20


def source(slot, band):
    name = f'HS_H08_20191230_{slot}_B{band:02}_FLDK_R20_S0910.DAT.bz2'
    return dict(name=name, url=f'{ARCHIVE}/{slot}/{name}', sha256=DIGESTS[slot, band])


def load(directory, slot, band, download):
    info = source(slot, band)
    path = directory / info['name']
    if path.exists():
        with path.open('rb') as file:
            raw = file.read(4_000_000)
    elif download:
        with urlopen(info['url'], timeout=45) as response:
            raw = response.read(4_000_000)
    else:
        return None
    if hashlib.sha256(raw).hexdigest() != info['sha256']:
        raise ValueError(f'HSD SHA-256 mismatch for {path.name}')
    if not path.exists():
        path.write_bytes(raw)
    return Segment(bz2.decompress(raw), band)


class Segment:
    """Decode only the ten pinned HSD segments per JMA's HSD guide v1.3."""

    def __init__(self, data, band):
        self.data = data
        pos, block = 0, {}
        for number in range(1, 12):
            if data[pos] != number:
                raise ValueError('Invalid HSD header')
            block[number] = pos + (5 if number == 10 else 3)
            pos += unpack_from('<I' if number == 10 else '<H', data, pos+1)[0]
        self.offset = pos
        bits, self.width, self.height, compression = unpack_from('<HHHB', data, block[2])
        self.projection = unpack_from('<dIIffddd', data, block[3])
        self.calibration = unpack_from('<HdHHH11d', data, block[5])
        self.first = unpack_from('<H', data, block[7]+2)[0]
        _, _, rotation, shifts = unpack_from('<ffdH', data, block[8])
        times = unpack_from('<H', data, block[9])[0]
        self.samples = [unpack_from('<Hd', data, block[9]+2+10*i) for i in range(times)]
        if (bits != 16 or compression or self.calibration[0] != band or rotation or
                any(unpack_from('<ff', data, block[8]+20+10*i) != (0., 0.) for i in range(shifts)) or
                len(data) != pos + 2*self.width*self.height):
            raise ValueError('Unexpected HSD encoding or navigation')

    def timestamp(self, line):
        # JMA header block 9 gives UTC MJD at sparse line numbers.
        for (a, first), (b, last) in zip(self.samples, self.samples[1:]):
            if a <= line <= b:
                stamp = MJD + timedelta(days=first+(last-first)*(line-a)/(b-a))
                return stamp.isoformat(timespec='milliseconds')
        raise ValueError('Missing scan time')

    def coordinates(self, col, line):
        # Invert the geostationary scan angles on the header's reference ellipsoid.
        lon0, cf, lf, cx, cy, height, equator, pole = self.projection
        x, y = radians((col-cx)*65536/cf), radians((line-cy)*65536/lf)
        k = (equator/pole)**2
        a = cos(y)**2 + k*sin(y)**2
        b = height*cos(x)*cos(y)
        distance = (b - sqrt(b*b-a*(height*height-equator*equator)))/a
        u = height-distance*cos(x)*cos(y)
        v = distance*sin(x)*cos(y)
        lat = degrees(atan2(-k*distance*sin(y), hypot(u,v)))
        lon = lon0 + degrees(atan2(v,u))
        return round(lat, 6), round(lon, 6)

    def value(self, col, line):
        if not (1 <= col <= self.width and self.first <= line < self.first+self.height):
            raise ValueError('Outside segment')
        pos = self.offset + 2*((line-self.first)*self.width + col-1)
        count = unpack_from('<H', self.data, pos)[0]
        _, um, bits, bad, space, gain, offset, c0, c1, c2, _, _, _, c, h, k = self.calibration
        radiance = gain*count + offset
        if count in (bad, space) or count >= (1 << bits) or radiance <= 0:
            return None
        wavelength = um*1e-6
        te = h*c/(k*wavelength*log1p(2*h*c*c/(wavelength**5*radiance*1e6)))
        return count, radiance, c0+c1*te+c2*te*te


def measure(pair, col, line):
    sw, lw = pair
    if not sw or not lw:
        return None
    if sw.projection != lw.projection:
        raise ValueError('Different grids')
    a, b = sw.value(col, line), lw.value(col, line)
    if not a or not b:
        return None
    delta = a[2]-b[2]
    return dict(count07=a[0], count13=b[0], radiance07=round(a[1], 7), radiance13=round(b[1], 7),
                bt07_k=round(a[2], 3), bt13_k=round(b[2], 3), delta_k=round(delta, 3),
                anomaly=a[2] >= MIN_BT07 and delta >= MIN_DELTA)

# A 51 x 51 pixel search box centred at the nominal HSD pixel of Mallacoota
# Airport. The selected point is a retrospective example, not a test set.
BOX = (3107, 3157, 4582, 4632)
COLD_LIMIT_K = 235


def classify(pair, col, line, slot):
    record = dict(slot=slot, observed_at=None, bt07_k=None, bt13_k=None, delta_k=None,
                  radiance07=None, radiance13=None, anomaly=None, quality='missing')
    result = measure(pair, col, line)
    if result:
        record.update(result, observed_at=pair[0].timestamp(line), observed13_at=pair[1].timestamp(line),
                      quality='usable')
        # A cold longwave view cannot establish clearance. This flag is a
        # conservative screening heuristic, not a satellite cloud product.
        if not result['anomaly'] and result['bt13_k'] < COLD_LIMIT_K:
            record.update(anomaly=None, quality='possibly_obscured')
    return record


def episode(frames):
    run = longest = 0
    previous = last_hit = last_sample = None
    for frame in frames:
        stamp = datetime.fromisoformat(frame['observed_at']) if frame['observed_at'] else None
        if stamp:
            last_sample = frame['observed_at']
        if stamp and frame['anomaly'] is True:
            gap = (stamp-previous).total_seconds() if previous else None
            run = run+1 if gap and 540 <= gap <= 660 else 1
            longest = max(longest, run)
            last_hit = frame['observed_at']
        else:
            run = 0
        previous = stamp
    complete = bool(frames) and all(f['anomaly'] is not None for f in frames)
    if longest >= 3:
        anomaly, continuity = True, 'persistent'
    elif not complete:
        anomaly, continuity = None, 'insufficient'
    elif longest:
        anomaly, continuity = None, 'intermittent'
    else:
        anomaly, continuity = False, 'not_detected'
    return dict(anomaly=anomaly, continuity=continuity, consecutive=longest,
                observed_at=last_hit or last_sample, last_sample_at=last_sample)


def replay(directory, download=False):
    if download:
        directory.mkdir(parents=True, exist_ok=True)
    pairs = [(load(directory, slot, 7, download), load(directory, slot, 13, download)) for slot in SLOTS]
    # Full-window local search, ranked by the longest run, then the weakest
    # temperature during the independent pre-reference period (before 14:24).
    left, right, top, bottom = BOX
    rank = None
    hot_pixels = [0 if all(pair) else None for pair in pairs]
    for y in range(top, bottom+1):
        for x in range(left, right+1):
            series = [classify(pair, x, y, slot) for pair, slot in zip(pairs, SLOTS)]
            for i, frame in enumerate(series):
                if frame['anomaly']:
                    hot_pixels[i] += 1
            score = (episode(series)['consecutive'], min(f['bt07_k'] or 0 for f in series[:3]))
            if rank is None or score > rank:
                rank, col, line, frames = score, x, y, series
    projection = next((seg for pair in pairs for seg in pair if seg is not None), None)
    lat, lon = projection.coordinates(col, line) if projection and rank[0] else (None, None)
    for frame, number in zip(frames, hot_pixels):
        frame['box_hot_pixels'] = number
    return dict(subject='Mallacoota', satellite='Himawari-8 AHI', product='L1b HSD',
                reference=REFERENCE, guide=GUIDE, reference_at='2019-12-30T14:24:00+00:00',
                sources=[source(slot, b) for slot in SLOTS for b in (7, 13)],
                units=dict(radiance='W m^-2 sr^-1 um^-1', brightness_temperature='K'),
                rule=dict(min_bt07_k=MIN_BT07, min_delta_k=MIN_DELTA, cold_screen_k=COLD_LIMIT_K,
                          consecutive_required=3, cadence_seconds=600, tolerance_seconds=60),
                search_box=BOX, column=col if lat else None, line=line if lat else None,
                latitude=lat, longitude=lon, frames=frames, **episode(frames))


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--directory', type=Path, required=True)
    parser.add_argument('--download', action='store_true', help='fetch missing pinned NOAA objects via HTTPS')
    options = parser.parse_args()
    print(json.dumps(replay(options.directory, options.download), ensure_ascii=False, indent=2, allow_nan=False))
