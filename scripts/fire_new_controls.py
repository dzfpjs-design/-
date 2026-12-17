"""Prepare or verify the independent Commons distractor sequences. Runs no model."""
from __future__ import annotations

import argparse
from dataclasses import dataclass
import hashlib
import json
import math
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory
from urllib.request import HTTPRedirectHandler, Request, build_opener

from PIL import Image


@dataclass(frozen=True)
class Clip:
    site: str
    scene: str
    time_lapse: bool
    media: str
    artist: str
    license: str
    terms: str
    size: int
    sha: str

    @property
    def title(self):
        return self.media.split('/')[-1]

    @property
    def original(self):
        return self.site + Path(self.media).suffix

    @property
    def group(self):
        return 'commons-' + self.site


CLIPS = (
    Clip('bellevue', '贝尔维尤峡谷高位林地，层云与坡面阴影', True,
         'd/d5/Timelapse_of_Clouds_over_Bellevue_Canyon.webm',
         'Extemporalist', 'CC0', 'https://creativecommons.org/publicdomain/zero/1.0/',
         98375840, 'b6247c70ef1b12babb889abe8d0bb8f23bff72433b27055fa180b70aeb589bd5'),
    Clip('chelia', '谢利亚山林坡，积云与山谷阴影交替', True,
         '6/6b/La_montagne_de_Chelia_en_Alg%C3%A9rie.webm',
         'Reda Kerbush', 'CC BY-SA 4.0', 'https://creativecommons.org/licenses/by-sa/4.0/',
         21577990, 'e9c5f93d6d0f47e13f890f4d37e255dd96d42761eb22275adf17331034bd583b'),
    Clip('chicoutimi', '希库蒂米秋林，日出光斑与水面倒影', True,
         '2/20/2016-10_time-lapse_Chicoutimi_Rivi%C3%A8re_du_Moulin.webm',
         '0x010C', 'CC BY-SA 4.0', 'https://creativecommons.org/licenses/by-sa/4.0/',
         60855343, '414cb4defbb6f4d1f8f174904ee554406864cae447812651df87a613441b8424'),
    Clip('lases', '拉塞斯湖水面晨雾与林缘倒影', False,
         '7/7e/Lago_di_Lases_-_Bruma_mattutina.webm',
         'Syrio', 'CC BY-SA 4.0', 'https://creativecommons.org/licenses/by-sa/4.0/',
         32733620, '5a1ee35037c7df3b78be4c8ab9c4c5b8514b4223f970314edbc500225a92074e'),
    Clip('longs-peak', '朗斯峰背风侧荚状云与山脊高反差', True,
         'a/aa/Lenticular_cloud_over_Longs_Peak%2C_Colorado_%28time_lapse%29.ogv',
         'Stepleton', 'CC0', 'https://creativecommons.org/publicdomain/zero/1.0/',
         27502054, 'f8d887f1e058b0267163fb2cf39e500d0707c8b4dfbb165fd6cbd31ff00a9d30'),
    Clip('millstatt', '米尔施塔特山脊低垂暴雨云，前景树木逆光', True,
         '9/94/Millst%C3%A4tter_Berg_Unwetter_2009_0822.ogv',
         'Joadl', 'CC BY-SA 3.0 AT', 'https://creativecommons.org/licenses/by-sa/3.0/at/',
         3893672, '0aeed146780f971748fd7baa789c530a5d3176e637c09dcec66fd8bf4dbb46c7'),
    Clip('obudu', '奥布杜高原晨雾穿过草坡与林缘', False,
         'f/f1/Fog.ogv',
         'Dotun55', 'CC BY-SA 4.0', 'https://creativecommons.org/licenses/by-sa/4.0/',
         2322584, '286d5aa5d9a909d565ffa8154fe249e773df4fbdbbcb1150afa22cad67f762c4'),
    Clip('okanagan', '奥肯那根山旧火烧迹地，暮色中枯树和暗云', True,
         'd/d3/Dying_Light_on_Okanagan_Mountain.webm',
         'Extemporalist', 'CC0', 'https://creativecommons.org/publicdomain/zero/1.0/',
         77824133, '4c174b4ac8e5215604da3a3c62066342ad7ea6c8bd2c140b35023d820a8332f7'),
    Clip('pico-sacro', '皮科萨克罗山顶俯瞰林谷，多层云开合', True,
         'c/c9/Pico_Sacro_-_02_-_Time-lapse_-_Mirando_hacia_Vedra.ogv',
         'Xosema', 'CC BY-SA 3.0', 'https://creativecommons.org/licenses/by-sa/3.0/',
         7316088, 'ddf315200ffed2bb12d8c7b97abb67d2a4413cfea69287c2e5833fe8056bd60d'),
    Clip('pinkney-lake', '湖岸树冠上方白云快速变化与水面反光', True,
         '6/6a/Time_Lapse_Lake_v2.ogv',
         'S J Pinkney (Stuart Pinkney)', 'CC BY 2.0', 'https://creativecommons.org/licenses/by/2.0/',
         1906030, 'bdb18f3cb519eb0462eb3fe3a0ef160d8198566e0a0cda013f3415b475e83e1a'),
    Clip('swabian-jura', '施瓦本山北坡，雾层沿山坡下泄', False,
         '6/66/Falling-fog-hillslope.ogv',
         'Kreuzschnabel', 'CC BY-SA 3.0', 'https://creativecommons.org/licenses/by-sa/3.0/',
         39868854, 'e36a88e358fb18464c133ee8275a606af006e622ccb3639f4cb19d0a19045d42'),
    Clip('wilson', '威尔逊山俯瞰林谷，急变暗云与山谷云影', True,
         '2/20/Angeles_National_Forest_from_Mount_Wilson.webm',
         'Tom Hawkins', 'CC BY-SA 3.0', 'https://creativecommons.org/licenses/by-sa/3.0/',
         3668183, 'aea6754bba9275903b6f1739fedfbe5ba1171c1e0a8c762401a9ef8d3645f82c'),
)

COUNT = 8
LOCK = '3d897eff13d5e7c50f269c2fb28971a2f20a37b5dd055edf72defb7c1826ff46'
NOTE = '按来源说明与画面筛选，未见明确火烟。缺少同步地面核查，隐蔽火情不能排除。'
MEDIA_ROOT = 'https://upload.wikimedia.org/wikipedia/commons/'
PAGE_ROOT = 'https://commons.wikimedia.org/wiki/File:'


def checksum(path):
    digest = hashlib.sha256()
    with path.open('rb') as f:
        for block in iter(lambda: f.read(1024 * 1024), b''):
            digest.update(block)
    return digest.hexdigest()


def require(condition, reason):
    if not condition:
        raise ValueError(reason)


class DirectOnly(HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        raise ValueError('请核对原始录像地址')


def obtain(clip, root, online=False):
    originals = root / 'originals'
    require(not originals.is_symlink(), '请使用独立录像目录')
    if online:
        originals.mkdir(exist_ok=True)
    path = originals / clip.original
    if not path.exists() and online:
        request = Request(MEDIA_ROOT + clip.media, headers={
            'User-Agent': 'Forestry-DatasetAudit/1.0 (research; https://github.com/dzfpjs-design)'})
        with TemporaryDirectory(dir=originals) as folder:
            tmp = Path(folder) / 'source'
            with build_opener(DirectOnly).open(request, timeout=90) as stream, tmp.open('xb') as out:
                remaining = clip.size
                while remaining:
                    block = stream.read(min(1024 * 1024, remaining))
                    require(block, '原始录像下载中断')
                    remaining -= len(block)
                    out.write(block)
                require(not stream.read(1), '原始录像长度已变化')
            require(checksum(tmp) == clip.sha, '原始录像内容已变化')
            tmp.replace(path)
    require(not path.is_symlink() and path.is_file() and path.stat().st_size == clip.size
            and checksum(path) == clip.sha, '缺少原始录像或文件校验失败 ' + clip.site)
    return path


def sample(times):
    """Select actual display timestamps, preserving variable-rate and time-lapse playback."""
    require(len(times) >= COUNT and all(math.isfinite(t) and t >= 0 for t in times)
            and all(a <= b for a, b in zip(times, times[1:])), '录像时间无效')
    chosen = []
    for n in range(COUNT):
        target = times[0] + (times[-1] - times[0]) * (n + .5) / COUNT
        index = min(range(len(times)), key=lambda i: abs(times[i]-target))
        require(not chosen or times[index] > chosen[-1][1], '录像缺少连续的可取样时刻')
        chosen.append((index, times[index]))
    return chosen


def record(clip, frame, seconds, sha):
    return dict(file=f'frames/{clip.group}/{frame:06}.jpg', group=clip.group,
                site=clip.site, scene=clip.scene, time=seconds, frame=frame, sha256=sha,
                url=PAGE_ROOT + clip.title, media_url=MEDIA_ROOT + clip.media, source_sha256=clip.sha,
                credit=clip.artist + ' · Wikimedia Commons · ' + clip.license,
                license_url=clip.terms, clock='playback', time_lapse=clip.time_lapse,
                truth=0, uncertainty=NOTE, split='blind_negative', origin='commons')


def extract(clip, root, online):
    video = obtain(clip, root, online)
    probe = subprocess.run(['ffprobe', '-v', 'error', '-protocol_whitelist', 'file',
                            '-select_streams', 'v:0', '-show_entries', 'frame=best_effort_timestamp_time',
                            '-of', 'json', str(video)], check=True, capture_output=True, timeout=120)
    times = [float(f['best_effort_timestamp_time']) for f in json.loads(probe.stdout)['frames']]
    chosen = sample(times)
    frames = root/'frames'/clip.group
    require(not frames.parent.is_symlink() and not frames.is_symlink(), '请使用独立画面目录')
    frames.mkdir(parents=True, exist_ok=True)
    select = '+'.join(f'eq(n\\,{i})' for i, _ in chosen)
    with TemporaryDirectory(dir=frames) as temp:
        subprocess.run(['ffmpeg', '-nostdin', '-v', 'error', '-threads', '2', '-protocol_whitelist', 'file',
                        '-i', str(video), '-map', '0:v:0', '-an', '-vf', 'select='+select,
                        '-fps_mode', 'passthrough', '-q:v', '2', '-threads', '1',
                        str(Path(temp)/'%02d.jpg')], check=True, timeout=120)
        files = sorted(Path(temp).glob('*.jpg'))
        require(len(files) == COUNT, '取帧数量不符')
        for source, (frame, seconds) in zip(files, chosen):
            row = record(clip, frame, seconds, checksum(source))
            source.replace(root/row['file'])
            yield row


def verify(root, rows, exclude=()):
    require(len(rows) == COUNT * len(CLIPS), '样本数量不符')
    used = {r['sha256'] for path in exclude for r in json.loads(path.read_text(encoding='utf-8'))}
    for i, clip in enumerate(CLIPS):
        previous, prior_frame = -1., -1
        for row in rows[i*COUNT:(i+1)*COUNT]:
            frame, seconds = row['frame'], row['time']
            require(type(frame) is int and frame > prior_frame and math.isfinite(seconds)
                    and seconds > previous, '帧序或时间无效')
            require(row == record(clip, frame, seconds, row['sha256']), '原始资料与索引不匹配')
            previous, prior_frame = seconds, frame
            path = root/row['file']
            require(path.resolve().is_relative_to(root.resolve()) and path.is_file()
                    and checksum(path) == row['sha256'], '样本文件校验失败')
            require(row['sha256'] not in used, '存在重复帧')
            used.add(row['sha256'])
            with Image.open(path) as photo:
                require(photo.format == 'JPEG', '图像格式错误')
                photo.load()
    key = hashlib.sha256(json.dumps(rows, sort_keys=True, separators=(',', ':')).encode()).hexdigest()
    require(key == LOCK, '清单已变化，请核对录像或取帧软件版本')
    return key


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('directory', type=Path)
    parser.add_argument('--prepare', action='store_true', help='从已核验的录像抽取画面')
    parser.add_argument('--download', action='store_true', help='准备时下载缺少的原始录像')
    parser.add_argument('--exclude', type=Path, action='append', default=[], help='排重所用的其他样本清单')
    args = parser.parse_args()
    root = args.directory.resolve()
    path = root/'manifest.json'
    if args.prepare:
        require(not path.exists(), '请使用空目录重建，避免改动已锁定样本')
        require(sum(c.size for c in CLIPS) <= 1_000_000_000, '录像超过下载上限')
        root.mkdir(parents=True, exist_ok=True)
        rows = [row for clip in CLIPS for row in extract(clip, root, args.download)]
    else:
        rows = json.loads(path.read_text(encoding='utf-8'))
        for clip in CLIPS:
            obtain(clip, root)
    key = verify(root, rows, args.exclude)
    if args.prepare:
        pending = path.with_suffix('.tmp')
        pending.write_text(json.dumps(rows, ensure_ascii=False, indent=2)+'\n', encoding='utf-8')
        pending.replace(path)
    print(f'{len(CLIPS)} 组，{len(rows)} 帧，清单摘要 {key}')


if __name__ == '__main__':
    main()
