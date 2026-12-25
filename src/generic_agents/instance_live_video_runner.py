"""Isolated, bounded RTSP decoder; receives URL on stdin, emits framed JPEGs."""
import io
import json
from collections import deque
import math
import signal
import os
import struct
import sys
import threading
import time


def media_time(frame):
    try:
        pts = round(frame.pts*frame.time_base*1000000)
        if -(1<<63) < pts < 1<<63:
            return pts
    except (ArithmeticError, TypeError, ValueError):
        pass
    return -(1<<63)


def _angle(frame):
    # PyAV reports counterclockwise degrees from the frame display matrix.
    # Unknown transforms cannot establish continuity with a neighbouring image.
    try:
        angle = getattr(frame, 'rotation', 0)
    except (ValueError, ArithmeticError, TypeError):
        return None
    return angle % 360 if type(angle) is int and angle % 90 == 0 else None


def _geometry(frame):
    angle = _angle(frame)
    if angle is None:
        return None
    shape = (frame.width, frame.height)
    return (*shape, angle) if angle else shape


def picture(frame, *, quality=72, retain=None):
    if type(quality) is not int or quality not in (72, 90):
        raise ValueError('invalid picture quality')
    if frame.width <= 0 or frame.height <= 0 or frame.width * frame.height > 16000000:
        raise ValueError('invalid dimensions')
    image = frame.to_image()
    angle = _angle(frame)
    if angle:
        # Apply the lossless right-angle transpose before the thumbnail bounds.
        # Keep the original pixels for other angles, including unknown metadata.
        from PIL import Image
        image = image.transpose({90: Image.Transpose.ROTATE_90, 180: Image.Transpose.ROTATE_180,
                                 270: Image.Transpose.ROTATE_270}[angle])
    image.thumbnail((1280, 720))
    buffer = io.BytesIO()
    image.save(buffer, format='JPEG', quality=quality, optimize=False)
    data = buffer.getvalue()
    if not 0 < len(data) <= 1024 * 1024:
        raise ValueError('frame size')
    if retain is not None:
        retain(data, image)
    return data


def encoded(frame, detail):
    if not detail:
        return picture(frame), 0
    if __package__:
        from .fire_video_quality import HIGH, FALLBACK
    else:
        from fire_video_quality import HIGH, FALLBACK
    try:
        return picture(frame, quality=90), HIGH
    except (OSError, ValueError, OverflowError):
        # The optional encoder cannot take away a usable standard frame.
        return picture(frame), FALLBACK


def preceding(skipped, current, clock, last, pts, through, *, opening=False, detail=None):
    if not skipped or through is None or clock-last > 2:
        return None
    frame, tick, epoch = skipped
    prior = media_time(frame)
    # The head may also be one of the last three skipped exposures.
    distance = min(prior-through, pts-prior) if opening else pts-prior
    if (through == -(1<<63) or not through < prior < pts or distance > 250000
            or pts-through > 2000000 or not last < tick < clock
            or not (shape := _geometry(frame)) or shape != _geometry(current)):
        return None
    try:
        if detail is None:
            return prior, epoch, picture(frame)
        return prior, epoch, *encoded(frame, detail)
    except Exception:
        # Optional JPEG failures must not cost the scheduled frame.
        return None


def consecutive(prior, frame):
    pts = media_time(frame)
    shape = _geometry(frame)
    if not shape:
        return None, False
    valid = (prior is not None and prior[0] != -(1<<63)
             and prior[0] < pts <= prior[0]+2_000_000
             and prior[1:] == shape)
    return (pts, *shape), valid


def guard_reader(request):
    if 'connection_fd' in request or 'stop_before' in request:
        if __package__:
            from .fire_connection_guard import protect
        else:
            from fire_connection_guard import protect
        return protect(request)
    deadline = None
    if request.get('watch') is True:
        deadline = request['deadline']
        remaining = deadline-time.monotonic()
        if not math.isfinite(remaining) or not 0 < remaining <= 60:
            raise TimeoutError('expired read')
        # This timer belongs to the decoder itself, even when the service is
        # suspended, the network blocks or the output pipe is full.
        if hasattr(signal,'setitimer'):
            signal.signal(signal.SIGALRM, signal.SIG_DFL)
            signal.setitimer(signal.ITIMER_REAL, remaining)

    def watch_parent():
        while os.getppid() == request['parent_pid']:
            delay = min(.5, deadline-time.monotonic()) if deadline else .5
            if delay <= 0:
                break
            time.sleep(delay)
        os._exit(70)
    threading.Thread(target=watch_parent, daemon=True).start()


def main():
    request = json.loads(sys.stdin.buffer.readline(8192))
    guard_reader(request)
    from importlib.metadata import version
    if version('av') != '16.1.0': raise ValueError('unexpected decoder')
    import av
    started = time.monotonic()
    previous = 0.
    through = opening = None
    previous_frame = None
    unbroken = False
    clocked = request.get('media_clock') is True and request.get('segmented') is True
    adjacent = clocked and request.get('watch') is True and request.get('adjacent') is True
    extended = adjacent and request.get('interval_review') is True
    mode = request.get('picture_mode') if clocked and request.get('watch') is True else None
    window = originals = None
    if mode == 'same':
        if __package__:
            from .fire_frame_detail import start_child, key
        else:
            from fire_frame_detail import start_child, key
        originals = start_child(request['picture_fd'], request['deadline'])
    if mode == 'adaptive':
        if __package__:
            from .fire_video_quality import Window
        else:
            from fire_video_quality import Window
        window = Window(sys.stdin.fileno(), request['deadline'])
    skipped = deque(maxlen=3 if extended else 1)
    interval = .25 if request.get('watch') is True and request.get('segmented') is True else .5
    options = {'rtsp_transport': 'tcp', 'allowed_media_types': 'video',
               'protocol_whitelist': 'rtsp,tcp', 'rw_timeout': '5000000'}
    if request.get('watch') is True:
        # A short H.264 sampling lease cannot afford several seconds of
        # default packet probing before the first usable keyframe.
        if mode == 'same' or 'connection_fd' in request:
            # Buffered startup bursts on a slow feed can skip a whole weak plume
            # before the 250 ms sampler opens again, and bias measured cadence.
            options.update(analyzeduration='120000', probesize='32768')
        else:
            options.update(analyzeduration='500000', probesize='262144')
    with av.open(request['url'], format='rtsp', timeout=(5., 5.), options=options) as incoming:
        if not incoming.streams.video or incoming.streams.video[0].codec_context.name != 'h264':
            raise ValueError('unsupported codec')
        for ordinal,frame in enumerate(incoming.decode(incoming.streams.video[0]),1):
            clock = time.monotonic()
            if 'connection_fd' in request:
                if clock >= request['deadline']: break
            elif clock - started > 75:
                break
            if adjacent or window or originals:
                previous_frame, valid = consecutive(previous_frame, frame)
                if not valid and originals:
                    originals.reset()
                if adjacent:
                    unbroken = unbroken and valid
            detail = window.active(clock, valid) if window else mode == 'high'
            if clock - previous < interval:
                if adjacent and unbroken:
                    record = ordinal, (frame, clock, round(clock*1_000_000)), detail
                    skipped.append(record)
                    # Preserve just the first skipped exposure as well as the
                    # three most recent. A plume can start well after login.
                    if extended and opening is None:
                        opening = record
                continue
            if originals:
                def retain(data, image, tick=clock, idx=ordinal, stamp=media_time(frame)):
                    originals.put(tick, key(stamp, idx, data), image)
                data, flag = picture(frame, retain=retain), 0
            else:
                data, flag = encoded(frame, detail)
            if clocked:
                pts = media_time(frame)
                if adjacent:
                    if unbroken and skipped:
                        items = list(skipped)
                        if opening and opening[0]<items[0][0]:
                            items.insert(0,opening)
                        for number,record,prior_detail in items:
                            item = preceding(record,frame,clock,previous,pts,through,
                                             opening=bool(opening and number==opening[0]),
                                             detail=prior_detail)
                            if item:
                                prior, epoch, raw, prior_flag = item
                                # The parent maps this monotonic tick to database time.
                                sys.stdout.buffer.write(struct.pack('>qIqI',prior,number | (1<<31),
                                                                    epoch,len(raw) | prior_flag) + raw)
                    through, opening = pts, None
                    skipped.clear()
                    unbroken = pts != -(1<<63)
                if request.get('decode_clock') is True:
                    # The time of local decode, before JPEG compression or a
                    # blocked pipe. This is not the camera's wall clock.
                    if ordinal >= 1 << 30:
                        raise ValueError('Too many camera packets')
                    sys.stdout.buffer.write(struct.pack('>qIq',pts,ordinal | (1<<30),
                                                        round(clock*1_000_000)))
                else:
                    sys.stdout.buffer.write(struct.pack('>qI',pts,ordinal))
            sys.stdout.buffer.write(struct.pack('>I', len(data) | flag) + data)
            sys.stdout.buffer.flush()
            previous = clock


if __name__ == '__main__': main()
