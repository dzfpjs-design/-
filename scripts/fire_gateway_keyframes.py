"""Round-trip each opened still as one independent H.264 keyframe. Not a camera clock."""
from fractions import Fraction
from io import BytesIO
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile

from scripts.fire_bench import _read, checksum
from scripts.fire_gateway_detail import PROFILES, inspect, render, selection
from scripts.fire_prior_cues import checked, require

OPTIONS = dict(crf='23', preset='veryfast', tune='zerolatency', g='1', bf='0', threads='2')


def keyframe(source):
    import av
    require(0 < source.width*source.height <= 16_000_000 and not (source.width%2 or source.height%2))
    encoder = av.CodecContext.create('libx264', 'w')
    encoder.width, encoder.height = source.size
    encoder.pix_fmt = 'yuv420p'
    encoder.time_base, encoder.framerate = Fraction(1, 25), Fraction(25, 1)
    encoder.options = OPTIONS.copy()
    frame = av.VideoFrame.from_image(source).reformat(format='yuv420p')
    frame.pts = 0
    packet, = encoder.encode(frame)
    require(not encoder.options and packet.is_keyframe and not encoder.encode(None))
    decoder = av.CodecContext.create('h264', 'r')
    decoder.thread_count = 1
    decoded, = decoder.decode(packet)
    require(not decoder.decode(None) and decoded.key_frame
            and (decoded.width, decoded.height) == source.size and not decoded.is_corrupt)
    return decoded, checksum(bytes(packet))


def decode(folder):
    import av
    import PIL
    from PIL import Image
    from generic_agents.instance_live_video_runner import picture
    require(av.__version__ == '16.1.0')
    info = dict(av=av.__version__, codec=av.library_versions['libavcodec'], pillow=PIL.__version__)
    result = []
    for i, key in enumerate(json.load(sys.stdin)):
        raw = (folder/f'{i}.src').read_bytes()
        require(checksum(raw) == key)
        with Image.open(BytesIO(raw)) as image:
            require(0 < image.width*image.height <= 16_000_000)
            frame, packet = keyframe(image.convert('RGB'))
        source = frame.to_image()
        row = dict(key=key, packet=packet)
        for mode in PROFILES:
            data, fallback = render(source, mode)
            if mode == 'normal':
                require(data == picture(frame))
            (folder/f'{i}.{mode}').write_bytes(data)
            row[mode] = dict(digest=checksum(data), fallback=fallback)
        result.append(row)
    print(json.dumps(dict(engine=info, rows=result)))


def score(detector, root, batch, dest):
    with tempfile.TemporaryDirectory(dir=dest) as tmp:
        folder = Path(tmp)
        for i, (name, _, prior, _) in enumerate(batch):
            data = _read(root, dict(file=name, sha256=prior['key']))
            (folder/f'{i}.src').write_bytes(data)
        result = json.loads(subprocess.check_output([os.environ['GA_VIDEO_DECODER_PYTHON'], '-m',
            'scripts.fire_gateway_keyframes', '--decode', tmp], timeout=90,
            input=json.dumps([x[2]['key'] for x in batch]).encode()))
        for i, (r, (_, target, prior, cohort)) in enumerate(zip(result['rows'], batch, strict=True)):
            require(r['key'] == prior['key'])
            r.update(group=target.get('group'), t=target.get('t'), cohort=cohort)
            for mode in PROFILES:
                raw = (folder/f'{i}.{mode}').read_bytes()
                require(checksum(raw) == r[mode]['digest'])
                r[mode].update(inspect(detector, raw, target))
        return result


def run(root, dest, sealed, annotations):
    from generic_agents.fire_compute import load_detector
    from scripts.fire_feature_maps import seal
    from scripts.fire_bench import PRIMARY, SECONDARY
    provider, sample = selection(root, sealed, annotations)
    detector = load_detector(provider)
    require([detector.primary.digest, detector.secondary.digest] == [PRIMARY, SECONDARY])
    from scripts import fire_gateway_detail
    pin = seal(dest/'method.json', dict(source=sealed, labels=annotations, provider=provider,
        options=OPTIONS, keys=[x[2]['key'] for x in sample],
        scripts=[checksum(Path(path).read_bytes()) for path in (__file__, fire_gateway_detail.__file__)]))
    blocks = {}
    engine = None
    for first in range(0, len(sample), 32):
        file = dest/f'pair-{first:04}.json'
        batch = sample[first:first+32]
        if not file.exists():
            seal(file, dict(method=pin, **score(detector, root, batch, dest)))
        blocks[file.name] = checksum(file.read_bytes())
        part = checked(file, blocks[file.name])
        if engine is None:
            engine = part['engine']
        require(part['engine'] == engine and part['method'] == pin
                and [r['key'] for r in part['rows']] == [r[2]['key'] for r in batch])
        print(first+len(batch), '/', len(sample), flush=True)
    print(seal(dest/'index.json', dict(method=pin, engine=engine, blocks=blocks)))


if __name__ == '__main__':
    if len(sys.argv) == 3 and sys.argv[1] == '--decode':
        decode(Path(sys.argv[2]))
    else:
        import argparse
        ap = argparse.ArgumentParser(description=__doc__)
        ap.add_argument('root', type=Path)
        ap.add_argument('dest', type=Path)
        ap.add_argument('--sealed', required=True)
        ap.add_argument('--annotations', required=True)
        run(**vars(ap.parse_args()))
