"""Isolated, bounded RTSP decoder; receives URL on stdin, emits framed JPEGs."""
import io
import json
import os
import struct
import sys
import threading
import time


def main():
    request = json.loads(sys.stdin.buffer.readline(8192))
    def watch_parent():
        while os.getppid() == request['parent_pid']: time.sleep(.5)
        os._exit(70)
    threading.Thread(target=watch_parent, daemon=True).start()
    from importlib.metadata import version
    if version('av') != '16.1.0': raise ValueError('unexpected decoder')
    import av
    started = time.monotonic()
    previous = 0.
    interval = .25 if request.get('watch') is True and request.get('segmented') is True else .5
    options = {'rtsp_transport': 'tcp', 'allowed_media_types': 'video',
               'protocol_whitelist': 'rtsp,tcp', 'rw_timeout': '5000000'}
    if request.get('watch') is True:
        # A short H.264 sampling lease cannot afford several seconds of
        # default packet probing before the first usable keyframe.
        options.update(analyzeduration='500000', probesize='262144')
    with av.open(request['url'], format='rtsp', timeout=(5., 5.), options=options) as incoming:
        if not incoming.streams.video or incoming.streams.video[0].codec_context.name != 'h264':
            raise ValueError('unsupported codec')
        for ordinal,frame in enumerate(incoming.decode(incoming.streams.video[0]),1):
            clock = time.monotonic()
            if clock - started > 75: break
            if clock - previous < interval: continue
            if frame.width <= 0 or frame.height <= 0 or frame.width * frame.height > 16000000:
                raise ValueError('invalid dimensions')
            image = frame.to_image(); image.thumbnail((1280, 720))
            buffer = io.BytesIO(); image.save(buffer, format='JPEG', quality=72, optimize=False)
            data = buffer.getvalue()
            if not 0 < len(data) <= 1024 * 1024: raise ValueError('frame size')
            if request.get('media_clock') is True and request.get('segmented') is True:
                # Relative timestamps only. Invalid clocks must not cost an alarm.
                try:
                    pts=round(frame.pts*frame.time_base*1000000)
                    if not -(1<<63)<pts<1<<63:
                        pts=-(1<<63)
                except (ArithmeticError,TypeError,ValueError):
                    pts=-(1<<63)
                sys.stdout.buffer.write(struct.pack('>qI',pts,ordinal))
            sys.stdout.buffer.write(struct.pack('>I', len(data)) + data)
            sys.stdout.buffer.flush()
            previous = clock


if __name__ == '__main__': main()
