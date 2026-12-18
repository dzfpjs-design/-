from datetime import datetime, timedelta, timezone
from io import BytesIO

from PIL import Image
from generic_agents.fire_signal import interrupted, update


def test_restoration_requires_real_change_and_fresh_reads():
    at = datetime.now(timezone.utc)
    data = {'signal_outage': {'last': 'corrupt'}, 'repeat_track': {'signal': 'old'}}
    def read(seconds, colour='green', **kw):
        file = BytesIO()
        Image.new('RGB', (280, 180), colour).save(file, 'JPEG')
        return update(data, [(at+timedelta(seconds=seconds), file.getvalue()+bytes([seconds]))],
                      [dict(visibility='detail', **kw)])
    assert read(0, signal_missing=True)[0][0] == 'lost'
    assert read(1) == read(4) == []  # Only trailing metadata differs.
    assert read(65, 'red') == []  # Recovery took too long to trust the first view.
    data = interrupted(data)
    assert 'repeat_track' not in data
    assert read(68) == read(69, 'blue') == read(67, 'black') == []
    assert read(70, 'blue') == [('restored', {'since': at.isoformat(),
                                              'confirmed': (at+timedelta(seconds=70)).isoformat()})]
    assert 'signal_outage' not in data
