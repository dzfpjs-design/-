"""Trace only disposable loopback tests. A failed commit never contributes a trace."""
from contextlib import contextmanager
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import sys

from sqlalchemy import event
from sqlalchemy.engine import make_url


@contextmanager
def trace(path):
    url=make_url(os.environ['GA_DATABASE_URL'])
    if url.host!='127.0.0.1' or not re.fullmatch('ga_test_[a-f0-9]{12}',url.database or ''):
        raise ValueError('Expected disposable database')
    from generic_agents import industry_video_worker as video
    from generic_agents.db import engine
    if engine().url!=url:
        raise ValueError('Wrong worker connection')
    original=video._post
    descriptor=os.open(path,os.O_WRONLY|os.O_CREAT|os.O_EXCL|os.O_APPEND,0o600)

    def post(db,p,row,grant,app,batch,results,extra,**options):
        original(db,p,row,grant,app,batch,results,extra,**options)
        selection=row.data['latest']
        shots=[dict(at=at.isoformat(),jpeg=sha256(raw).hexdigest(),pts=pts,ordinal=ordinal,
                    p=v['smoke_probability'],s=v['secondary_score'],alarm=v['alarm'],
                    view=v.get('view_check'),stable=bool(v.get('view_stable')),
                    changed=bool(v.get('view_changed')),failed=bool(v.get('comparison_failed')),
                    **(dict(adjacent=v['adjacent']) if v.get('adjacent') else {}),
                    recovered=bool(v.get('compute_recovered')),category=v['category'])
               for (at,raw),(pts,ordinal),v in zip(batch,batch.media,results,strict=True)]
        entry=dict(channel=row.channel_id,frames=shots,selected=selection['at'],
                   signal=selection.get('signal'),duplicate=bool(selection.get('duplicate')),
                   receipt=row.data['receipt'],sequence=options['sequence'])
        raw=(json.dumps(entry,allow_nan=False)+'\n').encode()
        event.listen(db,'after_commit',lambda session:os.write(descriptor,raw),once=True)
    video._post=post
    try:
        yield
    finally:
        video._post=original
        os.close(descriptor)


@contextmanager
def _interrupt_once(workspace, folder):
    """Called only inside trace() after its disposable database checks."""
    if os.getenv('GA_TEST_FIRE_SINGLE_PASS_FAULT') != '1' or not os.getenv('GA_FIRE_SINGLE_PASS'):
        yield
        return
    import base64
    import threading
    import time
    from unittest.mock import patch
    from generic_agents import fire_inference_worker as resident

    guards = set(json.loads(os.environ['GA_TEST_FIRE_GUARDS']))
    lock = threading.Lock()
    original = resident._Child.request
    interrupted = False
    completed = 0
    with (folder/'recovery.jsonl').open('x') as log:
        def record(stage, packet, provider):
            print(json.dumps(dict(stage=stage, request=packet['id'], provider=provider,
                                  when=time.monotonic())), file=log, flush=True)

        def request(child, packet):
            nonlocal interrupted, completed
            conf = dict(child.key[1])
            provider = conf['GA_SMOKE_PROVIDER']
            if (child.key[0] != workspace or packet['context'].get('scope_id') != workspace
                    or conf.get('GA_SMOKE_RECOVERY_PROVIDER') != 'cpu_parallel'):
                raise ValueError('Unexpected test worker')
            with lock:
                if (not interrupted and completed >= 8 and provider == 'coreml'
                        and (not guards or any(sha256(base64.b64decode(data)).hexdigest() not in guards
                                               for _, data in packet['frames']))):
                    interrupted = True
                    child.process.kill()
                    child.process.wait(timeout=3)
                    record('interrupted', packet, provider)
            reply = original(child, packet)
            with lock:
                completed += 1
                record('completed', packet, provider)
            return reply

        with patch.object(resident._Child, 'request', request):
            yield


def run(workspace,folder):
    from generic_agents import industry_worker
    with trace(folder/'committed.jsonl'), _interrupt_once(workspace, folder):
        industry_worker.run(workspace)


if __name__=='__main__':
    if sys.argv[1:2]==['--workspace']:
        from generic_agents import industry_video_node
        with trace(Path(os.environ['GA_FIRE_TRACE_FILE'])):
            industry_video_node.main()
    else:
        run(sys.argv[1],Path(sys.argv[2]))
