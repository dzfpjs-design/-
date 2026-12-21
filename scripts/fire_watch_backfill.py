"""Replay every deferred or skipped photo offline. Never import results as timed evidence."""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import os
from pathlib import Path
import sys

from generic_agents import fire_rapid_review as rapid
from scripts import fire_watch_timed as watch
from scripts.fire_cite_archive import check
from scripts.fire_occurrence_source import digest, publish, verified_json

FRESH = '1f694009c0792c5f17a4deae0d7ba4645c2072d88b7fd67ffb302140dfd3426c'


def restore(root, timed, source, expected):
    packet = verified_json(timed/'index.json', expected)
    # Read the sealed plan without rewriting it when the scheduling code evolves.
    data = verified_json(root/'index.json', source)
    pin = packet['plan']
    plan = verified_json(timed/'plan.json', pin)
    clips = data['clips']
    waves = watch.schedule(clips)
    check(plan['source']==source and plan['waves']==waves and plan['rule']==watch.POLICY
          and plan['weights']==[*rapid.PINS,rapid.WEIGHT] and plan['revision']==rapid.REVISION
          and all(obj[k] is False for obj in (data, plan, packet) for k in watch.OFFLINE),
          'Wrong camera, weights or evidence type')
    watch.validate(root, clips)
    names = [f'wave-{i}' for i in range(len(waves))]
    check(packet == dict(waves=packet['waves'], plan=pin, **watch.OFFLINE)
          and sorted(packet['waves']) == names, 'Different playback')
    series = {}
    for i, (tag, keys) in enumerate(zip(names, waves)):
        wave = verified_json(timed/(tag+'.json'), packet['waves'][tag])
        check(wave['plan']==pin and wave['wave']==i and sorted(wave['outputs'])==sorted(keys)
              and all(wave[k] is False for k in watch.OFFLINE), 'Different model group')
        for key, rows in wave['outputs'].items():
            for frame, item in zip(clips[key]['frames'], rows, strict=True):
                r, s = item['result'], item['review']
                check((frame['t_ms'], frame['sha256']) == (item['t_ms'], item['sha'])
                      and 0 <= item['start_ms'] <= item['latency_ms']
                      and (s['state'] in ('located','empty','unavailable','saturated')
                           if watch.qualifies(r) else s['state']=='not_requested')
                      and (s['box'] is not None)==(s['state']=='located'),
                      'Unmatched camera request')
            series[key] = rows
    return clips, series


def fill(root, timed, out, source, expected):
    clips, series = restore(root, timed, source, expected)
    watch.private(out)
    plan = dict(source=source, playback=expected, model=rapid.REVISION, clock=False,
                program=digest(Path(__file__).read_bytes()), **watch.OFFLINE)
    publish(out/'plan.json', plan)
    pin = digest((out/'plan.json').read_bytes())
    python, _ = watch.local_models()

    def one(key):
        path = out/(key+'.json')
        inputs = [(f['file'], f['sha256']) for f, row in zip(clips[key]['frames'], series[key], strict=True)
                  if row['review']['state'] not in ('located','empty')]
        if not path.exists():
            with rapid.RapidReview(python, os.environ['GA_RAPID_WEIGHT']) as model:
                boxes = [model(watch.photo(root, name, sha)) for name, sha in inputs]
            publish(path, dict(plan=pin, key=key, photos=[x[1] for x in inputs], boxes=boxes, **watch.OFFLINE))
        print(key, len(inputs), flush=True)
        return digest(path.read_bytes())

    with ThreadPoolExecutor(4) as workers:
        reports = dict(zip(clips, workers.map(one, clips), strict=True))
    publish(out/'index.json', dict(plan=pin, reports=reports, **watch.OFFLINE))
    print('index', digest((out/'index.json').read_bytes()))


if __name__=='__main__':
    a,b,c,source,replay = sys.argv[1:]
    fill(Path(a), Path(b), Path(c), source, replay)
