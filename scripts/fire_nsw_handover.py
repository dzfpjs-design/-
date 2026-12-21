"""Separate H08 replay of only the missing later H09 records during JMA's handover."""
from collections import Counter
from concurrent.futures import ProcessPoolExecutor, ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
import json
import os
import struct
import sys

from generic_agents import fire_hsd, fire_thermal
from scripts import fire_nsw_compare as study
from scripts import fire_nsw_review as review
from scripts.fire_nsw_archive import directory, require, satellite
from scripts.fire_occurrence_source import digest, publish, verified_json

START = datetime(2025, 10, 12, 13, tzinfo=UTC)
END = datetime(2025, 11, 26, 5, tzinfo=UTC)
COUNTS = dict(wildfire=19, prescribed=1, control=19)


def selected(row):
    return row['quality'] == 'missing' and START <= datetime.fromisoformat(row['slot']) < END


def plan(root):
    frozen = verified_json(root/'rules.json', review.RECIPE)
    require(frozen == json.loads(json.dumps(study.rules())), 'Changed H09 rules')
    original = verified_json(root/'later'/'comparison.json', review.RESULTS['later'])
    require(not original['field_evidence'] and not original['acceptance'], 'Unexpected evidence')
    points = study.samples(root, 'later')
    rows = [row for row in original['outcomes'] if selected(row)]
    require(Counter(r['tag'] for r in rows) == COUNTS and len({r['key'] for r in rows}) == len(rows),
            'Unexpected handover cohort')
    return [(r, points[r['key']]) for r in rows]


def band_file(slot, band, segment):
    require(START <= slot < END, 'Outside H08 handover')
    name, url = study.archive.band_file(slot, band, segment)
    name8 = name.replace('HS_H09_', 'HS_H08_')
    return name8, url.replace('noaa-himawari9.', 'noaa-himawari8.').replace(name, name8)


def requests(jobs):
    return dict(band_file(datetime.fromisoformat(slot)+timedelta(minutes=t), band,
                          fire_hsd.segment_number(*point)) for _, (slot, point) in jobs
                for t in study.archive.OFFSETS for band in (7, 13))


def acquire(path, urls):
    manifest = path/'scans.json'
    if not manifest.exists():
        with ThreadPoolExecutor(5) as pool:
            jobs = {k: pool.submit(satellite.fetch, path, k, v) for k, v in sorted(urls.items())}
            pins = {k: f.result() for k, f in jobs.items()}
        publish(manifest, pins)
    return digest(manifest.read_bytes())


SCANS = '88c78466ec8cccb86dcc6de273da94c759b7ab030298ddd64f951276a57fe5c8'


def checked(path, urls):
    pins = verified_json(path/'scans.json', SCANS)
    require(pins.keys() == urls.keys(), 'Incomplete H08 scan plan')
    for name, url in urls.items():
        image = path/name
        source = path/(name+'.source')
        require(not image.is_symlink() and not source.is_symlink(), 'Linked scene or source')
        if pins[name] is None:
            require(not image.exists() and not source.exists(), 'Unfrozen replacement')
            continue
        meta = json.loads(source.read_bytes())
        require(meta == dict(url=url, sha256=pins[name], size=image.stat().st_size)
                and 0 < meta['size'] <= fire_hsd.MAX_COMPRESSED_BYTES
                and digest(image.read_bytes()) == pins[name], 'H08 scene proof mismatch')
    return pins


def unknown(status, reason):
    return study.service._unknown(status, reason) | dict(error=reason)


def frame(path, pins, slot, point):
    segment = fire_hsd.segment_number(*point)
    names = [band_file(slot, b, segment)[0] for b in (7, 13)]
    if any(pins[name] is None for name in names):
        return unknown('missing', '双波段文件不全。')
    bands = [(path/name).read_bytes() for name in names]
    require(all(digest(data) == pins[name] for name, data in zip(names, bands)), 'Changed source')
    try:
        sample = fire_hsd.thermal_sample(*bands, slot, 'Himawari-8', *point)
        row, = fire_thermal.assess_series([sample])
    except fire_hsd.SolarInterference:
        return unknown('solar_interference', '本次观测可能受太阳光干扰。')
    except (fire_hsd.HSDValidationError, struct.error, ArithmeticError):
        return unknown('invalid', '卫星资料读取或校验失败。')
    x, y = sample.pixel
    require((x, y) == fire_hsd._pixel(*point) and sample.satellite == 'Himawari-8',
            'Wrong native observation')
    cells = (sample.grid.get((i, j)) for j in range(y-10, y+11) for i in range(x-10, x+11))
    grid = [None if v is None else [round(k*100) for k in v] for v in cells]
    return {key: row.get(key) for key in study.service._FIELDS} | dict(
        pixel=[x, y], observed13_at=sample.observed13_at.isoformat(), grid=grid,
        quality=row['quality'], anomaly=row['anomaly'], reason=row['reason'])


def outcome(row, current, previous):
    polar = row['polar']
    aligned = study.aligned(polar, current)
    ok = study.eligible(current) and aligned
    status = 'time_mismatch' if current['observed_at'] and not aligned else current['quality']
    gap = (datetime.fromisoformat(current['observed_at']) - datetime.fromisoformat(previous['observed_at'])
           if ok and study.eligible(previous) else None)
    paired = (gap is not None and 540 <= gap.total_seconds() <= 660 and
              previous['daylight'] == current['daylight'] and previous['pixel'] == current['pixel'])
    answers = study.screen(current, previous) if ok else dict.fromkeys(study.RULES)
    return row | dict(satellite='Himawari-8', current=current, previous=previous,
                      observed_at=current['observed_at'], quality=status, light=current['daylight'],
                      eligible=ok, paired=paired, delay=study.line_clock(current, polar),
                      as_of=study.preceding(previous, current, polar), **answers)


def evaluate(job):
    path, pins, (row, (stamp, point)) = job
    require(stamp == row['slot'] and selected(row), 'Unplanned time or record')
    slot = datetime.fromisoformat(stamp)
    previous, current = [frame(path, pins, slot + timedelta(minutes=t), point)
                         for t in study.archive.OFFSETS]
    return outcome(row, current, previous)


def run(root, download=False):
    jobs = plan(root)
    path = directory(root/'handover')
    urls = requests(jobs)
    if download:
        require(acquire(path, urls) == SCANS, 'Changed H08 archive')
    pins = checked(path, urls)
    with ProcessPoolExecutor(4) as pool:
        rows = list(pool.map(evaluate, ((path, pins, job) for job in jobs)))
    groups = {tag:study.count([r for r in rows if r['tag'] == tag]) for tag in study.TAGS}
    result = dict(satellite='Himawari-8', part='later', comparison=review.RESULTS['later'],
                  recipe=review.RECIPE, files=SCANS, outcomes=rows, summary=groups,
                  acceptance=False, field_evidence=False)
    publish(path/'results.json', result)
    print(digest((path/'results.json').read_bytes()), groups)


if __name__ == '__main__':
    os.umask(0o077)
    run(directory(sys.argv[1]), download=sys.argv[2:] == ['--download'])
