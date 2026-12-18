"""Pace real consecutive FIRESENSE packets through a reproducible sampling gap."""
from fractions import Fraction
from hashlib import sha256
from io import BytesIO
from pathlib import Path
import sys

import av


def pace(source, path, fingerprints):
    # The first and third frames are normally sampled. The middle frame has a
    # real threshold crossing. Only packet timing changes, never the coded image.
    with av.open(source) as feed, av.open(path, 'w') as out:
        track = out.add_stream_from_template(feed.streams.video[0])
        # The RTSP packetizer releases each access unit at the next boundary.
        # Run a short lead-in of the first keyframe to finish stream probing.
        pts = [0, 330, 470]
        coded = []
        for i, packet in enumerate(feed.demux(video=0)):
            if i < 445:
                continue
            if i > 447:
                break
            if i == 445:
                assert packet.is_keyframe
            coded.append(bytes(packet))
        for cycle in range(120):
            for j, raw in enumerate(coded):
                if cycle < 6 and j:
                    continue
                packet = av.Packet(raw)
                packet.is_keyframe = j == 0
                packet.stream = track
                packet.time_base = Fraction(1,1000)
                packet.pts = packet.dts = cycle*750+pts[j]
                packet.duration = 750 if cycle < 6 else [330,140,280][j]
                out.mux(packet)
    with av.open(path) as stream:
        from itertools import islice
        frames = list(islice(stream.decode(video=0), 6, 12))
        assert len(frames) == 6
        for i, frame in enumerate(frames):
            assert round(frame.time*1000) == 750*(6+i//3)+pts[i%3]
            image = frame.to_image()
            image.thumbnail((1280,720))
            buf = BytesIO()
            image.save(buf, format='JPEG', quality=72, optimize=False)
            assert sha256(buf.getvalue()).hexdigest() == fingerprints[i%3]


if __name__ == '__main__':
    pace(Path(sys.argv[1]), Path(sys.argv[2]), sys.argv[3:])
