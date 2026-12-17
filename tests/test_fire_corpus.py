from datetime import datetime, timezone
import json

import pytest

from scripts import fire_corpus as corpus
from scripts.fire_corpus_partition import dates_and_views, partition
from scripts.fire_corpus_controls import SOURCES, HOLDOUT, SCENES


def html(stamp, offsets=corpus.OFFSETS):
    return ''.join(f'<a href={stamp+i}_{i:+06}.jpg>label</a>'.replace('+','%2B') for i in offsets)


def group(date, name, camera='xy-n-mobo-c'):
    return f'<a href={date}_{name}_{camera}/index.html>'


def test_anchor_in_seconds_and_no_duplicate_first_frame():
    stamp = 1750077111
    onset, rows = corpus.sample(html(stamp, (-59, 59,120,180,600)))
    assert onset == stamp
    assert [row[1] for row in rows] == [-59,59,120,180,600]
    assert rows[1][2] == f'{stamp+59}_%2B00059.jpg'


def test_inconsistent_and_late_sequences_are_rejected():
    with pytest.raises(ValueError,match='inconsistent'):
        corpus.sample(html(1750077111)+html(1750077122))
    with pytest.raises(ValueError,match='incomplete'):
        corpus.sample(html(1750077111,(-300,-60,180,600)))


def test_one_named_event_per_day_and_no_reuse_of_previous_benchmark():
    lines = [group(d,'PreviouslySeen') for d in corpus.SEEN]
    lines.extend([group('20210101','VisibleFire'),group('20210102','VISIBLE'),
                  group('20210103','JEEP-ON-FIRE'),group('20210104','PrescribedFire'),
                  group('20210105','Fire'),group('20210106','ElsewhereFire'),
                  group('20210106','ElsewhereFire','xx-s-mobo-m'),
                  group('20270101','FutureFire')])
    ordered = corpus.sequences('\n'.join(lines))
    assert ordered == corpus.sequences('\n'.join(reversed(lines)))
    assert set(ordered)=={'20210101_VisibleFire_xy-n-mobo-c','20210106_ElsewhereFire_xy-n-mobo-c'}


def test_second_pass_reserves_entire_stations_and_uses_separate_days(tmp_path):
    primary=[dict(group='20200201_BridgeFire_x',onset=1580515200)]
    page=group('20200201','FIRE')+group('20200202','FIRE')+group('20160604','FIRE')
    for day in range(1,26):
        # One camera station can be observed on several distinct days.
        page+=group(f'2020{3+(day//10):02d}{(day%10)*2+1:02d}','FIRE',f's{day%8}-e-mobo-c')
    (tmp_path/'archive.live.html').write_text(page)
    chosen=dates_and_views(page,primary)
    assert len(chosen)==25 and all(g[:6]>'202002' for g in chosen)
    for g in chosen:
        directory=tmp_path/'catalog'/g
        directory.mkdir(parents=True)
        stamp=int(datetime.strptime(g[:8],'%Y%m%d').replace(tzinfo=timezone.utc).timestamp())
        (directory/'index.html').write_text(html(stamp))
    result=partition(tmp_path,primary)
    a,b=({r['group'].split('_')[-1].split('-')[0] for r in result[k]} for k in ('development','holdout'))
    assert a and b and not a & b


def test_offline_verification_checks_bytes_and_split(tmp_path,monkeypatch):
    data=[dict(file='frame.jpg',sha256=corpus.sha(b'original'))]
    locked=corpus.sha(json.dumps(data,sort_keys=True,separators=(',',':')).encode())
    monkeypatch.setitem(corpus.LOCKS,'trial',locked)
    (tmp_path/'frame.jpg').write_bytes(b'altered')
    (tmp_path/'trial.json').write_text(json.dumps(data))
    with pytest.raises(ValueError, match='digest'):
        corpus.verify(tmp_path,'trial')
    data[0]['split']='train'
    (tmp_path/'trial.json').write_text(json.dumps(data))
    with pytest.raises(ValueError, match='protocol'):
        corpus.verify(tmp_path,'trial')


def test_nps_videos_keep_disjoint_credits_and_source_hashes():
    metadata=(*SOURCES,*HOLDOUT)
    assert len({digest for uid,digest,credit in metadata})==len(metadata)==10
    assert {uid[:8] for uid,digest,credit in metadata}==set(SCENES)
    assert all('NPS' in credit for uid,digest,credit in metadata)
