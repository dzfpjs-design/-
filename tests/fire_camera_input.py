"""Verify pre-encoded camera inputs against the recorded H.264 decoder output."""
from fractions import Fraction
from hashlib import sha256
import json
from pathlib import Path
import sys

import av

from generic_agents.instance_live_video_runner import picture
from scripts.fire_wire_probe import checked, exposure, source


def verify(archive, directory, clips):
    report = json.loads(checked(archive/'measured-7f3ae3e35b5b.json',
        '3e225dbbaa3ae626061e8a76d1059619542541cf5913940ffce111d8cc184b1a'))
    manifest = json.loads(checked(archive/'compare-34fc79aedf08.json', report['plan']))
    result = []
    for i, clip in enumerate(clips):
        name = clip.name[4:9]
        key = name+'/relay'
        entry, original, clock = source(archive.parent/'FIRESENSE', name)
        records = json.loads(checked(archive/key/'result.json', manifest['inputs'][key]))
        assert original == clip and entry['sha256'] == records['key']
        camera = directory/f'stream-{i}.mkv'
        with av.open(str(camera)) as stream:
            for j, (frame, pts, saved) in enumerate(zip(stream.decode(video=0), clock,
                                                        records['rows'], strict=True)):
                if j == 0:
                    first = frame.pts
                exposure(j, frame.pts, first, frame.time_base, clock, Fraction(entry['time_base']))
                assert pts == saved['pts'] and j == saved['frame']
                assert sha256(picture(frame)).hexdigest() == saved['jpeg']
        result.append(dict(clip=clip.name, frames=len(clock), sha=sha256(camera.read_bytes()).hexdigest()))
    (directory/'verified.json').write_text(json.dumps(result))


if __name__ == '__main__':
    verify(Path(sys.argv[1]).resolve(), Path(sys.argv[2]), list(map(Path, sys.argv[3:])))
