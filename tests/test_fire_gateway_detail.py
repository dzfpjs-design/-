"""Size, pairing and opt-in local H.264 replay checks. No service or database writes."""
from contextlib import ExitStack
from datetime import datetime, timezone
from fractions import Fraction
from io import BytesIO
import json
import os
from pathlib import Path
import random
import subprocess
import sys
from tempfile import TemporaryDirectory
import time
import unittest
from uuid import uuid4

from PIL import Image
from scripts.fire_gateway_compare import compare, selective
from scripts.fire_gateway_detail import LIMIT, PROFILES, render


class DetailTests(unittest.TestCase):
    def test_reject_changed_checkpoint_and_crossed_archives(self):
        from scripts.fire_bench import checksum, encode
        from scripts.fire_gateway_compare import photos
        from scripts.fire_gateway_keyframes import OPTIONS
        with TemporaryDirectory() as tmp:
            base = Path(tmp)
            def put(name, value):
                raw = encode(value)
                (base/name).write_bytes(raw)
                return checksum(raw)
            source = dict(source='source', labels='truth', keys=['a'], provider='cpu')
            method = put('method.json', source)
            block = put('sample.json', dict(method=method, rows=[]))
            pin = put('index.json', dict(method=method, blocks={'sample.json':block}))
            put('sample.json', dict(method=method, rows=[dict(key='a')]))
            with self.assertRaises(ValueError):
                photos(base, pin)
            method = put('method.json', dict(source, options=OPTIONS, labels='other'))
            pin = put('index.json', dict(method=method, engine=dict(av='16.1.0')))
            with self.assertRaises(ValueError):
                photos(base, pin, reference=source)

    def test_video_frames_must_match_the_sampling_clock(self):
        from scripts.fire_bench import checksum, encode
        from scripts.fire_gateway_clips import CLIPS
        from scripts.fire_gateway_compare import clips
        name, _, fps, digest = CLIPS[0]
        with TemporaryDirectory() as tmp:
            folder = Path(tmp)
            raw = encode(dict(fps=fps, digest=digest, groups=[dict(normal=[dict(i=3)])]))
            (folder/(Path(name).stem+'.json')).write_bytes(raw)
            index = encode({Path(name).stem:checksum(raw)})
            (folder/'clips.json').write_bytes(index)
            with self.assertRaises(ValueError):
                clips(folder, checksum(index))

    def test_size_and_no_upsampling(self):
        for size, expected in [((320, 192), [(320, 192)]*3),
                               ((3072, 2048), [(1080, 720), (1080, 720), (1620, 1080)])]:
            src = Image.new('RGB', size)
            pictures = [render(src, x) for x in PROFILES]
            self.assertEqual([Image.open(BytesIO(data)).size for data, _ in pictures], expected)
            self.assertEqual(src.size, size)
            self.assertFalse(any(fallback for _, fallback in pictures))
        with self.assertRaises(ValueError):
            render(src, 'unbounded')

    def test_noisy_frame_records_reversion(self):
        src = Image.frombytes('RGB', (1920, 1080), random.Random(47).randbytes(1920*1080*3))
        data, fallback = render(src, 'larger')
        self.assertTrue(fallback)
        self.assertEqual(data, render(src, 'normal')[0])
        self.assertLessEqual(len(data), LIMIT)

    def test_count_losses_by_group_and_location_on_same_frame(self):
        def score(active, correct):
            return dict(weak=not active, cue=True, alarm=active, box=correct, second_box=False,
                        located=correct, size=52)
        def entry(group, i, normal, large):
            return dict(key=i, group=group, cohort='marked', normal=normal, quality=normal, larger=large)
        yes, no = score(True, True), score(False, False)
        rows = [entry('first', 1, yes, no), entry('first', 2, yes, no),
                entry('second', 3, no, score(True, False)), entry('second', 4, no, score(False, True))]
        summary = compare(rows, grouped=True)['larger']
        self.assertEqual(summary['alarm'], dict(count=1, gained=1, lost=1))
        self.assertEqual(summary['alarm_at_smoke'], dict(count=0, gained=0, lost=1))
        self.assertEqual(selective(rows), dict(eligible=2, additional_bytes=104, crossed=1, matched=0))
        rows[2]['normal'] = dict(no, cue=False)
        self.assertEqual(selective(rows)['crossed'], 0)
        self.assertIsNone(selective([dict(rows[3], cohort='before')])['matched'])


def packet():
    import av
    from scripts.fire_gateway_keyframes import OPTIONS
    image = Image.open(BytesIO(sys.stdin.buffer.read())).convert('RGB')
    codec = av.CodecContext.create('libx264','w')
    codec.width, codec.height = image.size
    codec.pix_fmt = 'yuv420p'
    codec.time_base = Fraction(1,25)
    codec.framerate = Fraction(25,1)
    codec.options = OPTIONS.copy()
    frame = av.VideoFrame.from_image(image).reformat(format='yuv420p')
    frame.pts = 0
    first, = codec.encode(frame)
    sys.stdout.buffer.write(bytes(first))


@unittest.skipUnless(os.getenv('GA_DETAIL_RTSP_BLOCK'), 'Requires previously measured keyframes and loopback relay')
class LocalCameraTests(unittest.TestCase):
    def test_delivered_bytes_and_two_scores(self):
        from scripts.fire_alert_stream import relay, spawn
        from scripts.fire_bench import _read, PRIMARY, SECONDARY, checksum
        from scripts.fire_prior_cues import checked
        from generic_agents.fire_inference_worker import close_workers
        from generic_agents.industry_video_inference import runtime, infer
        from generic_agents.instance_live_video import _read_frame
        from generic_agents import instance_live_video_runner as runner

        output = Path(os.environ['GA_FIRE_QUALITY'])/'keys'
        block = checked(output/'pair-0032.json', os.environ['GA_DETAIL_RTSP_BLOCK'])
        root = Path(os.environ['GA_FIRE_TEMPORAL']).resolve()
        stills = root/'网关逐帧复核/stills'
        inputs = checked(output/'method.json', block['method'])
        index = checked(stills/'sealed.json', inputs['source'])
        names = {k:n for n,k in checked(stills/'plan.json', index['plan'])['images']}
        _, decoder, _ = runtime()
        self.addCleanup(close_workers)
        with ExitStack() as stack:
            temp = Path(stack.enter_context(TemporaryDirectory()))
            urls = relay(stack, os.environ['GA_FIRE_RELAY'])
            for row, offset, url in zip(block['rows'][1:4], (-600, 0, 60), urls[:3], strict=True):
                self.assertEqual((row['group'], row['t']), ('20170520_FIRE_lp-s-iqeye', offset))
                raw = _read(root.parent, dict(file=names[row['key']], sha256=row['key']))
                data = subprocess.check_output([decoder,'-m','tests.test_fire_gateway_detail','--packet'],
                                               input=raw, timeout=15)
                self.assertEqual(checksum(data), row['packet'])
                # Repeat only to allow a subscriber to join. Read exactly one picture per source.
                with ExitStack() as link:
                    file = temp/f'{offset}.h264'
                    with file.open('wb') as stream:
                        for _ in range(120):
                            stream.write(data)
                    sender = spawn(link, [os.environ['GA_FIRE_ENCODER'], '-nostdin', '-loglevel', 'error',
                                   '-re', '-f', 'h264', '-r', '10', '-i', str(file), '-an', '-c:v', 'copy',
                                   '-f', 'rtsp', '-rtsp_transport', 'tcp', url],
                                   stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL)
                    time.sleep(1)
                    self.assertIsNone(sender.poll())
                    proc = spawn(link, [str(decoder), '-u', runner.__file__],
                                 stdin=subprocess.PIPE, stdout=subprocess.PIPE)
                    end = time.monotonic()+9
                    proc.stdin.write(json.dumps(dict(url=url, parent_pid=os.getpid(), watch=True,
                                                     deadline=end)).encode()+b'\n')
                    proc.stdin.close()
                    jpeg = _read_frame(proc, end)
                reference = row['normal']
                self.assertEqual(checksum(jpeg), reference['digest'])
                ctx = dict(scope_id=str(uuid4()), source_id=str(uuid4()), view_id=str(uuid4()), threshold=.5)
                r, = infer([(datetime.now(timezone.utc), jpeg)], ctx, [PRIMARY, SECONDARY])
                self.assertEqual(r['alarm'], reference['alarm'])
                self.assertAlmostEqual(r['smoke_probability'], reference['primary'], delta=.0001)
                self.assertAlmostEqual(r['secondary_score'], reference['secondary'], delta=.0001)


if __name__ == '__main__':
    if sys.argv[1:] == ['--packet']:
        packet()
    else:
        unittest.main()
