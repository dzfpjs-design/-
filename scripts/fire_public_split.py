"""Partition public stills using filenames and prior inventories only. Never infer incident identity."""
from collections import Counter
from datetime import datetime
from pathlib import Path
import re

from scripts import fire_nemo_archive as nemo, fire_pyro25_archive as pyro
from scripts.fire_onset import read, require, serialize, fingerprint

HISTORY = {
    'awf': ('待核独立视频-1218/provenance.json',),
    'hpwren': ('样本库/manifest.json', '烟羽专用训练/history/train.json',
               '烟羽专用训练/history/valid.json', '辅助烟羽定位/frames.json'),
    'pyronear': ('外部烟羽/inputs.json', '外部干扰/manifest.json', '追加日期/inputs.json',
                 '新时序盲样/france/files.json'),
    'chile': ('外部干扰/gupo.json', '新时序盲样/files.json'),
}
HISTORY_PIN = '68e65a4c619f8a5de466355bd1eaf7b749c043de5a8ef5295b73d63bdaf30b21'
# Conservative location/name coincidences. A shared string is grounds to exclude, never to
# declare two fires identical. Freeze before scoring. This does not audit weight pretraining.
HINTS = frozenset("""
longincident whitesfire mountainfire preacher 6mile nixon clearlake lodiave pyramidincident
oakridge northbay berryessa mormonemigrant bigwash hwy395 caughlinranch kingsbury ironwood
frenchfire roundhill coleman i80 old395 unionvalley sycamore earthsong marshallmine sagehen
cavefire bunkerhill vansickle wallfire thousandsprings triplefire evansfire
""".split())


def history(root):
    pins = {p: fingerprint((root/p).read_bytes()) for files in HISTORY.values() for p in files}
    require(fingerprint(serialize(pins)) == HISTORY_PIN, 'Prior inventory changed')
    days, seen = set(), set()
    for family, paths in HISTORY.items():
        for p in paths:
            items = read(root/p, pins[p])
            if isinstance(items, dict):
                items = items['rows'] if 'rows' in items else [
                    v for g in items['groups'] for v in g['rows']]
            for record in items:
                for v in [record, *record.get('history', [])]:
                    key = next(v[f] for f in ('sha256', 'digest', 'photo_sha256', 'key') if f in v)
                    require(re.fullmatch('[0-9a-f]{64}', key), 'Prior digest missing')
                    seen.add(key)
                    if family == 'hpwren':
                        day = v['group'][:8]
                    else:
                        path = next(v[k] for k in ('member', 'photo', 'image', 'file') if k in v)
                        day = re.search(r'20\d{2}[-_]\d\d[-_]\d\d', path)[0]
                        day = day.replace('-', '').replace('_', '')
                    days.add((family, datetime.strptime(day, '%Y%m%d').date().isoformat()))
    return seen, days


def camera(name):
    stem = Path(name).stem.lower()
    tag, stamp = stem[:-20], stem[-19:].replace('_', '-')
    d = datetime.strptime(stamp, '%Y-%m-%dt%H-%M-%S')
    return tag.split('_')[0], d.date().isoformat(), tag


def title(name):
    stem = re.sub(r'_(fr|ss)-?[0-9]+$', '', Path(name).stem.lower())
    return re.sub('[^a-z0-9]', '', stem)


def nemo_hints(folder):
    items = read(folder/'v1-files-joined.json', nemo.INDEX)
    train = {title(k) for k in items if k.startswith('train_images/') and k.endswith('.jpg')}
    return train, {k for k in HINTS if any(k in s for s in train)}


def partition(folder, rows):
    seen, prior = history(folder.parent)
    files = [v for v in pyro.manifest(folder) if v['rfilename'].endswith('.jpg')
             and '/test/' not in v['rfilename']]
    names = {Path(v['rfilename']).name.lower() for v in files}
    dev = {camera(f)[:2] for f in names if not f.startswith(('random_', 'synthetic_'))}
    seen.update(v['lfs']['sha256'] for v in files if 'lfs' in v)
    train, hints = nemo_hints(folder/'NEMO')
    counts = {key: Counter(row[key] for row in rows) for key in ('digest', 'pixels', 'jpeg')}
    for row in rows:
        flags = []
        name = row['file']
        if any(counts[k][row[k]] > 1 for k in counts):
            flags.append('duplicate')
        if row['digest'] in seen:
            flags.append('previous_bytes')
        if name.startswith('val_images/'):
            group = title(name)
            if group in train:
                flags.append('train_title')
            if any(h in group for h in hints):
                flags.append('train_hint')
            family = 'nemo'
        else:
            family, date, tag = camera(name)
            group = tag+'/'+date
            if Path(name).name.lower() in names:
                flags.append('train_name')
            if (family, date) in dev:
                flags.append('development_date')
            if (family, date) in prior:
                flags.append('previous_date')
        row.update(provider=family, group=group, flags=flags)
    # Drop the whole group even when just one copy has a known collision.
    rejected = {r['group'] for r in rows if r['flags']}
    for row in rows:
        if not row['flags'] and row['group'] in rejected:
            row['flags'].append('related_frame')
