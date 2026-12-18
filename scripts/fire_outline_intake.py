"""Exercise the configured decoder's frame export on matched private source stills.

The input has no clock, so do not simulate an RTSP session or feed a watch queue.
"""
import argparse
from io import BytesIO
import os
from pathlib import Path
import subprocess

from scripts import fire_outline_aspect as aspect
from scripts.fire_onset import fingerprint, read, require

scan = aspect.scan
NATIVE = 'f2ecefbf89d6ed4de1d300e137db3657332966d94c8550cc5a12d470633108a5'

# Use the video decoder environment, which is isolated from inference.
EXPORT = """
from generic_agents.instance_live_video_runner import picture
from PIL import Image
import av, io, sys

with Image.open(io.BytesIO(sys.stdin.buffer.read()), formats=('JPEG',)) as img:
    frame = av.VideoFrame.from_image(img.convert('RGB'))
    sys.stdout.buffer.write(picture(frame))
"""


def capture(data):
    return subprocess.run([os.environ['GA_VIDEO_DECODER_PYTHON'], '-c', EXPORT], input=data,
                          stdout=subprocess.PIPE, check=True, timeout=15).stdout


def run(root):
    from generic_agents import instance_live_video_runner as runner
    decoder = os.environ['GA_VIDEO_DECODER_PYTHON']
    versions = subprocess.check_output([decoder, '-c', 'import av,PIL;print(av.__version__,PIL.__version__)'],
                                       timeout=15, text=True).strip()
    home = root/'首烟轮廓/外部单帧'
    dest = home/'值守画质'
    result = read(home/'原幅/score.json', NATIVE)
    native = read(home/'原幅/predictions.json', result['predictions'])
    model = scan.smoke_detector.SmokeDetector(os.environ['GA_SMOKE_PRIMARY_ONNX'],
                  os.environ['GA_SMOKE_SECONDARY_ONNX'], primary_sha256=scan.PRIMARY, secondary_sha256=scan.SECONDARY)
    plan = scan.files.seal(dest/'plan.json', dict(native=NATIVE, decoder=versions, cv=scan.cv2.__version__,
                           engine=scan.onnxruntime.__version__, weights=[scan.PRIMARY, scan.SECONDARY],
                           code=[fingerprint(Path(m).read_bytes()) for m in
                           (__file__, runner.__file__, scan.__file__, scan.smoke_detector.__file__)]))
    samples = [t for t in scan.samples(root/scan.FOLDER) if not t[4]]
    output = []
    for old, sample in zip(native, samples, strict=True):
        g, frame, k = sample[:3]
        require(old['key'] == k, 'Different source video')
        raw = scan.files.checked(root/'弱烟原幅-1218'/Path(g).name/(frame+'.jpg'), old['version'])
        data = capture(raw)
        path = dest/Path(g).name/(frame+'.json')
        identity = dict(plan=plan, key=k, encoded=fingerprint(data), bytes=len(data))
        if not path.exists():
            scan.files.seal(path, dict(identity, response=scan.infer(model, data)))
        recorded = read(path)
        require(all(recorded[key] == value for key, value in identity.items()), 'Changed decoder or order')
        require(recorded['response']['shape'] == [1280, 720], 'Unexpected aspect ratio')
        output.append(recorded)
    pin = scan.files.seal(dest/'predictions.json', output)
    rows = []
    for item, sample, baseline in zip(output, samples, result['rows'], strict=True):
        group, _, key, _, _, tag, digest = sample
        require(item['key'] == key == baseline['key'], 'Unmatched input')
        targets = scan.boxes(scan.files.checked(root/scan.FOLDER/tag, digest))
        rows.append(dict(group=group, key=key, capture=scan.evaluate(item['response'], targets),
                         native=baseline['metrics']['original']))
    for g in scan.GROUPS[:2]:
        for m in ('primary', 'secondary', 'assisted'):
            paired = [(x['native'][m]['located'], x['capture'][m]['located']) for x in rows if x['group'] == g]
            print(g, m, 'kept', sum(a and b for a,b in paired), 'lost', sum(a and not b for a,b in paired),
                  'gained', sum(not a and b for a,b in paired))
    print(scan.files.seal(dest/'score.json', dict(predictions=pin, rows=rows)))


if __name__ == '__main__':
    os.umask(0o077)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('root', type=Path)
    run(parser.parse_args().root.resolve())
