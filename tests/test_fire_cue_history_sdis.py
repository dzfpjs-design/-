"""Synthetic frame histories. The offline archive is not needed."""
from datetime import datetime, timedelta
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import Mock, patch

from scripts import fire_cue_history_sdis as audit

HERE = [.3, .4, .4, .5]
ELSEWHERE = [.7, .4, .8, .5]


def photo(t, *, smoke=False, p=.6, q=.1, primary=HERE, anchor=HERE, trial=None, view='test-0'):
    start = datetime(2024, 1, 1)
    when = start + timedelta(seconds=t)
    record = dict(origin='pyronear/pyro-sdis', revision=audit.REVISION,
                  partner='a', site='a_test', view=view, file=str(t)+'.jpg',
                  sha256=sha256(str((view,t)).encode()).hexdigest(),
                  source_time=when.strftime('%Y-%m-%dT%H-%M-%S'), source_date=when.date().isoformat(),
                  timestamp=int((when-datetime(1970, 1, 1)).total_seconds()), timezone=None,
                  time_basis='source_wall_clock_unknown_offset', split='matched',
                  truth=int(smoke), boxes=[HERE] if smoke else [])
    pred = dict(key=record['sha256'], primary=p, primary_box=primary if p>=.5 else None,
                secondary=q, anchor=anchor, crop=trial)
    return audit.frame(record, pred, '同源复测')


def close(*_):
    return dict(orb=True, sift=dict(status='close'))


class History(TestCase):
    def test_earlier_clear_same_view_only(self):
        compare = Mock(side_effect=close)
        frames = [photo(8, smoke=True), photo(6, smoke=True), photo(3, view='test-1'),
                  photo(12, primary=ELSEWHERE), photo(5, p=.1, q=.1)]
        rows = audit.cases(frames, compare)
        row = rows[3]
        self.assertEqual((row['total_earlier'],row['prior_clear'],row['nearest_clear_seconds']), (2,1,3))
        self.assertEqual(row['history'], [])
        self.assertEqual(len(rows),len(frames))
        self.assertFalse(compare.called)
        with self.assertRaisesRegex(ValueError, 'Ambiguous'):
            audit.cases([frames[0],frames[0]], close)

    def test_distinct_dates_are_not_elapsed_days_or_frame_counts(self):
        query = photo(86401, smoke=True, p=.41, q=.55,
                      trial=dict(score=.5, box=HERE, confirmed=True))
        items = audit.cases([query, photo(86398), photo(86399), photo(86400)], close)
        item = items[-1]
        self.assertEqual((item['distinct_days'],item['same_day_hits'],item['cross_day_both']), (1,1,2))
        self.assertEqual([x['seconds_before'] for x in item['history']], [3,2,1])
        m = audit.summary(items)['smoke']['confirmed_crop']
        self.assertEqual((m['located'],m['cross_day_both'],m['two_prior_dates'],m['clear_within_60s']),
                         (1,1,0,1))
        self.assertEqual(audit.cases([*map(photo,(1,86401,172802))],close)[-1]['distinct_days'],2)

    def test_both_geometry_checks_and_raw_boxes(self):
        prior = photo(0, p=.7, primary=ELSEWHERE, q=.5)
        current = photo(90000, p=.3, q=.5)
        third = photo(180000, p=.1, q=.1)
        comparator = Mock(return_value=dict(orb=True, sift=dict(status='small_shift')))
        rows = audit.cases([prior,current,third], comparator)
        hit = rows[1]['history'][0]
        self.assertEqual((hit['primary_iou'],hit['secondary_iou'],hit['aligned']), (0,1,False))
        self.assertEqual((rows[1]['cross_day_orb'],rows[1]['cross_day_sift'],rows[1]['distinct_days']), (1,0,0))
        self.assertEqual(rows[1]['current']['route'], 'secondary_only')
        self.assertEqual(rows[2]['current']['route'], 'no_cue')
        self.assertEqual(audit.summary(rows)['clear']['all']['clear_within_24h'],0)
        self.assertEqual(comparator.call_count,1)
        self.assertEqual(audit.cases([prior,current],lambda *_:dict(orb=False,sift=dict(status='close')))[1]['distinct_days'],0)

    def test_invalid_and_disjoint_confirmations_do_not_enter_audit(self):
        for trial in (dict(score=.49, box=HERE, confirmed=True),dict(score=.9, box=ELSEWHERE, confirmed=True)):
            with self.assertRaisesRegex(ValueError,'Invalid crop'):
                photo(1,p=.49,q=.55,trial=trial)

    def test_hash_and_redirect_fail_closed(self):
        with TemporaryDirectory() as folder:
            root = Path(folder).resolve()
            picture = root/'frame.jpg'
            picture.write_bytes(b'frame')
            example = dict(file=picture.name, key=sha256(b'frame').hexdigest())
            self.assertEqual(audit.original(root, example), b'frame')
            picture.write_bytes(b'different')
            with self.assertRaisesRegex(ValueError,'Changed original'):
                audit.original(root, example)
            (root/'alias.jpg').symlink_to(picture)
            with self.assertRaisesRegex(ValueError,'redirected'):
                audit.locked_file(root, 'alias.jpg')

    def test_frozen_replay_artifact_and_directory_permissions(self):
        with TemporaryDirectory() as folder:
            root = Path(folder).resolve()
            private = root/'private'
            frames = [photo(5),photo(100000)]
            with patch.object(audit, 'records', return_value=frames), patch.object(audit,'background',close), patch('builtins.print'):
                report = audit.run(root,private)
                self.assertEqual(report,audit.run(root,private))
                replay = audit.read(private/'replay.json',report['replay'])
                self.assertFalse(replay['workstation_match'] or replay['historical_disposition_time_known'])
                self.assertEqual(replay['cases'][1]['history'][0]['file'],frames[0]['file'])
                private.chmod(0o755)
                with self.assertRaises(ValueError):
                    audit.run(root,private)
