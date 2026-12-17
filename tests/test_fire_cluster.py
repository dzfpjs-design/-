"""Source-object accounting never changes the detector or the original hit window."""
from pathlib import Path
import os

import pytest

from scripts.fire_cluster_eval import evaluate, groups, pair, recurrence, score


def test_grouping_never_gives_neighbor_or_late_credit():
    cells = {(120, 12, 13), (120, 11, 13), (130, 12, 13)}
    assert len(groups(cells)) == 1
    assert len(groups(cells | {(150, 12, 13)})) == 2
    neighbor = score(cells, {(120, 12, 14), (140, 12, 13)})
    assert (neighbor['matched'], neighbor['missed'], neighbor['unconfirmed']) == (0, 1, 2)
    assert score(cells, {(140, 12, 13)}, diagonal=True)['matched'] == 0
    exact = score(cells, {(120, 12, 13), (130, 12, 13)}, detail=True)
    assert exact['reference'] == exact['matched'] == exact['alarms'] == 1


def test_diagonal_and_empty_reference_cases():
    cells = {(10, 1, 1), (10, 2, 2)}
    assert len(groups(cells)) == 2 and len(groups(cells, diagonal=True)) == 1
    assert score([], cells)['unconfirmed'] == 2
    assert score(cells, [])['missed'] == 2


def test_merge_and_split_are_not_labeled_as_false_alarms():
    ends = {(20, 1, 1), (20, 3, 1)}
    bridge = ends | {(20, 2, 1)}
    merged = score(ends, bridge)
    assert merged['matched'] == merged['merged'] == merged['missed'] == 1
    split = score(bridge, ends)
    assert split['matched'] == split['split'] == 1
    assert split['unconfirmed'] == merged['unconfirmed'] == 0


def test_one_to_one_assignment_permits_reassignment_without_adding_edges():
    reference = [{1, 2}, {3, 4}, {5, 6}]
    alerts = [{1, 3}, {2, 5}, {4, 6}]
    assignment, _ = pair(reference, alerts)
    assert len(set(assignment.values())) == 3
    assert all(reference[i] & alerts[j] for i, j in assignment.items())


def test_static_sources_need_earlier_distinct_dates_and_no_mixed_history():
    def event(date, point, kind):
        return (date, '1240', 'Terra', point, kind)

    a, b, c = (5, 1), (5, 2), (5, 3)
    prior = [event(day, point, '2') for day in ('2020-01-01', '2020-01-02') for point in (a, b)]
    prior.extend([event('2020-01-01', b, '0'), event('2020-01-03', a, '0'),
                  event('2020-01-01', c, '2'), event('2020-01-01', c, '2'),
                  event('2020-01-04', c, '2')])
    repeated, typed = recurrence(prior, '2020-01-03')
    assert repeated == {a, b} and typed == {a}


def test_empty_or_corrupt_cloud_matrix_fails_closed(tmp_path):
    (tmp_path / 'comparison.json').write_bytes(b'{}')
    with pytest.raises(ValueError, match='云矩阵'):
        evaluate(tmp_path, tmp_path)


@pytest.mark.skipif(not os.getenv('GA_CLOUD_REPLAY'), reason='requires local FIRMS and cloud archives')
def test_original_scans_and_independent_overpass_objects():
    results = evaluate(Path(os.environ['GA_FIRE_SATELLITE_MATCH']), Path(os.environ['GA_CLOUD_REPLAY']))
    assert [(v['direct']['reference'], v['direct']['matched'], v['persistent']['matched'])
            for v in results.values()] == [(2, 0, 0), (11, 2, 1), (15, 8, 7), (23, 14, 12)]
    assert results['development']['later_only'][0]['offset_s'] == 535.903
    first, second = results['comparison_1'], results['comparison_2']
    assert first['cloud_veto']['matched'] + second['cloud_veto']['matched'] == 3
    assert first['with_revisit']['matched'] + second['with_revisit']['matched'] == 11
    assert second['static'][0]['known'] and not second['static'][0]['alert']
    day = results['daytime']
    assert (day['reference_cells'], day['direct']['single_cell'], day['direct']['single_matched']) == (674, 5, 0)
    assert day['repeat']['removed_hits'] == 186 and day['repeat']['retained']['matched'] == 12
    mixed, = day['static']
    assert mixed['alert'] and mixed['same_sensor_fire'] == 1 and mixed['other_sensor_fire'] == 4
    for row in results.values():
        direct = row['direct']
        assert direct['matched'] + direct['missed'] == direct['reference']
        assert direct['matched'] + direct['unconfirmed'] + direct['split'] == direct['alarms']
        assert all(abs(obj['scan_offset_s']) <= 360 for obj in direct['objects'] if 'scan_offset_s' in obj)
        assert all(1199 < seconds < 1201 for seconds in row['confirmation_s'])
