"""Signal loss at the decoder pipe is independent of camera image content."""
from datetime import datetime, timedelta, timezone
from io import BytesIO
import json
import os

from PIL import Image
import pytest

from generic_agents.fire_adjacent import CameraPipe
from generic_agents.fire_signal import failed_read, update


START = datetime(2026, 1, 1, tzinfo=timezone.utc)


def _read():
    return dict(receipt='r1', stream_until=(START+timedelta(seconds=60)).timestamp(),
                analyzed_through=START.isoformat(), latest=dict(at=START.isoformat(), alarm=True))


def _frame(data, seconds, color):
    jpeg = BytesIO()
    Image.new('RGB', (256, 160), color).save(jpeg, 'JPEG')
    at = START + timedelta(seconds=seconds)
    return update(data, [(at, jpeg.getvalue())], [dict(visibility='detail', view_stable=True)])


def test_decoder_eof_without_picture_requires_two_changed_views_after_reconnect():
    reader, writer = os.pipe()
    os.close(writer)
    with os.fdopen(reader, 'rb') as stream, pytest.raises(EOFError) as lost:
        CameraPipe().read(stream)
    before = _read()
    at = START + timedelta(seconds=3)
    data, changes = failed_read(before, 'capture', lost.value, at)
    assert changes == [('lost', dict(since=at.isoformat()))]
    assert data['latest'] == before['latest'] and data['analyzed_through'] == before['analyzed_through']
    assert data['signal_outage']['missing'] and 'signal_outage' not in before
    data = json.loads(json.dumps(data))
    assert _frame(data, 2, 'red') == [] and data['signal_outage']['missing']
    assert _frame(data, 13, 'green') == [] and not data['signal_outage']['missing']
    assert _frame(data, 16, 'green') == []
    data, changes = failed_read(data, 'capture', TimeoutError('Silent camera'), START+timedelta(seconds=25))
    assert changes == [] and data['signal_outage']['missing']
    assert _frame(data, 35, 'blue') == _frame(data, 36, 'green') == []
    assert _frame(data, 37, 'red') == [('restored', dict(
        since=at.isoformat(), confirmed=(START+timedelta(seconds=37)).isoformat()))]
    assert 'signal_outage' not in data


@pytest.mark.parametrize('stage, exc, seconds', [
    ('capture', TimeoutError('Processing queue full'), 5),
    ('capture', TimeoutError('No read time remaining'), 5),
    ('capture', EOFError('No camera frames'), 60),
    ('capture', EOFError('stream ended'), 60),
    ('capture', PermissionError('revoked'), 5),
    ('permissions', EOFError('stream ended'), 5),
    ('detect', TimeoutError('Silent camera'), 5),
    ('save', EOFError('stream ended'), 5),
])
def test_other_failures_break_tracking_without_asserting_signal_loss(stage, exc, seconds):
    data, changes = failed_read(dict(_read(), repeat_track={'signal': 'prior'}),
                                stage, exc, START+timedelta(seconds=seconds))
    assert changes == [] and 'signal_outage' not in data
    assert data['alarm_interrupted'] and 'repeat_track' not in data


def test_silent_camera_needs_active_read_receipt():
    data = _read()
    fault = TimeoutError('Silent camera')
    assert failed_read(data, 'capture', fault, START)[1] == [('lost', dict(since=START.isoformat()))]
    for key in ('stream_until', 'receipt'):
        unchanged, changes = failed_read(dict(data, **{key: None}), 'capture', fault, START)
        assert not changes and 'signal_outage' not in unchanged
