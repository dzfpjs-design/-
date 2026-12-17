"""Offline scene controls for the camera smoke benchmark.

Supply original NPS page-linked MP4 files locally as nps/<eight-char-id>.mp4.
Scene-level negative labels are from NPS descriptions and manual visual checks.
These are edited clips, not observation hours or continuously monitored cameras.
"""
import argparse
from hashlib import sha256
import json
import os
from pathlib import Path
from tempfile import NamedTemporaryFile


# Fixed before running inference. Archive page IDs, file hashes and credits.
SOURCES = (
    ('20F66503-54B1-47BE-B89C-8521BE10DA69', '701e4ff2a144b3d72a8609d137a128544a6a8af5786bf749825952b2a9f19c64', 'NPS Video'),
    ('6E849522-3232-4269-B487-21DD8E7F4022', '3cab90b9e79b2792aa4766de54eb45630d7254e41b06b635d3cf92a8d4eefc7b', 'NPS/Neal Herbert & Jennifer Jerrett'),
    ('7586A24B-AD96-0481-91D2E26F698CDEB7', 'ac9abe55d84ef0c499ff99a36967b33763138c33db2777cd65b911f39a9423b1', 'NPS/Neal Herbert'),
    ('8564EE61-9CF1-4B78-A32F-546EEA5230E8', '6986e230c6cfb42b43d19b19939a5d0a81279027034eae7562fb4ae4de631f44', 'NPS video by M. Quinn'),
    ('C4AE4AED-4E0C-4242-B7CE-2F3A19F10166', 'e5a3b4b96a6370dc3049b42815b4ec0d0d990c7f889ecaf5bd2badd861f9cd97', 'NPS video by M. Quinn'),
    ('DDCC245C-F0AD-420F-8435-503829426291', '50f050ca3efb5619db2c8195fce53555c2d987d44bb6506930f6e8ee4e15c609', 'NPS / Michael J Ready'),
)

HOLDOUT = (
    ('254F2C7D-155D-451F-678B99E52532534C', 'ced0242a4d9d890bda1921ce63dae8a16d98c38a156938e0723012f164c9effe', 'NPS Video: Blum, Wang and Well'),
    ('521DADF6-42CD-4BB9-806E-FDC9B815C3B3', '4db58871aa4d4c41be261645dfff418709774b026586dcd9da8d5dc3d3dee9d5', 'NPS'),
    ('56E8F451-1DD8-B71B-0B7FB164D87FFEC8', 'd15552fef719178ba4a514cd857fa66bcc313822d36802dab0ce9f13dbb93595', 'NPS/Dave Krueger'),
    ('6E9E6782-33C0-43FE-B8A6-88597C22D47E', 'c508d946f324f1f8f08750671aa3eb05286a7430858936c791cff7756e0a9142', 'NPS/L. Ray'),
)

# Exclude titles, credits and known cuts. Multiple views from a single
# source are a single control group but cannot contribute temporal support.
SCENES = {
    '254F2C7D': ('峡谷日落', [(3, 18)]),
    '521DADF6': ('高山溪流', [(2, 17)]),
    '56E8F451': ('间歇泉蒸汽', [(3, 18)]),
    '6E9E6782': ('林中地热蒸汽', [(0, 9)]),
    '20F66503': ('山谷施工与云影', [(2, 18)]),
    '6E849522': ('山谷晨雾', [(3, 7), (13, 17), (22, 26), (32, 36), (43, 47)]),
    '7586A24B': ('山地雾气', [(12, 16), (26, 30), (38, 42), (50, 54), (61, 65)]),
    '8564EE61': ('峡谷云海', [(2, 24), (36, 56)]),
    'C4AE4AED': ('峡谷逆温', [(3, 57)]),
    'DDCC245C': ('山坡过雾', [(3, 55)]),
}


def extract(directory, holdout=False):
    import cv2
    samples, seen = [], set()
    output = directory/'control-frames'
    output.mkdir(exist_ok=True)
    for identifier, expected, credit in (HOLDOUT if holdout else SOURCES):
        key = identifier[:8]
        clip = directory/'nps'/(key+'.mp4')
        if sha256(clip.read_bytes()).hexdigest() != expected:
            raise ValueError('Unexpected video: ' + key)
        video = cv2.VideoCapture(str(clip))
        try:
            rate = video.get(cv2.CAP_PROP_FPS)
            if not 1 <= rate <= 120:
                raise ValueError('Invalid frame rate')
            label, spans = SCENES[key]
            desired = {round(t*rate): i for i, (a,b) in enumerate(spans) for t in range(a,b+1)}
            for frame in range(max(desired)+1):
                if not video.grab():
                    raise ValueError('Incomplete video: '+key)
                if frame not in desired:
                    continue
                ok, pixels = video.retrieve()
                if not ok:
                    raise ValueError('Unreadable video frame')
                ok, jpeg = cv2.imencode('.jpg', pixels, [cv2.IMWRITE_JPEG_QUALITY, 92])
                if not ok:
                    raise ValueError('Encoding failed')
                digest = sha256(jpeg).hexdigest()
                if digest in seen:
                    continue
                seen.add(digest)
                path = output/f'{key}-{frame:05}.jpg'
                path.write_bytes(jpeg.tobytes())
                elapsed = round(frame/rate, 6)
                samples.append(dict(file=path.relative_to(directory).as_posix(), sha256=digest,
                    origin='nps', split='holdout' if holdout else 'blind', group=identifier, fire_id='control-'+identifier,
                    site=key, view=key+'-'+str(desired[frame]), t=elapsed, timestamp=elapsed,
                    clock='playback', frame=frame, scene=label, truth=0, bbox=None, credit=credit,
                    label_basis='scene', url='https://www.nps.gov/media/video/view.htm?id='+identifier))
        finally:
            video.release()
    with NamedTemporaryFile('w', dir=directory, delete=False) as out:
        json.dump(samples, out, ensure_ascii=False)
    Path(out.name).replace(directory/('holdout_negative.json' if holdout else 'negative.json'))
    return samples


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('directory', type=Path)
    parser.add_argument('--holdout', action='store_true')
    args = parser.parse_args()
    os.umask(0o077)
    print(len(extract(args.directory, args.holdout)), 'negative control frames')
