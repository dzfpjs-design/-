"""The resident worker is isolated per workspace and never allows old batches to vote."""
import base64
from datetime import datetime, timedelta, timezone
from io import BytesIO
import os
import sys
from types import SimpleNamespace

import pytest
from PIL import Image

from generic_agents import fire_inference_worker as resident, fire_compute
from scripts.fire_compute_check import differences


def capture():
    data=BytesIO()
    Image.new('RGB',(512,288),'darkgreen').save(data,'JPEG')
    t=datetime(2026,1,2,tzinfo=timezone.utc)
    return [(t+timedelta(seconds=i*.5),data.getvalue()) for i in range(5)]


def packet():
    return dict(context={'threshold':.5},frames=[
        (t.isoformat(),base64.b64encode(raw).decode()) for t,raw in capture()])


def test_same_frame_overlap_keeps_primary_boxes_and_drains_failed_capture():
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier, Event

    detector = fire_compute._CoreMLDetector.__new__(fire_compute._CoreMLDetector)
    box = (.1,.1,.2,.2)
    image = object()
    sync = Barrier(2, timeout=3)
    raised, release = Event(), Event()

    def secondary(pixels):
        assert pixels is image
        sync.wait()
        if raised.wait(.1):
            assert release.wait(3)
        return .78, box

    def primary(pixels, *, threshold, hints):
        assert pixels is image and threshold == .5
        sync.wait()
        hints['other_primary'] = [box]
        return .94, box

    def fail(pixels, **kwargs):
        sync.wait()
        raised.set()
        raise ValueError('primary failed')

    detector.primary, detector.secondary = primary, secondary
    with ThreadPoolExecutor(2) as tasks, ThreadPoolExecutor(1) as caller:
        detector._features = tasks
        hints = {}
        assert detector._scores(image,threshold=.5,hints=hints) == (.94,box,.78,box)
        assert hints == {'other_primary':[box]}
        detector.primary = fail
        result = caller.submit(detector._scores,image)
        try:
            assert raised.wait(3)
            with pytest.raises(TimeoutError):
                result.result(timeout=.05)
        finally:
            release.set()
        with pytest.raises(ValueError,match='primary failed'):
            result.result(timeout=3)


def test_auxiliary_error_keeps_primary_and_forces_batch_recovery(monkeypatch):
    from concurrent.futures import ThreadPoolExecutor

    detector = fire_compute._CoreMLDetector.__new__(fire_compute._CoreMLDetector)
    detector.primary = lambda image, **kw: (.93, (.1,.2,.3,.4))

    def unavailable(image):
        raise RuntimeError('secondary failed')

    detector.secondary = unavailable
    with ThreadPoolExecutor(2) as tasks:
        detector._features = tasks
        score, box, secondary, second_box = detector._scores(object())
        assert (score,box,secondary,second_box) == (.93,(.1,.2,.3,.4),None,None)
        fast = Controlled(score)
        fast.analyze = lambda raw, **kw: dict(smoke_probability=score,secondary_score=secondary)
        monkeypatch.setattr(fire_compute,'load_detector',lambda name:Controlled(.92))
        instance,rows = resident._infer(fast,packet(),'coreml')
        assert instance is None and len(rows) == 5
        assert all(r['compute_recovered'] and r['smoke_probability']==.92 for r in rows)


class Controlled:
    def __init__(self, value):
        self.value=value
        self._history=['stale']
    def analyze(self,raw,**kw):
        self._history.append(kw['captured_at'])
        if self.value=='fault':
            raise RuntimeError()
        return dict(smoke_probability=self.value,secondary_score=.2,sequence=len(self._history))


@pytest.mark.parametrize('accelerated',[.500001,.499999,'fault'])
@pytest.mark.parametrize('recovery',['cpu','cpu_parallel'])
def test_reference_recheck_near_boundary_or_on_fault(monkeypatch,accelerated,recovery):
    fast,cpu=Controlled(accelerated),Controlled(.54)
    monkeypatch.setenv('GA_SMOKE_RECOVERY_PROVIDER',recovery)
    calls=[]
    monkeypatch.setattr(fire_compute,'load_detector',lambda name:calls.append(name) or cpu)
    for _ in range(2):
        detector,result=resident._infer(fast,packet(),'coreml')
        assert calls==[recovery if accelerated=='fault' else 'cpu']
        calls.clear()
        assert not fast._history and not cpu._history
        assert [r['sequence'] for r in result]==[1,2,3,4,5]
        assert all(r['smoke_probability']==.54 for r in result)
        assert (detector is None)==(accelerated=='fault')
        assert all(bool(r.get('compute_recovered'))==(accelerated=='fault') for r in result)
    with pytest.raises(RuntimeError):
        resident._infer(Controlled('fault'),packet(),'cpu')


def test_compare_decisions_pin_boxes_and_flags():
    before=dict(yolo11n=.500001,yolov8s=.1,category='weak',primary_or_review=True,
                issue=None,box=None,second_box=None,review_box=None)
    after=dict(smoke_probability=.499999,secondary_score=.1,category='weak',alarm=False,
               follow_up=True,box=None,secondary_box=None,follow_up_box=None)
    assert differences(before,after)[2]
    after.update(alarm=True,smoke_probability=.500001)
    assert differences(before,after)==(0,0,False)
    after['secondary_box']=[0,0,.1,.1]
    assert differences(before,after)[1]==1.
    with pytest.raises(ValueError):
        differences(before,{**after,'secondary_score':None})


def test_pipe_timeout_and_stale_reply_are_not_accepted(monkeypatch):
    import json
    def send(payload):
        raw=json.dumps(payload).encode()
        a,b=os.pipe()
        os.write(b,len(raw).to_bytes(4,'big')+raw)
        return a,b
    monkeypatch.setattr(resident,'_TIMEOUT',.15)
    req=dict(id='request',frames=[1])
    a,b=send(dict(id='old',rows=[{}]))
    with os.fdopen(a,'rb') as source,os.fdopen(b,'wb'):
        child=resident._Child.__new__(resident._Child)
        # Separate writes from reads as for a real subprocess.
        r,w=os.pipe()
        with os.fdopen(r,'rb'),os.fdopen(w,'wb') as target:
            child.process=SimpleNamespace(stdin=target,stdout=source)
            with pytest.raises(ValueError,match='Mismatched'):
                child.request(req)
            with pytest.raises(TimeoutError):
                child.request(req)


def test_pool_bounds_and_binary_identity(monkeypatch,tmp_path):
    model=tmp_path/'model'
    model.write_bytes(b'one')
    cfg={k:str(model) for k in ('GA_SMOKE_PRIMARY_ONNX','GA_SMOKE_SECONDARY_ONNX')}
    args=('one',sys.executable,cfg)
    first=resident._identity(*args)
    model.write_bytes(b'replaced')
    assert first!=resident._identity(*args)
    assert resident._identity(*args)!=resident._identity('two',*args[1:])
    with pytest.raises(ValueError):
        resident.analyze(sys.executable,cfg,capture()*2,{'scope_id':'one'})


@pytest.mark.skipif(os.environ.get('GA_VERIFY_RESIDENT')!='1',reason='requires local pinned vision runtime')
def test_real_worker_reuse_isolation_crash_and_recovery():
    from generic_agents.industry_video_inference import runtime, infer
    python,_,config=runtime()
    pins=[config['GA_SMOKE_'+k+'_SHA256'] for k in ('PRIMARY','SECONDARY')]
    sample=capture()
    info=dict(scope_id='alpha',source_id='cam',view_id='watch',threshold=.5)
    resident.close_workers()
    try:
        result=infer(sample,info,pins)
        assert all(r['secondary_score'] is not None and not r.get('compute_recovered') for r in result)
        assert result[0]['observation_issue']!='stale'
        pid=resident._pool[0].process.pid
        assert infer(sample,info,pins)==result
        assert len(resident._pool)==1 and resident._pool[0].process.pid==pid
        assert infer(sample,dict(info,scope_id='beta'),pins)==result
        assert len(resident._pool)==2
        prior=resident._pool[0].process
        prior.kill()
        prior.wait(timeout=3)
        assert infer(sample,info,pins)==result
        assert len(resident._pool)==2 and all(w.process.pid!=pid for w in resident._pool)
        with pytest.raises(ValueError,match='model changed'):
            infer(sample,info,pins[::-1])
        with pytest.raises((EOFError,BrokenPipeError)):
            infer([(sample[0][0],b'not a JPEG')],info,pins)
        fallback = infer(sample,info,pins)
        if config['GA_SMOKE_PROVIDER']=='coreml':
            assert all(r['compute_recovered'] for r in fallback)
        assert [r['alarm'] for r in fallback]==[r['alarm'] for r in result]
    finally:
        resident.close_workers()


@pytest.mark.parametrize('fallback',['cpu','cpu_parallel'])
def test_native_failure_checks_permission_and_cools_down_only_one_scope(monkeypatch,fallback):
    def identity(scope, python, config):
        return scope,config['GA_SMOKE_PROVIDER'],python,()
    monkeypatch.setattr(resident,'_identity',identity)
    seen=[]
    def call(key, python, config, packet):
        seen.append(key[:2])
        if key[1]=='coreml':
            raise BrokenPipeError()
        return [{} for _ in packet['frames']]
    monkeypatch.setattr(resident,'_execute',call)
    monkeypatch.setattr(resident,'_cooldowns',{})
    pins={'GA_SMOKE_PROVIDER':'coreml'}
    if fallback!='cpu':
        pins['GA_SMOKE_RECOVERY_PROVIDER']=fallback
    def invoke(scope,check):
        return resident.analyze('python',pins,capture(),{'scope_id':scope},check)
    def deny():
        raise PermissionError()
    with pytest.raises(PermissionError):
        invoke('one',deny)
    assert seen==[('one','coreml')]
    rows=invoke('two',lambda:seen.append('allowed'))
    assert all(r['compute_recovered'] for r in rows)
    assert seen[1:]==[('two','coreml'),'allowed',('two',fallback)]
    invoke('one',None)
    assert seen[-1]==('one',fallback)
    for key in resident._cooldowns:
        resident._cooldowns[key]=0
    with pytest.raises(BrokenPipeError):
        invoke('one',None)
    assert seen[-1]==('one','coreml')


def test_timeout_changes_next_cycle_without_replaying_old_capture(monkeypatch):
    monkeypatch.setattr(resident,'_identity',lambda *a:('cam','model','python',()))
    monkeypatch.setattr(resident,'_cooldowns',{})
    seen=[]
    def call(key, python, config, packet):
        seen.append(config['GA_SMOKE_PROVIDER'])
        if len(seen)==1:
            raise TimeoutError()
        return [{} for _ in packet['frames']]
    monkeypatch.setattr(resident,'_execute',call)
    # Simulate a fully consumed deadline.
    monkeypatch.setattr(resident,'_TIMEOUT',0.)
    args=('python',{'GA_SMOKE_PROVIDER':'coreml'},capture(),{'scope_id':'cam'},lambda:None)
    with pytest.raises(TimeoutError):
        resident.analyze(*args)
    assert seen==['coreml']
    assert resident.analyze(*args)[0]['compute_recovered']
    assert seen==['coreml','cpu']


def test_one_shot_worker_waits_for_camera_and_reports_overrun(monkeypatch):
    from generic_agents import industry_worker as jobs, industry_video_worker as cameras
    from generic_agents import worker, workspace_observation_intake as intake
    seen=[]
    monkeypatch.setattr(worker, 'process_once', lambda **kw:False)
    monkeypatch.setattr(jobs, 'process_workspace', lambda w:0)
    monkeypatch.setattr(intake, 'workspace', lambda w:w)
    for name in ('reconcile_daily','deliver_pending'):
        monkeypatch.setattr(intake, name, lambda w:None)
    active=False
    thread=SimpleNamespace(join=lambda t:seen.append(t),is_alive=lambda:active)
    def start(w, *, once):
        seen.append((w,once))
        return (thread,)
    monkeypatch.setattr(cameras,'kick',start)
    jobs.run('demo',once=True)
    # Read stops at 60 s. The one-shot command must also wait for authorized
    # inference and persistence, bounded by the receipt's 30 s commit grace.
    from generic_agents.industry_video import STANDARD_SECONDS
    assert STANDARD_SECONDS==60
    assert seen[0]==('demo',True) and STANDARD_SECONDS<seen[1]<=STANDARD_SECONDS+30
    active=True
    with pytest.raises(TimeoutError):
        jobs.run('demo',once=True)
    seen.clear()
    jobs.cycle('demo')
    assert seen==[('demo',False)]


def test_reference_recheck_on_extra_position_in_either_direction(monkeypatch):
    fast, cpu = Controlled(.91), Controlled(.92)
    analyze = fast.analyze
    monkeypatch.setattr(fast, 'analyze', lambda *a,**kw: dict(analyze(*a,**kw), _check_regions=True))
    monkeypatch.setattr(fire_compute, 'load_detector', lambda name: cpu if name == 'cpu' else fast)
    for provider, detector, probability in [('coreml', fast, .92), ('cpu', fast, .91)]:
        _, rows = resident._infer(detector, packet(), provider)
        assert all(r['smoke_probability'] == probability and '_check_regions' not in r for r in rows)
        assert not fast._history and not cpu._history


@pytest.mark.skipif(os.getenv('GA_VERIFY_RESIDENT') != '1', reason='Needs installed smoke detector')
def test_startup_prepares_every_slot_without_creating_camera_history():
    from generic_agents.industry_video_inference import runtime, infer
    python, _, config = runtime()
    pins = [config['GA_SMOKE_'+k+'_SHA256'] for k in ('PRIMARY', 'SECONDARY')]
    sample = capture()
    info = dict(scope_id='startup', source_id='cam', view_id='watch', threshold=.5)
    resident.close_workers()
    try:
        resident.prepare_readers(info['scope_id'], python, config)
        ready = {w.process.pid for w in resident._pool if not w.busy and w.process.poll() is None}
        assert len(ready) == resident._MAX_CHILDREN
        first = infer(sample, info, pins)
        assert {w.process.pid for w in resident._pool} == ready
        resident.close_workers()
        assert infer(sample, info, pins) == first
    finally:
        resident.close_workers()


def test_prepare_failure_releases_every_model_and_never_retries_changed_files(monkeypatch):
    checked, closed = [], []
    def checkout(*args):
        def request(packet):
            assert packet['frames'] == [] and packet['prepare'] is True and 'context' not in packet
            return []
        item = SimpleNamespace(request=request)
        checked.append(item)
        return item

    stamps = iter([('site', 1), ('site', 2)])
    monkeypatch.setattr(resident, '_identity', lambda *args: next(stamps))
    monkeypatch.setattr(resident, '_checkout', checkout)
    monkeypatch.setattr(resident, '_release', lambda c, ready: closed.append((c, ready)))
    with pytest.raises(ValueError, match='changed'):
        resident.prepare_readers('site', None, {'GA_SMOKE_PROVIDER':'coreml'})
    assert len(checked) == resident._MAX_CHILDREN
    assert closed == [(c, False) for c in checked]


@pytest.mark.parametrize('fallback',['cpu','cpu_parallel'])
def test_prepare_accelerator_failure_keeps_cpu_recovery_scoped(monkeypatch,fallback):
    attempts, cooling = [], []
    def identify(scope, python, config):
        return (scope, config['GA_SMOKE_PROVIDER'], python, 'files')

    def prepare(key, python, config):
        attempts.append(key[:2])
        if key[1] == 'coreml':
            raise EOFError()

    monkeypatch.setattr(resident, '_identity', identify)
    monkeypatch.setattr(resident, '_prepare', prepare)
    monkeypatch.setattr(resident, '_cool_down', lambda k: cooling.append(k[:2]))
    config = {'GA_SMOKE_PROVIDER':'coreml'}
    if fallback!='cpu':
        config['GA_SMOKE_RECOVERY_PROVIDER']=fallback
    resident.prepare_readers('forest', None, config)
    assert attempts == [('forest', 'coreml'), ('forest', fallback)]
    assert cooling == [('forest', 'coreml')]


def test_recovery_selection_respects_owner_configuration(monkeypatch,tmp_path):
    import json
    from pathlib import Path
    from generic_agents import config, industry_video_inference as video
    values = {'GA_SMOKE_PYTHON':sys.executable, 'GA_SMOKE_PROVIDER':'coreml',
              'GA_SPECIALIST_PYTHON':sys.executable, 'storage':str(tmp_path.resolve()),
              **{k:sys.executable for k in video._MODELS},
              **{k:str(i)*64 for i,k in enumerate(video._PINS)}}
    monkeypatch.setattr(config,'settings',lambda:SimpleNamespace(
        storage_dir=tmp_path,specialist_python=Path(sys.executable)))
    for key,val in values.items():
        monkeypatch.setenv(key,val)
    option = 'GA_SMOKE_RECOVERY_PROVIDER'
    monkeypatch.delenv(option, raising=False)
    assert resident.recovery_provider(video.runtime()[2])=='cpu'
    monkeypatch.setenv(option,'cpu_parallel')
    assert video.runtime()[2][option]=='cpu_parallel'
    for bad in ('','coreml','gpu','CPU'):
        monkeypatch.setenv(option,bad)
        with pytest.raises(ValueError,match='recovery'):
            video.runtime()
    for key in values:
        monkeypatch.delenv(key)
    monkeypatch.setattr(Path,'home',lambda:tmp_path)
    file = tmp_path/'.config'/'generic-agents'/'smoke-runtime.json'
    file.parent.mkdir(parents=True)
    file.write_text(json.dumps({**values,option:'cpu_parallel'}))
    file.chmod(0o600)
    assert video.runtime()[2][option]=='cpu_parallel'
    file.write_text(json.dumps(values))
    assert resident.recovery_provider(video.runtime()[2])=='cpu'


@pytest.mark.skipif(os.getenv('GA_VERIFY_RESIDENT')!='1' or not os.getenv('GA_FIRE_TEMPORAL')
                    or os.getenv('GA_SMOKE_PROVIDER')!='coreml', reason='Requires local Core ML and pinned imagery')
def test_positive_photo_survives_real_process_exit(monkeypatch):
    import json
    from pathlib import Path
    from generic_agents.industry_video_inference import runtime, infer
    from scripts.fire_alert_video import checked
    from tests.test_fire_interval_wire import LEDGER
    root = Path(os.environ['GA_FIRE_TEMPORAL'])/'网关逐帧复核/pos03/relay'
    rows = json.loads(checked(root/'result.json',LEDGER))['rows'][154:159]
    batch = [(stamp,checked(root/f"{r['frame']:06d}.jpg",r['jpeg']))
             for (stamp,_),r in zip(capture(),rows,strict=True)]
    monkeypatch.setenv('GA_SMOKE_RECOVERY_PROVIDER','cpu_parallel')
    _,_,cfg = runtime()
    pins = [cfg['GA_SMOKE_'+k+'_SHA256'] for k in ('PRIMARY','SECONDARY')]
    info = dict(scope_id='isolated',source_id='cam',view_id='view',threshold=.5)
    resident.close_workers()
    try:
        first = infer(batch,info,pins)
        assert first[3]['alarm'] and not any(r.get('compute_recovered') for r in first)
        original = resident._Child.request
        attempts = []

        def crash(child,packet):
            attempts.append((packet['id'],dict(child.key[1])['GA_SMOKE_PROVIDER']))
            if len(attempts)==1:
                child.process.kill()
                child.process.wait(timeout=3)
            return original(child,packet)

        monkeypatch.setattr(resident._Child,'request',crash)
        approvals = []
        second = infer(batch,info,pins,lambda:approvals.append(True))
        assert approvals==[True] and attempts==[(attempts[0][0],p) for p in ('coreml','cpu_parallel')]
        assert all(r.get('compute_recovered') for r in second)
        assert [r['alarm'] for r in first]==[r['alarm'] for r in second]
    finally:
        resident.close_workers()
