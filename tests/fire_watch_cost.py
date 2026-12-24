"""Opt-in timings for local reader stress tests. No IDs, URLs, SQL or images."""
from collections import Counter
from functools import wraps
import json
import os
from pathlib import Path
import threading
from time import perf_counter

from sqlalchemy import event

from generic_agents import fire_inference_worker as detector
from generic_agents import industry_video_inference as inference
from generic_agents import industry_video_node as node
from generic_agents import industry_video_segment as segment
from generic_agents import industry_video_worker as worker


def instrument(output):
    local = threading.local()
    stream = output.open('x', encoding='ascii', buffering=1)
    lock = threading.Lock()

    def record(row):
        with lock:
            stream.write(json.dumps(row) + '\n')

    class MeasureBatch(segment.ThreadPoolExecutor):
        def submit(self, fn, *args, **kwargs):
            if fn.__name__ != 'ordered':
                return super().submit(fn, *args, **kwargs)
            queued = perf_counter()

            def run():
                start = perf_counter()
                ok = False
                try:
                    value = fn(*args, **kwargs)
                    ok = True
                    return value
                finally:
                    record(dict(stage='batch', ok=ok, frames=len(args[1]),
                                queue_ms=round(1000*(start - queued), 3),
                                batch_ms=round(1000*(perf_counter() - start), 3)))

            return super().submit(run)

    segment.ThreadPoolExecutor = MeasureBatch

    def timed(module, name, label):
        target = getattr(module, name)

        @wraps(target)
        def measure(*args, **kwargs):
            stats = getattr(local, 'stats', None)
            outer = stats is None
            if outer:
                local.stats = stats = Counter()
            kind = label
            if name == '_authorized_read' and kwargs.get('checking'):
                kind = 'permit'
            start = perf_counter()
            ok = False
            try:
                value = target(*args, **kwargs)
                ok = True
                return value
            finally:
                stats[kind + '_ms'] += round((perf_counter() - start) * 1000, 3)
                if outer:
                    local.stats = None
                    record(dict(stats, stage=kind, ok=ok))

        setattr(module, name, measure)

    @event.listens_for(node.engine(), 'before_cursor_execute')
    def before(conn, cursor, statement, params, context, many):
        local.tick = perf_counter()

    @event.listens_for(node.engine(), 'after_cursor_execute')
    def after(conn, cursor, statement, params, context, many):
        stats = getattr(local, 'stats', None)
        if stats is None:
            return
        ms = (perf_counter() - local.tick) * 1000
        stats['calls'] += 1
        stats['sql_ms'] += round(ms, 3)
        if 'FOR UPDATE' in statement or 'FOR SHARE' in statement:
            kind = 'instance' if 'FROM domain_instances ' in statement else 'other'
            stats[kind + '_lock_query_ms'] += round(ms, 3)

    timed(worker, '_authorized_read', 'write_check')
    timed(worker, '_authorized', 'app_check')
    timed(worker, '_post', 'publish')
    timed(worker, 'infer', 'inference')
    timed(inference, '_acquire_lane', 'queue')
    timed(detector, '_execute', 'model')
    timed(worker, '_review_skipped', 'extra')


if __name__ == '__main__':
    instrument(Path(os.environ['GA_FIRE_RTSP_OUTPUT']) / ('cost-%s.jsonl' % os.getpid()))
    node.main()
