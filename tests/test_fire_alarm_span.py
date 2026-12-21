"""Measure available context, never the ability to detect smoke or confirm a fire."""
from datetime import datetime, timedelta, timezone
from hashlib import sha256
import json
import os
from pathlib import Path
import subprocess
import sys
from types import SimpleNamespace


def decode(destination):
    import cv2
    from PIL import Image
    from generic_agents.instance_live_video_runner import picture
    from scripts.fire_alert_video import MANIFEST, checked
    from scripts.fire_timed_review import sample_times

    root = Path(os.environ['GA_FIRE_BACKDROP_ROOT'])/'连续视频/FIRESENSE'
    inputs = json.loads(checked(root/'manifest.json', MANIFEST))
    records = {}
    for clip in inputs:
        if clip['duration_seconds'] < 60 or clip['decoder_reported_error']:
            continue
        source = root/clip['file']
        checked(source, clip['sha256'])
        times = json.loads(checked(root/clip['pts_file'],clip['pts_sha256']))
        by_index = dict(sample_times(times, clip['time_base']))
        reader = cv2.VideoCapture(str(source))
        try:
            for i in range(len(times)):
                ok, bgr = reader.read()
                if not ok:
                    raise ValueError('Truncated input')
                if i not in by_index:
                    continue
                if by_index[i] >= 60:
                    break
                image = Image.fromarray(cv2.cvtColor(bgr,cv2.COLOR_BGR2RGB))
                frame = SimpleNamespace(width=image.width, height=image.height, to_image=image.copy)
                for quality in (72,90):
                    key = source.stem+'-'+str(quality)
                    name = key+'-'+str(i)+'.jpg'
                    raw = picture(frame,quality=quality)
                    (destination/name).write_bytes(raw)
                    records.setdefault(key,[]).append([i, round(by_index[i]*1_000_000), name,
                                                        sha256(raw).hexdigest()])
        finally:
            reader.release()
    if len(records) != 8:
        raise ValueError('Unexpected coverage')
    print(json.dumps(records))


def replay(directory):
    from generic_agents.fire_onset import BeforeAlarm, BYTE_LIMIT, LIMIT
    clips = json.loads(subprocess.check_output([os.environ['GA_SMOKE_PYTHON'], '-B', '-m',
                      'tests.test_fire_alarm_span', str(directory)], text=True, timeout=90))
    start = datetime(2026,1,1,tzinfo=timezone.utc)
    report = {}
    for name, frames in clips.items():
        before = BeforeAlarm()
        peak = 0
        for i, pts, filename, expected in frames:
            raw = (directory/filename).read_bytes()
            assert sha256(raw).hexdigest() == expected
            # Only the end of the test interval is marked as a trigger.
            result = dict(view_stable=True, alarm=i==frames[-1][0], media_clock=dict(pts_us=pts,ordinal=i))
            out = before.steps([(start + timedelta(microseconds=pts),raw)], [result], 0)
            peak = max(peak, before.size)
            assert before.size <= 3*BYTE_LIMIT and len(before.history)<=120
        assert out
        anchor, selected = out
        offsets = [round((anchor[0]-e[0]).total_seconds(),4) for e in selected]
        assert len(selected) <= LIMIT and sum(len(e[4]) for e in selected)<=BYTE_LIMIT
        assert len({e[3] for e in selected+[anchor]})==len(selected)+1
        report[name] = dict(samples=len(frames), trigger=anchor[1]/1e6, offsets=offsets, peak=peak,
                            retained=sum(len(e[4]) for e in selected))
    return report


if __name__=='__main__':
    decode(Path(sys.argv[1]))
else:
    import pytest

    @pytest.mark.parametrize('size', [12_000, 230_000, 1_048_576])
    def test_long_history_stays_bounded_without_filling_observation_gaps(size):
        from generic_agents.fire_onset import BeforeAlarm, BYTE_LIMIT, LIMIT
        history = BeforeAlarm()
        start = datetime(2026,1,1,tzinfo=timezone.utc)

        def accept(i, **change):
            at = start+timedelta(milliseconds=250*i)
            raw = i.to_bytes(4, 'big') + bytes(size-4)
            result = dict(alarm=False, view_stable=True, media_clock=dict(pts_us=i*250000,ordinal=i))
            result.update(change)
            return history.steps([(at,raw)], [result], 0)

        for i in range(239):
            assert accept(i) is None
            assert history.size == sum(len(r[4]) for r in history.history) <= BYTE_LIMIT*3
            assert len(history.history)<=120 and history.history[-1][2]==i
        alarm, rows = accept(239,alarm=True)
        assert len(rows)==min(LIMIT,BYTE_LIMIT//size)
        assert (alarm[0]-rows[-1][0]).total_seconds()<=1
        assert 50 <= (alarm[0]-rows[0][0]).total_seconds() <= 60
        assert not history.history and not history.size
        for i in range(240,381):
            accept(i)
        accept(381, visibility='limited')
        assert not history.history and not history.size
        accept(382)
        assert accept(391,alarm=True) is None

    @pytest.mark.skipif(not (os.getenv('GA_FIRE_BACKDROP_ROOT') and os.getenv('GA_SMOKE_PYTHON')),
                        reason='Requires the verified FIRESENSE recordings and local decoder')
    def test_time_coverage_on_long_recordings(tmp_path):
        report = replay(tmp_path)
        (tmp_path/'spans.json').write_text(json.dumps(report,sort_keys=True))
        for case, item in report.items():
            assert item['offsets'][0] >= 50 and item['offsets'][-1] <= 1, case
