"""A local, one-way deadline pipe for one authorized RTSP read. Standard library only."""
from contextlib import contextmanager
import math
import os
import select
import signal
import stat
import struct
import threading
import time


_LIMIT = 900
_SLICE = 12
_TICK = struct.Struct('!d')


def _check(hard, stop, prior=None):
    now = time.monotonic()
    if (any(type(n) not in (int, float) or not math.isfinite(n) for n in (hard, stop))
            or not now < stop <= min(hard, now+_SLICE) or hard > now+_LIMIT
            or (prior is not None and not now < prior <= stop)):
        raise TimeoutError('Invalid camera read deadline')


class _Pulse:
    def __init__(self, hard, connection, writer):
        self.hard, self.connection, self.writer = hard, connection, writer
        self.until = connection.deadline
        _check(hard, self.until)

    def refresh(self):
        # The DB transaction can block. Check the original cut-off again
        # after commit so a late reply cannot restart an expired read.
        _check(self.hard, self.until)
        stop = self.connection.refresh()
        _check(self.hard, stop, self.until)
        if stop == self.until:
            return
        if os.write(self.writer, _TICK.pack(stop)) != _TICK.size:
            raise OSError('Incomplete camera deadline')
        self.until = stop

    def watch(self, stopped, close):
        # Independent of the authorization thread and decoder. Only forward
        # extensions are possible, so waking at the old deadline is safe.
        while not stopped.wait(max(0, self.until-time.monotonic())):
            if time.monotonic() >= self.until:
                close()
                return


@contextmanager
def heartbeat(connection, hard):
    if connection is None:
        yield None, None
        return
    reader, writer = os.pipe()
    with os.fdopen(reader, 'rb', buffering=0) as pipe, os.fdopen(writer, 'wb', buffering=0) as out:
        os.set_blocking(out.fileno(), False)
        yield pipe, _Pulse(hard, connection, out.fileno())


def protect(request):
    """Arm the decoder before loading PyAV or opening any network socket."""
    fd, hard, stop = request['connection_fd'], request['deadline'], request['stop_before']
    parent = request['parent_pid']
    if (not hasattr(signal, 'setitimer') or type(fd) is not int or fd <= 2
            or not stat.S_ISFIFO(os.fstat(fd).st_mode)
            or type(parent) is not int or parent <= 1 or os.getppid() != parent
            or request.get('watch') is not True or request.get('segmented') is not True
            or request.get('media_clock') is not True or 'picture_mode' in request or 'picture_fd' in request):
        raise ValueError('Invalid camera deadline pipe')

    def arm(until, prior=None):
        _check(hard, until, prior)
        now = time.monotonic()
        if now >= until or (prior is not None and now >= prior):
            raise TimeoutError('Expired camera read')
        signal.setitimer(signal.ITIMER_REAL, until-now)

    def monitor(until):
        try:
            while os.getppid() == parent:
                remaining = until-time.monotonic()
                if remaining <= 0:
                    break
                if select.select([fd], [], [], min(.5, remaining))[0]:
                    # Each write is shorter than PIPE_BUF. EOF, a partial
                    # record or any invalid extension must stop the decoder.
                    tick, = _TICK.unpack(os.read(fd, _TICK.size))
                    if tick <= until:
                        break
                    arm(tick, until)
                    until = tick
        finally:
            os._exit(70)

    signal.signal(signal.SIGALRM, signal.SIG_DFL)
    arm(stop)
    threading.Thread(target=monitor, args=(stop,), daemon=True).start()
