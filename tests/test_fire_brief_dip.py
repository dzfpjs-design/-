"""A single, corroborated low sample must not reopen a stable small smoke track."""
from datetime import timedelta
from hashlib import sha256
from io import BytesIO
import time

from PIL import Image, ImageDraw
import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from generic_agents import industry_video_worker as video
from generic_agents.db import engine
from generic_agents.fire_area_guard import observe
from generic_agents.fire_media_clock import Capture
from generic_agents.industry_video import IndustryVideoWatch
from generic_agents.industry_worker import process_workspace
from generic_agents.smoke_detector import _judge
from generic_agents.smoke_sequence import SmokeFrame
from generic_agents.worker import process_once
from tests.test_fire_area_guard import ORIGIN
from tests.test_fire_batch_locations import _original
from tests.test_fire_continuity import alarms
from tests.test_fire_continuous_watch import start
from tests.test_fire_parallel_review import fail
from tests.test_industry_video import station  # noqa: F401
from tests.test_setup_trial import _ok

LEFT = (.15, .32, .26, .47)
RIGHT = (.70, .25, .82, .40)


def _photo(n):
    image = Image.new('RGB', (240, 160), '#739573')
    draw = ImageDraw.Draw(image)
    for x in range(4, 240, 15):
        draw.line((x, 80+x%19, x+5, 150), fill='#173f26', width=6)
    draw.ellipse((36, 53, 52+n, 74), fill='white')
    out = BytesIO()
    image.save(out, 'JPEG')
    return out.getvalue()


@pytest.mark.parametrize('case', ['supported', 'other_region', 'other_auxiliary',
                                  'low_score', 'two_dips', 'clock_reset'])
def test_stable_small_smoke_requires_independent_support_through_a_dip(
        client, station, monkeypatch, case):  # noqa: F811
    wid, current, stop = start(client, station)
    url = station[1]
    assert current.staff.get(url+'/video-watch').status_code == 403
    frames, snapshots, scored = [], [], {}
    # A temporally supported follow-up needs an earlier comparable reference
    # at least 2 seconds old. Only the last two batches test the interruption.
    sizes = (5, 3, 4 if case == 'two_dips' else 3, 2)
    photos = {i: _photo(i) for i in range(1, sum(sizes)+1)}
    assert len(set(photos.values())) == len(photos)

    def infer(batch, context, *args):
        segment = context['_segment']
        segment['area_checked'] = True
        rows = []
        for (at, raw), (_, n) in zip(batch, batch.media, strict=True):
            low = n == 10 or (n == 11 and case == 'two_dips')
            score = (.24 if case == 'low_score' else .49) if low else .80
            primary = RIGHT if low and case == 'other_region' else LEFT
            second = RIGHT if low and case == 'other_auxiliary' else primary
            frame = SmokeFrame(wid, context['source_id'], context['view_id'],
                               sha256(raw).hexdigest(), at, score, primary, .77, second)
            # Registration and detector outputs are controlled. Use the real
            # classification, including the minimum age of previous evidence.
            result = _judge(frame, tuple(frames), context['threshold'])
            frames.append(frame)
            result.update(visibility='detail', view_stable=True, needs_observation=False)
            observe(segment['area'], ORIGIN, result)
            scored[n] = result.copy()
            rows.append(result)
        return rows

    def read(gateway, channel, deadline, permit, submit, **options):
        base, start_tick = permit.stamp(), time.monotonic()
        n = 0
        for count in sizes:
            batch = Capture()
            for _ in range(count):
                n += 1
                elapsed = (n-1)*250000
                at = base + timedelta(microseconds=elapsed)
                pts = elapsed - (2000000 if case == 'clock_reset' and n >= 9 else 0)
                batch.append((at, photos[n]))
                batch.media.append((pts, n))
                batch.deliveries.append(at)
            time.sleep(max(0., start_tick + elapsed/1e6 - time.monotonic()))
            permit()
            submit(batch)
            while process_once(workspace_id=wid, kinds=['process_observation'], deliver=False):
                process_workspace(wid)
            with Session(engine()) as db:
                data = db.scalars(select(IndustryVideoWatch).filter_by(workspace_id=wid)).one().data
                snapshots.append((data['sent']['signal'], data.get('plume'), data['capture']['resets']))

    monkeypatch.setattr(video, 'read_segment', read)
    monkeypatch.setattr(video, 'infer', infer)
    monkeypatch.setattr(video, '_blocked', fail)
    assert video.watch_once(wid)
    assert not current()['issue']
    assert len(snapshots) == 4
    first = snapshots[0][0]
    assert snapshots[1][0] == first and snapshots[1][1]['last'] == first
    assert not scored[10]['alarm']
    if case != 'other_region':
        assert scored[10]['category'] == 'persistent' and scored[10]['support_count'] == 2
    assert snapshots[-1][2] == int(case == 'clock_reset')
    engine().dispose()
    linked = alarms(wid)
    originals = {signal: _original(client, url, task, signal) for signal, task in linked.items()}
    assert originals[first] in [photos[i] for i in range(1, 6)]
    assert _ok(client.get(url+'/alerts'))['total'] == len(set(linked.values()))
    if case == 'supported':
        assert all(signal == first and track and track['last'] == first
                   for signal, track, _ in snapshots)
        assert set(linked) == {first}
    else:
        # A real break or contradictory location cannot silently absorb
        # the next independent strong photo into the original dispatch.
        assert any(task != linked[first] and originals[signal] in [
            photos[i] for i, result in scored.items() if i >= 9 and result['alarm']]
                   for signal, task in linked.items())
    _ok(stop('stop'))
    assert not video.watch_once(wid)
