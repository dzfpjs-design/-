"""Additional video readers for one trusted deployment. No business scheduler."""
import argparse
import hashlib
import ipaddress
import os
from pathlib import Path
import secrets
import signal
import stat
import subprocess
import sys
import tempfile
import threading
import time
from urllib.parse import urlsplit

from sqlalchemy import select
from sqlalchemy.orm import Session

from .config import settings
from .contracts import digest
from .db import engine
from .industry_video import IndustryVideoWatch as Watch
from .industry_video_inference import runtime, _MODELS, _PINS
from .industry_video_worker import kick
from .media import origin
from . import media_monitor
from .models import MediaChannel, MediaGateway, Workspace, uid
from .video_reader_lease import lifetime, live_readers
from .workspace_observation_intake import workspace


class Unavailable(Exception):
    """Operator-safe startup or runtime condition."""


def _boot():
    if sys.platform == 'darwin':
        return subprocess.check_output(['/usr/sbin/sysctl','-n','kern.bootsessionuuid'], timeout=3).strip().decode()
    if sys.platform == 'linux':
        return Path('/proc/sys/kernel/random/boot_id').read_text().strip()
    raise Unavailable('本机网关需要可识别本次启动的主机。')


def _origins(local):
    allowed = {'api':set(), 'rtsp':set()}
    for item in settings().media_allowed_origins.split(','):
        value = item.strip().rstrip('/')
        if not value:
            continue
        kind = 'rtsp' if value.startswith('rtsp://') else 'api'
        origin(value, kind)
        ip = ipaddress.ip_address(urlsplit(value).hostname)
        if not local and (getattr(ip, 'ipv4_mapped', None) or ip).is_loopback:
            continue
        allowed[kind].add(value)
    if not all(allowed.values()):
        raise Unavailable('请配置本节点可用的视频网关和取流地址。跨主机值守不能使用回环地址。')
    return allowed


def _nonce(directory, prepare=False):
    if prepare:
        directory.mkdir(mode=0o700, exist_ok=True)
    if directory.is_symlink() or not directory.is_dir():
        raise Unavailable('工作区证据目录不可用。')
    marker = directory/'.video-store'
    if prepare and not marker.exists():
        with tempfile.NamedTemporaryFile(dir=directory) as pending:
            pending.write(secrets.token_bytes(32))
            pending.flush()
            os.fsync(pending.fileno())
            try:
                os.link(pending.name, marker)
            except FileExistsError:
                pass
    with os.fdopen(os.open(marker, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), 'rb') as f:
        info = os.fstat(f.fileno())
        data = f.read(33)
    if not stat.S_ISREG(info.st_mode) or info.st_mode & 0o077 or len(data) != 32:
        raise Unavailable('请核对工作区证据目录标识及权限。')
    return hashlib.sha256(data).hexdigest()


def _stamp(path):
    s = path.stat()
    return s.st_dev, s.st_ino, s.st_mtime_ns, s.st_ctime_ns, s.st_size


def _pin(path):
    before = _stamp(path)
    with path.open('rb') as f:
        actual = hashlib.file_digest(f, 'sha256').hexdigest()
    if before != _stamp(path):
        raise Unavailable('请在模型文件更新完成后再启动。')
    return before, actual


def _compatible_time(db):
    before = time.time()
    stamp = media_monitor.clock(db).timestamp()
    if not before-1 <= stamp <= time.time()+1:
        raise Unavailable('请先同步视频节点和数据库时钟。')


class Reader:
    def __init__(self, scope, local, volume=None):
        self.scope = workspace(scope)
        self.identity = uid()
        self.lock = None
        self.stopping = threading.Event()
        self.allowed = _origins(local)
        with Session(engine()) as db:
            tenant = db.get(Workspace,self.scope)
            if not tenant:
                raise Unavailable('工作区不存在。')
            created = tenant.created_at.timestamp()
            _compatible_time(db)
        config = runtime()[2]
        self.pins = [config[k] for k in _PINS]
        self.files = {}
        for key,expected in zip(_MODELS,self.pins):
            path = Path(config[key])
            stamp, actual = _pin(path)
            if actual != expected:
                raise Unavailable('识别模型与已配置的版本不一致。')
            self.files[path] = stamp
        self.directory = settings().storage_dir/self.scope
        self.nonce = _nonce(self.directory, prepare=volume is None)
        code = [(p.name,hashlib.sha256(p.read_bytes()).hexdigest())
                for p in sorted(Path(__file__).parent.glob('*.py'))]
        self.volume = digest([self.scope,created,self.nonce,self.pins,code,_boot() if local else None])
        if volume is not None and not secrets.compare_digest(volume,self.volume):
            raise Unavailable('请核对工作区、共享目录、节点版本及本机模式。')
        # Confirm that this account can create and sync evidence on this mount.
        with tempfile.NamedTemporaryFile(dir=self.directory) as probe:
            probe.write(secrets.token_bytes(32))
            probe.flush()
            os.fsync(probe.fileno())

    def check(self, db, scope):
        if self.lock not in live_readers(db):
            raise Unavailable('视频节点的数据库连接已中断。')
        if (scope != self.scope or _nonce(self.directory) != self.nonce or
                any(_stamp(path) != stamp for path,stamp in self.files.items())):
            raise Unavailable('值守节点的工作区、证据目录或识别模型已变更。')
        _compatible_time(db)

    def filter(self, db, scope, ready):
        self.check(db,scope)
        channels = select(MediaChannel.id).join(MediaGateway,MediaChannel.gateway_id==MediaGateway.id).where(
            MediaChannel.workspace_id==scope, MediaGateway.workspace_id==scope, MediaGateway.status=='ready',
            MediaChannel.status.in_(('confirmed','validated')),
            MediaGateway.data['api_origin'].as_string().in_(self.allowed['api']),
            MediaGateway.data['rtsp_origin'].as_string().in_(self.allowed['rtsp']))
        return ready.where(Watch.channel_id.in_(channels),
                           Watch.data['models'][0].as_string()==self.pins[0],
                           Watch.data['models'][1].as_string()==self.pins[1])

    def guard(self, db, row, gateway):
        self.check(db,row.workspace_id)
        if (row.data.get('reader_lock') != self.lock or row.data['models'] != self.pins or
                gateway.workspace_id != self.scope or
                any(gateway.data.get(k+'_origin') not in origins for k,origins in self.allowed.items())):
            raise Unavailable('值守节点与当前视频来源不匹配。')


def run(reader, once):
    from .fire_inference_worker import prepare_readers
    # Loading the ingestion routes on the first picture holds camera locks
    # while Python imports the web application. Do it before accepting jobs.
    from .api import ingest_observation_record  # noqa: F401
    stopping = reader.stopping
    for sig in (signal.SIGINT,signal.SIGTERM):
        signal.signal(sig, lambda *_: stopping.set())
    active = set()
    python, _, config = runtime()
    if [config[k] for k in _PINS] != reader.pins:
        raise Unavailable('识别模型已变更，请重新启动值守节点。')
    prepare_readers(reader.scope, python, config)
    if stopping.is_set():
        return
    with Session(engine()) as db:
        reader.check(db, reader.scope)
    print('ready',reader.identity,flush=True)
    try:
        while not stopping.is_set():
            active = {t for t in active if t.is_alive()}
            active.update(kick(reader.scope,once=once,node=reader))
            if once:
                break
            stopping.wait(.5)
    finally:
        stopping.set()
        for thread in active:
            thread.join()


def main():
    parser = argparse.ArgumentParser(description='运行指定工作区的视频值守节点')
    parser.add_argument('--workspace', required=True)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument('--volume')
    mode.add_argument('--prepare',action='store_true')
    parser.add_argument('--local',action='store_true',help='只在与主服务同一主机上启用回环网关')
    parser.add_argument('--once',action='store_true')
    args = parser.parse_args()
    try:
        reader = Reader(args.workspace,args.local,args.volume)
        if args.prepare:
            print(reader.volume)
        else:
            with lifetime() as reader.lock:
                run(reader,args.once)
    except Unavailable as exc:
        parser.exit(1,str(exc)+'\n')
    except Exception as exc:
        parser.exit(1,'值守节点不可用，请检查数据库、共享目录及本机配置。('+type(exc).__name__+')\n')


if __name__ == '__main__':
    main()
