from hashlib import sha256
from importlib.util import find_spec
import json
import os
from pathlib import Path
from unittest import TestCase, skipUnless

from generic_agents import fire_visibility as visibility

VISION = all(find_spec(name) for name in ('cv2', 'numpy'))
if VISION:
    import cv2
    import numpy as np


def jpeg(frame, quality=95):
    ok, buffer = cv2.imencode('.jpg', frame, [cv2.IMWRITE_JPEG_QUALITY, quality])
    if not ok:
        raise ValueError('Cannot encode frame')
    return buffer.tobytes()


def notice(background, ink, time):
    image = np.full((240, 320), background, np.uint8)
    cv2.putText(image, time, (125, 19), cv2.FONT_HERSHEY_SIMPLEX, .6, ink, 2)
    cv2.putText(image, 'LINK LOST', (75, 144), cv2.FONT_HERSHEY_SIMPLEX, 1, ink, 3, cv2.LINE_AA)
    return image


@skipUnless(VISION, 'Requires OpenCV and NumPy')
class SignalLoss(TestCase):
    def test_alarm_survives_an_advancing_clock_and_text(self):
        frames = [(i, jpeg(notice(250, 10, f'18:32:0{i}'))) for i in range(3)]
        self.assertEqual(len({frame for _, frame in frames}), 3)
        rows = [dict(alarm=True, follow_up=True, smoke_probability=.96) for _ in frames]
        visibility.inspect_frames(rows, frames)
        self.assertEqual(visibility.visibility_status(rows), 'limited')
        for row in rows:
            self.assertEqual(row, dict(alarm=True, follow_up=True, smoke_probability=.96,
                                       visibility='limited', signal_missing=True))

    def test_polarity_size_and_jpeg_quality(self):
        for background, ink in ((15, 220), (250, 10), (160, 10)):
            for size in ((320, 240), (640, 480), (1280, 960)):
                with self.subTest(size=size, background=background):
                    picture = cv2.resize(notice(background, ink, '17:23'), size)
                    self.assertTrue(visibility.low_structure(jpeg(picture, 75)))

    def test_small_static_views_and_ordinary_captions_keep_detail(self):
        picture = np.random.default_rng(9).integers(30, 210, (240, 320), dtype=np.uint8)
        cv2.putText(picture, 'LOOKOUT 07', (38, 130), cv2.FONT_HERSHEY_SIMPLEX, 1, 255, 3)
        frame = jpeg(picture)
        rows = visibility.inspect_frames([{}, {}], [(1, frame), (5, frame)])
        self.assertEqual([r['visibility'] for r in rows], ['detail', 'detail'])
        rows.append(visibility.inspect_frames([{}], [(6, jpeg(notice(250, 10, '17:23')))])[0])
        self.assertEqual(visibility.visibility_status(rows), 'partial')

    def test_sparse_lights_and_reused_results(self):
        lights = np.full((240, 320), 15, np.uint8)
        for n in range(7):
            cv2.rectangle(lights, (80+24*n, 105+n), (87+24*n, 124+n), 255, -1)
        row = dict(alarm=True, signal_missing=True)
        # The lights are real, but the dark terrain underneath is unreadable.
        # Neither this condition nor a bad thumbnail is a lost signal.
        for frame, detail in [(jpeg(lights), dict(visibility='limited', exposure_issue='dark')),
                              (jpeg(lights*0), dict(visibility='limited')),
                              (b'', dict(visibility='unknown'))]:
            row['signal_missing'] = True
            visibility.inspect_frames([row], [(1, frame)])
            self.assertEqual(row, dict(alarm=True, **detail))

    def test_strong_backlight_and_busy_foreground_do_not_replace_terrain(self):
        rng = np.random.default_rng(14)
        image = np.full((640,1024),193,np.uint8)
        row = dict(alarm=True, smoke_probability=.91)

        def check(frame, expected):
            visibility.inspect_frames([row], [(None,jpeg(frame))])
            self.assertEqual(visibility.picture_issue(row),expected)
            self.assertEqual(row['visibility'],'limited' if expected else 'detail')
            self.assertTrue(row['alarm'])
            self.assertEqual(row['smoke_probability'],.91)
            self.assertNotIn('signal_missing',row)

        for width in (256,320,768):
            image[416:576,128:128+width] = rng.integers(0,256,(160,width),dtype=np.uint8)
            check(image,'lower')
        image.fill(10)
        image[:348] = 253
        check(image,'glare')
        self.assertEqual(visibility.picture_issue(dict(row,observation_issue='frozen')), 'frozen')
        image[348:] = rng.integers(0,256,image[348:].shape,dtype=np.uint8)
        check(image,None)
        self.assertNotIn('exposure_issue',row)

    def test_sky_above_dark_ridge_is_not_a_notice(self):
        picture = np.full((240, 320), 245, np.uint8)
        cv2.fillPoly(picture, [np.array([(0, 239), (0, 181), (48, 173), (154, 109),
                                        (213, 167), (251, 134), (319, 157), (319, 239)])], 25)
        self.assertFalse(visibility.low_structure(jpeg(picture)))

    def test_lower_lights_do_not_confirm_a_clear_view_or_cancel_an_alarm(self):
        image = np.full((640, 1024), 25, np.uint8)
        for col in range(6):
            x = 270 + 64 * col
            cv2.rectangle(image, (x, 400), (x+23, 431), 240, -1)
        row = dict(alarm=True, smoke_probability=.61)

        def inspect(frame):
            visibility.inspect_frames([row], [(None, jpeg(frame))])
            self.assertTrue(row['alarm'])
            self.assertEqual(row['smoke_probability'], .61)
            self.assertNotIn('signal_missing', row)
            return visibility.picture_issue(row)

        self.assertEqual(inspect(image), 'lower')
        self.assertEqual(visibility.visibility_status([row]), 'limited')
        self.assertEqual(visibility.visibility_status([row, dict(visibility='detail')]), 'partial')
        self.assertEqual(visibility.picture_issue(dict(row, observation_issue='frozen')), 'frozen')
        self.assertIsNone(inspect(image[::-1]))
        self.assertNotIn('lower_detail_only', row)
        self.assertEqual(inspect(image), 'lower')
        self.assertEqual(inspect(image * 0), 'limited')
        self.assertNotIn('lower_detail_only', row)


# Optional private regression. No recording or frame data is written or sent.
CLIPS = {
    'Q3': 'd1b015c28aaf9e8f79581230352bcb412722657000831aa58a6c60191863eca1',
    'Q4': '1cac989562f3d320aa2e5d5a6bf2820c46e7b703defa2f26694a3780a53b0379',
}
NORMAL = 'c4f332ba2c932abcc39ea6175a2a4338ed50f784faa453ac4785bb38a15cabff'


def read_checked(file, digest):
    raw = file.read_bytes()
    if sha256(raw).hexdigest() != digest:
        raise ValueError('Changed input')
    return raw


def earlier_detail(raw):
    # Keep both historical checks for independent comparisons on pinned images.
    grey = cv2.imdecode(np.frombuffer(raw, np.uint8),
                        cv2.IMREAD_REDUCED_GRAYSCALE_4 | cv2.IMREAD_IGNORE_ORIENTATION)
    center = cv2.resize(grey, (256, 160), interpolation=cv2.INTER_AREA)[16:144, 32:224]
    diff = cv2.absdiff(center, cv2.GaussianBlur(center, (7, 7), 1.4))
    cells = diff.reshape(8, 16, 12, 16).mean(axis=(1, 3)) > 1.5
    n = int(cells.sum())
    return n < 5, 5 <= n <= 16 and 10 * int(cells[:5].sum()) <= n


def baseline(raw):
    return earlier_detail(raw)[0]


@skipUnless(VISION and os.getenv('GA_FIRE_SIGNAL_LOSS_ROOT'), 'Requires the private offline archive')
class SignalLossArchive(TestCase):
    @skipUnless(os.getenv('GA_FIRE_TWO_DAYS'), 'Requires two verified development days')
    def test_two_sunsets(self):
        from collections import Counter
        from scripts.fire_watchday import DAY, INPUTS, verify
        folder = Path(os.environ['GA_FIRE_TWO_DAYS'])
        cv2.setNumThreads(1)
        for day, pin in INPUTS.items():
            base = folder if day == DAY else folder/day
            verify(base,day)
            issues = []
            for frame in json.loads(read_checked(base/'inputs.json',pin)):
                raw = read_checked(base/frame['file'],frame['digest'])
                row, = visibility.inspect_frames([dict(alarm=True)], [(None,raw)])
                self.assertTrue(row['alarm'])
                self.assertNotIn('signal_missing',row)
                issues.append(visibility.picture_issue(row) or 'detail')
            self.assertEqual(len(issues),1440)
            if day == DAY:
                self.assertEqual(Counter(issues),dict(dark=137,lower=18,limited=1282,detail=3))
            else:
                self.assertEqual(Counter(issues),dict(dark=451,lower=27,glare=62,limited=431,detail=469))
                self.assertEqual(issues[660:900],['detail']*240)
                self.assertEqual(issues[990:1050].count('glare'),52)
                self.assertEqual(issues[1080:],['dark']*360)

    def test_mp4_and_known_views(self):
        from scripts.fire_feature_maps import FILES, manifest
        cv2.setNumThreads(1)
        root = Path(os.environ['GA_FIRE_SIGNAL_LOSS_ROOT']).resolve()
        source = root/'季节值守/固定机位'
        for part, pin in CLIPS.items():
            file = source/('20261124_bl-e-mobo-c_'+part)/(part+'.mp4')
            read_checked(file, pin)
            cap = cv2.VideoCapture(str(file), cv2.CAP_FFMPEG, [cv2.CAP_PROP_N_THREADS, 1])
            seen, rows = set(), []
            try:
                for index in range(180):
                    ok, frame = cap.read()
                    self.assertTrue(ok)
                    self.assertEqual(frame.shape[:2], (240, 320))
                    raw = jpeg(frame)
                    seen.add(sha256(raw).digest())
                    self.assertFalse(baseline(raw))
                    row = visibility.inspect_frames([dict(alarm=True, follow_up=True)], [(index, raw)])[0]
                    self.assertEqual(row, dict(alarm=True, follow_up=True, visibility='limited', signal_missing=True))
                    rows.append(row)
                self.assertFalse(cap.read()[0])
            finally:
                cap.release()
            self.assertEqual(visibility.visibility_status(rows), 'limited')
            self.assertGreater(len(seen), 1)
            print(part, len(rows), 'distinct encodings', len(seen))

        def compare(name, images, count):
            from collections import Counter
            extra = Counter()
            total = prior = concentrated = 0
            for raw in images:
                expected, lower = earlier_detail(raw)
                row = visibility.inspect_frames([{}], [(None, raw)])[0]
                self.assertNotIn('signal_missing', row)
                reason = visibility.picture_issue(row)
                if expected or lower:
                    self.assertEqual(reason, 'limited' if expected else 'lower')
                elif reason:
                    extra[reason] += 1
                self.assertEqual(row['visibility'], 'limited' if reason else 'detail')
                concentrated += int(lower)
                prior += int(expected)
                total += 1
            print(name, total, 'already limited', prior)
            self.assertEqual(total, count)
            self.assertEqual(concentrated, 404 if name == 'video' else 0)
            self.assertEqual(prior, 814 if name == 'video' else 0)
            self.assertEqual(extra, dict(lower=7, dark=114, glare=117) if name == 'video' else {})

        records = sorted(source.glob('*/frames.json'))
        ledger = [(p.parent.name, sha256(p.read_bytes()).hexdigest()) for p in records]
        self.assertEqual(sha256(json.dumps(ledger, separators=(',', ':')).encode()).hexdigest(), NORMAL)
        compare('video', (read_checked(source/r['file'], r['digest']) for path, (_, pin) in zip(records, ledger)
                          for r in json.loads(read_checked(path, pin))['frames']), 7558)
        compare('train', (read_checked(root/FILES['train'][0]/r['file'], r['digest'])
                          for r in manifest(root, 'train', labels=True) if r['box']), 419)
        audit = root/'时序特征定位/audit.json'
        labels = json.loads(read_checked(audit, '6b7e245a077d4c82ce79083d2482d631235bf0310ae87fe7eef3842d94364463'))
        marked = {r['key'] for r in labels['rows'] if r['truth']}
        compare('replay', (read_checked(root/FILES[part][0]/r['file'], r['digest'])
                           for part in ('timeline', 'fresh', 'extra')
                           for r in manifest(root, part) if r['digest'] in marked), 450)


@skipUnless(VISION, 'Requires OpenCV and NumPy')
class PartialPicture(TestCase):
    def test_uniform_bottom_keeps_alarm_without_simulating_a_signal_loss(self):
        image = np.random.default_rng(1).integers(5,232,size=(720,1080,3),dtype=np.uint8)
        image[570:] = 130
        result = dict(alarm=True,smoke_probability=.86)
        visibility.inspect_frames([result],[(0,jpeg(image,72))])
        self.assertTrue(result['alarm'])
        self.assertEqual(result['visibility'],'limited')
        self.assertFalse(result.get('signal_missing'))
        self.assertEqual(visibility.picture_issue(result),'limited')

    def test_neutral_sky_and_short_bottom_border_still_allow_detail(self):
        image = np.random.default_rng(2).integers(4,235,size=(720,1080,3),dtype=np.uint8)
        image[:155] = 130
        image[-20:] = 130
        result = dict(alarm=False)
        visibility.inspect_frames([result],[(0,jpeg(image,72))])
        self.assertEqual(result['visibility'],'detail')
        image[-130:] = 81
        self.assertFalse(visibility._blank_footer(image[:,:,0]))
