"""Rebuild a small, explicitly sourced incident ledger, without using detections or adjusting test clocks."""
import argparse
from dataclasses import dataclass
from datetime import datetime, timezone
from hashlib import sha256
from html import escape
from pathlib import Path
from urllib.parse import quote, urlencode
from urllib.request import urlopen
from zoneinfo import ZoneInfo
import os

from scripts.fire_incident_links import geometry
from scripts.fire_state_archive import (FIELDS, HASHES, SERVICE, date_key, incident_id, save, shapes,
                                        store, verify)
from scripts.fire_state_link import GROUPS, IMAGES, point_check

LOCAL = ZoneInfo('America/Los_Angeles')
OUT = '独立火情溯源'
CDN = 'https://cdn.hpwren.ucsd.edu/HPWREN-FIgLib-Data/'
GUIDE = 'https://www.sandag.org/-/media/SANDAG/Documents/PDF/planning/environment/regional-habitat-conservation/regional-management-and-monitoring/sparcs-land-management-guide.pdf'
MONO = '20170708_Whittier_syp-n-mobo-m'
PACKETS = {
    'rings-2017-2025.json': ([5, 2075, 2894, 3312, 3337],
                             'ada1bce002fbb8dd502aefdf7123380bf507b3b72c15a855397fb184453405c3'),
    'ring-8.json': ([8], '14145cbc9eb8232f720d62686bb4c2ca079005722ae6f367923752e68b7c6dfa'),
}


@dataclass(frozen=True)
class Source:
    name: str
    dispatch: str
    perimeter: int
    # Extracts transcribed from the CAL FIRE links in FIRE_ORIGIN.md. Minutes are local.
    started: str
    acres: int
    cal_point: tuple | None
    alternates: tuple
    note: str


SOURCES = (
    Source('Whittier', '2017-CALBOR-001770', 3312, '20170708 13:43', 18430, (34.55096, -119.9494), (),
           '火场编号与发布方机位相符。周界缺 IRWIN，发布方举例使用同机位黑白通道。'),
    Source('Lilac', '2017-CAMVU-024612', 3337, '20171207 11:15', 4088, (33.3237, -117.163), (),
           '两个机构的定位点均在界外。旧镜头与现行目录名称有差异。'),
    Source('Cranston', '2018-CABDF-011390', 2894, '20180725 11:41', 13139, None, (),
           '两路同一火场。初报点在界外，地图点在界内。'),
    Source('Lake', '2020-CAANF-003273', 2075, '20200812 17:13', 31089, None, ('2020-CALAC-240170',),
           '两种起始时间相差 93 分钟。初报点、地图点均在界外。'),
    Source('Palisades', '2025-CALFD-000738', 5, '20250107 10:30', 23448, None, ('2025-CALFD-000001',),
           '用应急图标明的 738 对照两路影像。另一登记保留待核。'),
    Source('Eaton', '2025-CALAC-009087', 8, '20250107 18:18', 14021, (34.203483, -118.069155), (),
           '同日另一火场。夜间过曝，机构日期、当前视角和机内时钟存在差异。'),
)


@dataclass(frozen=True)
class View:
    group: str
    title: str
    onset: int
    pin: str
    note: str
    offsets: tuple = (-60, 0, 60, 120, 180, 600)
    catalog: str = ''


VIEWS = (
    View('20170708_Whittier_syp-n-mobo-c', '圣伊内斯峰北向', 1499546263,
         'f40d256a5671409f0779f0dcf5cf736c15b81e3e285ca858f06dbbbf952acecd',
         '湖边山坡在第 120 秒首次有公开框，第 180 秒可见更清楚的烟团。'),
    View('20171207_Lilac_rm-s-mobo', '红山南向', 1512673984,
         'ede1bca5a0feae98eac28c555259b8c66b74269e084fbcab1feeb546fea9cca4',
         '首框在第 60 秒。逆光下难以区分道路反光和薄烟。'),
    View('20180725_Cranston_sp-e-mobo-c', '圣地亚哥峰东向', 1532544868,
         '97f44714cd1941d6ab2daebe0a42106960ea84735e3bf53f8bafe8e2255e975e',
         '零点已有人工框，远景对比度低。'),
    View('20180725_Cranston_hp-n-mobo-c', '高峰北向', 1532544925,
         '932621f49db1c4273c0d73e73ddc3295fe05e55e759bff6885bd951a45679f8a',
         '比东向档案晚 57 秒。山脊前的烟柱在十分钟画面更清楚。'),
    View('20200812_LakeFire_dwpgm-n-mobo-c', '格林峰北向', 1597271802,
         '3c506ac7a62932301542a166e94c16ae4f66c7c6307ff72abc3f3b473f365709',
         '零点后一帧已是第 64 秒，不能代入首分钟。', (-56, 0, 64, 120, 184, 600)),
    View('20250107_PalisadesFire_69bravo-e-mobo-c', '69 Bravo 东向', 1736274241,
         '73895a0d8ca8b299269743cd9105fcfc8d01d4c6ea6d2b4ace66ab7abc46f84a',
         '发布方拼图与前 60 秒、后 121 秒两张原片相符。第 181 秒山后可见明显烟迹。',
         (-60, 0, 60, 121, 181, 601)),
    View('20250107_PalisadesFire_dwpgm-s-mobo-c', '格林峰南向', 1736274332,
         '355235b1267b97c7c20f16bc933429c44886317e2fc96f70de8efc3833d98c5a',
         '海面强反光。10:26:32 山脊左侧已有明显褐色烟柱，后续扩大。',
         (-599, -180, -120, -60, 0, 60, 120, 180, 601),
         '5cb1def286622a188c35be1e3aceeb9869106aef7e34d31c3a00bcfb8b9d317f'),
    View('20250107_EatonFire_wilson-s-mobo-c', '威尔逊山南向', 1736303279,
         '96fae7213666b588fb294b5b38e910f576684108b1f9e0706afef86af3537896',
         '右下山口先见橙光，随后有明显上升烟团。相机时间单列，橙光出现不等于首烟。',
         (-603, -183, -123, -62, -2, 57, 118, 178, 598),
         'b41631bdb347f819b109dfdc43690c286eb4b2580d0322c792306c5bb574a1fe'),
)
# Manually transcribed from the embedded clock on these nine original frames.
EATON_CLOCK = (1736302677.579, 1736303103.407, 1736303158.903, 1736303219.736,
               1736303279.502, 1736303338.200, 1736303399.032, 1736303458.798, 1736303879.289)


def acquire(path, url, download, pin):
    if path.exists():
        raw = path.read_bytes()
    elif download:
        with urlopen(url, timeout=40) as response:
            if response.status != 200 or response.geturl() != url:
                raise ValueError('Unexpected response for ' + path.name)
            raw = response.read(8 * 1024 * 1024)
    else:
        raise FileNotFoundError(path)
    if pin is None:  # Keep in memory until the whole camera sequence is verified.
        return raw
    if sha256(raw).hexdigest() != pin:
        raise ValueError('Source changed: ' + path.name)
    if not path.exists():
        store(path, raw)
    return raw


def locations(base, download):
    state = base/'事故核对/州记录/原始记录'
    index = {}
    for year in {s.dispatch[:4] for s in SOURCES}:
        key = 'table' + year
        packet = verify((state/(key+'.json')).read_bytes(), HASHES[key])
        index.update({v['attributes']['OBJECTID']: v['attributes'] for v in packet['features']})
    perimeters = {}
    for name, (ids, pin) in PACKETS.items():
        url = SERVICE + '/query?' + urlencode(dict(objectIds=','.join(map(str, ids)), outFields=FIELDS,
                                                    outSR=4326, returnGeometry='true', f='json'))
        raw = acquire(base/OUT/name, url, download, pin)
        perimeters.update(shapes(verify(raw, pin), ids, index))
    return index, perimeters


def read_view(base, view, labels, cameras, registration, download):
    group = view.group
    online = CDN + group + '/'
    if view.catalog:
        directory = base/OUT/group
        index = acquire(base/OUT/(group+'.html'), online+'index.html', download, view.catalog)
    else:
        directory = base/'样本库/frames'/group
        index = (base/'样本库/catalog'/group/'index.html').read_bytes()
    sequence, pending = [], []
    checksum = sha256()
    for i, t in enumerate(view.offsets):
        stamp = view.onset + t
        file = f'{stamp}_{t:+06}.jpg'
        if (f'>{file}</a>').encode() not in index:
            raise ValueError('Missing frame in HPWREN catalogue: ' + file)
        path = directory/file
        url = online+quote(file)
        raw = acquire(path, url, download and view.catalog, None)
        if not path.exists():
            pending.append((path, raw))
        checksum.update(raw)
        frame = dict(archive_s=t, stamp=stamp, local=datetime.fromtimestamp(stamp, LOCAL).isoformat(),
                     sha256=sha256(raw).hexdigest(), url=url, path=path.relative_to(base).as_posix(),
                     box=labels.get(group+'/'+path.stem))
        if group.startswith('20250107_Eaton'):
            clock = EATON_CLOCK[i]
            frame.update(camera_stamp=clock, camera_s=round(clock-view.onset, 3))
        sequence.append(frame)
    if checksum.hexdigest() != view.pin:
        raise ValueError('Sequence content changed: ' + group)
    for path, data in pending:
        store(path, data)
    first = min((int(k.split('_')[-1]) for k in labels if k.startswith(group+'/')), default=None)
    if first is not None and first not in {r['archive_s'] for r in sequence if r['box']}:
        raise ValueError('Missing earliest published box')
    return dict(group=group, title=view.title, note=view.note, onset=view.onset, frames=sequence,
                first_box_s=first, station=geometry(cameras[group.split('_', 2)[2]], registration))


def resolve(spec, registry, state, rings):
    """Bind by published IDs. Do not collapse similarly named fires, numerals, or shared days."""
    row, = [x for x in registry if x['UniqueFireIdentifier'] == spec.dispatch]
    irwin = incident_id(row['IrwinID'])
    detected = datetime.fromtimestamp(row['FireDiscoveryDateTime']/1000, LOCAL)
    if not (irwin and row['IsValid'] == 1 and not row['CpxID'] and row['IncidentTypeCategory'] == 'WF'
            and row['POOState'] == 'US-CA' and sum(incident_id(x['IrwinID']) == irwin for x in registry) == 1
            and detected.strftime('%Y%m%d') == spec.started[:8]
            and state['FIRE_NAME'] == spec.name.upper() and state['STATE'] == 'CA'
            and state['OBJECTID'] == spec.perimeter and not state['COMPLEX_ID']
            and int(state['INC_NUM']) == int(spec.dispatch.split('-')[-1])):
        raise ValueError('Official incident identity conflict')
    if spec.perimeter == 3312:
        # Named dispatch code printed in the WFIGS title, with a blank historical FRAP IRWIN.
        if state['IRWINID'] is not None or row['IncidentName'] != 'Whittier  CA-LBOR-001770':
            raise ValueError('Unexpected Whittier alias')
    elif incident_id(state['IRWINID']) != irwin:
        raise ValueError('State/federal ID mismatch')
    alarm = date_key(state['ALARM_DATE'])
    if alarm != spec.started[:8] and not (spec.perimeter == 8 and alarm == '20250108'
                                         and detected.astimezone(timezone.utc).strftime('%Y%m%d') == alarm):
        raise ValueError('Unexpected state calendar day')
    points = dict(initial=(row['InitialLatitude'], row['InitialLongitude']),
                  mapped=(row['mapLatitude'], row['mapLongitude']), cal=spec.cal_point)
    alternates = []
    for key in spec.alternates:
        other, = [r for r in registry if r['UniqueFireIdentifier'] == key]
        alternates.append(dict(dispatch=key, irwin=incident_id(other['IrwinID'])))
    return row, dict(name=spec.name, note=spec.note, irwin=irwin, dispatch=spec.dispatch, withheld=alternates,
                     state_id=state['GlobalID'], state_day=alarm, discovery=detected.isoformat(),
                     state_unit=state['UNIT_ID'], cal_started=spec.started, cal_acres=spec.acres,
                     wfigs_acres=row['IncidentSize'], clock_match=detected.strftime('%Y%m%d %H:%M') == spec.started,
                     points={k: point_check(rings, p) if p and None not in p else None for k, p in points.items()},
                     views=[], eligible_for_blind_60s=False)


def guard(events):
    """Fail closed on duplicate or conflicting primaries, held-out aliases, frames and exposures."""
    seen = set()
    for event in events:
        if not event['views']:
            raise ValueError('Missing image evidence')
        keys = [('state_id', event['state_id'])]
        for record in [event, *event['withheld']]:
            keys.extend((key, record[key]) for key in ('irwin', 'dispatch'))
        for view in event['views']:
            keys.append(('view', view['group']))
            station = view['group'].split('_', 2)[2]
            for frame in view['frames']:
                keys.extend([('digest', frame['sha256']), ('exposure', (station, frame['stamp']))])
        for key in keys:
            if not key[1] or key in seen:
                raise ValueError('Duplicate or missing evidence key')
            seen.add(key)


def run(base, download=False):
    raw = base/'事故核对'
    out = base/OUT
    def pinned(path, key):
        return verify(path.read_bytes(), key)
    registry = pinned(raw/'WFIGS-geo/wfigs.json', 'cd6bb481f26b552fc45f42d4ab0e2531f538f2f7767dea1466ea041e4dd5b4e3')
    cameras = pinned(raw/'hpwren-camera-geo.json', '168bd373279625437e508ad39e67a37596b424366b260db4df5703b9fa87e6ca')['by_view']
    labels = pinned(base/'样本库/labels/all_boxes.json', '54c2b65a0981ee0f37c5d1f148d26069ea23818c7499a14eda674bc6d20886af')
    manifest = pinned(base/'样本库/manifest.json', IMAGES)
    known = {x['group']: x for x in pinned(raw/'隔离审计/eligibility.json', GROUPS)['rows']}
    refs = pinned(raw/'一手摄影/evidence.json', 'f945d8aa712f017665d900998a384640b793f5ef32312c3396d200ffade0c8c9')
    for source in refs['sources'][:2]:
        acquire(raw/'一手摄影'/source['name'], source['url'], False, source['sha256'])
    acquire(out/'sparcs.pdf', GUIDE, download, 'cdfe098ab96d8e75b90be8810142fee8e68c107205dfee209a4a33ca4fd359b9')
    listing = acquire(out/'figlib.html', CDN+'index.html', download,
                      '89fdc903cab8d03740a3c76b5d6c9ae1f4df9dd0122ecc1d6eceb9f74f105067')
    mono = acquire(out/(MONO+'.html'), CDN+MONO+'/index.html', download,
                   'cbdc5eaaa954ccd17339fe8e886c21af697fb9da4481490eabdf60bab0683e5f')
    if b'1499546264_+00001.jpg' not in mono or MONO.encode() not in listing:
        raise ValueError('Missing paired monochrome clock')
    state, perimeters = locations(base, download)
    events = []
    for spec in SOURCES:
        row, result = resolve(spec, registry, state[spec.perimeter], perimeters[spec.perimeter])
        for view in VIEWS:
            day, title, _ = view.group.split('_', 2)
            if title.removesuffix('Fire') != spec.name:
                continue
            if day != spec.started[:8] or view.group.encode() not in listing:
                raise ValueError('Image date or archive mismatch')
            data = read_view(base, view, labels, cameras, row, download)
            history = known.get(view.group)
            data['original_isolation'] = history['eligible'] if history else None
            if history:
                matches = {(x['timestamp'], x['sha256']) for x in manifest if x['group'] == view.group}
                if not all((x['stamp'], x['sha256']) in matches for x in data['frames']):
                    raise ValueError('Historical series changed')
            result['views'].append(data)
        if spec.name == 'Palisades':
            proof = {x['sha256'] for x in refs['psnr'] if x['psnr'] > 47}
            signed = {x['sha256'] for v in result['views'] for x in v['frames'] if x['archive_s'] in (-60, 121)}
            if len(proof) != 2 or not proof <= signed:
                raise ValueError('Publisher comparison does not support these photos')
        events.append(result)
    guard(events)
    if sum(len(e['views']) for e in events) != len(VIEWS):
        raise ValueError('Orphan view')
    ledger = dict(scope='research_only', events=events, guide=GUIDE, paired_monochrome=MONO,
                  first_smoke_validated=0, new_blind_events=0)
    store(out/'历史火情影像核对.html', gallery(events))
    return save(out/'事件与画面.json', ledger)


def gallery(events):
    chunks = ['''<!doctype html><html lang="zh-CN"><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; img-src 'self' file:; style-src 'unsafe-inline'">
<title>历史火情影像核对</title>
<style>body{max-width:1210px;margin:24px auto;padding:0 18px;background:#f5f8f9;color:#173741;font:16px/1.5 sans-serif}
a{color:#075d56} nav{display:flex;gap:14px;flex-wrap:wrap}section{background:white;border-radius:12px;padding:14px 18px;margin:20px 0}
h1,h2,h3{margin:6px 0}p{margin:6px 0 12px}div{display:grid;grid-template-columns:repeat(auto-fit,minmax(min(100%,294px),1fr));gap:10px}
img{width:100%;display:block;margin:4px 0}small{display:block;color:#627478}article{padding-bottom:10px}b{color:#963d03}</style>
<h1>历史火情影像核对</h1><p>按火场合并机位。时间均为加州当地时间，秒数按各镜头档案起点计算。点图查看原片。</p><nav>''']
    for event in events:
        name = escape(event['name'])
        chunks.append(f'<a href="#{name}">{name}</a>')
    chunks.append('</nav>')
    for e in events:
        name = escape(e['name'])
        chunks.append(f'<section id="{name}"><h2>{name} · {e["cal_started"][:8]}</h2>'
                      f'<p>机构发现时间 {e["discovery"][11:19]} · 消防部门公布时间 {e["cal_started"][9:]}<br>{escape(e["note"])}</p>')
        for view in e['views']:
            chunks.append(f'<h3>{escape(view["title"])}</h3><p>{escape(view["note"])}</p><div>')
            for f in view['frames']:
                path = quote('../'+f['path'])
                box = '<b>有公开标注</b>' if f['box'] else ''
                clock = (datetime.fromtimestamp(f['camera_stamp'], LOCAL).isoformat(timespec='milliseconds')[11:23]
                         if 'camera_stamp' in f else '')
                clock = f'机内 {clock}' if clock else ''
                chunks.append(f'<article>{f["local"][11:19]}　{f["archive_s"]:+d} 秒　{box}'
                              f'<a href="{path}"><img alt="{name} {f["archive_s"]:+d} 秒" src="{path}"></a>'
                              f'<small>{clock}</small></article>')
            chunks.append('</div>')
        chunks.append('</section>')
    chunks.append('<footer>Data courtesy of HPWREN, University of California San Diego. '
                  '研究复核使用。<a href="sparcs.pdf#page=20">查看 Palisades 应急图编号</a></footer></html>')
    return ''.join(chunks).encode()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('base', type=Path)
    parser.add_argument('--download', action='store_true', help='fetch missing public additions only')
    args = parser.parse_args()
    os.umask(0o077)
    print(run(args.base, args.download))


if __name__ == '__main__':
    main()
