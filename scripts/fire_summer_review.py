"""Offline HPWREN extension. Keep public registration data, reviewer IDs and predictions separate."""
import argparse
from concurrent.futures import ProcessPoolExecutor, as_completed
from dataclasses import dataclass
from hashlib import sha256
import hmac
import json
from multiprocessing import get_context
import os
from pathlib import Path
import re
import secrets

from scripts import fire_blind_infer as infer, fire_blind_server as server
from scripts import fire_boundary_archive as media, fire_summer_registry as registry
from scripts import fire_incident_units as units
from scripts import fire_summer_audit as audit, fire_summer_intake as intake
from scripts.fire_blind_infer import check, digest, encode, freeze
from scripts.fire_boundary_review import BoundaryArchive, Window, merge

# Source of the read-only registrar supplied with the already committed index.
# A new run must always attest the installed sources, never this historical one.
ORIGINAL_REVIEW = '3b18b9a3a37c1c3881c0134ec1e97144cd2a98e7eedda7e7a54a560fd95aa510'


@dataclass(frozen=True)
class SummerArchive(BoundaryArchive):
    binding: str


def _isolated(*paths):
    roots = []
    for path in paths:
        if path is not None:
            check(path.resolve() == path.absolute(), 'Linked location')
            check(all(not path.resolve().is_relative_to(other) and not other.is_relative_to(path.resolve())
                      for other in roots), 'Separate source, review, inference and destination')
            roots.append(path.resolve())


def _regular(path):
    check(path.is_file() and not path.is_symlink() and path.stat().st_nlink == 1, 'Linked or missing file')
    return path


def windows(root, inventory_sha256):
    """Recreate selections from native receipt clocks, including every omitted registration."""
    _isolated(root)
    server.private_folder(root)
    check(inventory_sha256 == audit.INVENTORY, 'Wrong collection inventory')
    raw = units.locked(_regular(root/'inventory.json'), audit.INVENTORY)
    check(raw['plan'] == intake.PLAN, 'Wrong selection plan')
    plan = units.locked(_regular(root/'plan.json'), intake.PLAN)
    for record in (raw, plan):
        check(record['acceptance'] is record['training'] is record['field_evidence'] is False
              and record.get('independent_fires') is None, 'Not an offline collection')
    check(plan['registry'] == registry.REGISTRY and plan['rows'] and raw['windows'])
    index = {}
    for row in plan['rows']:
        view = row['view']
        check(isinstance(row['uid'], str) and row['uid'] and row['uid'] not in index)
        check(type(row['reported']) is int and re.fullmatch(r'[a-zA-Z0-9]+-[nesw]-mobo-c', view['camera']))
        expected = registry.parts(view['camera'], row['reported'])
        check(encode(view['parts']) == encode(expected), 'Wrong camera or observation period')
        index[row['uid']] = row

    # Never construct a path from an unchecked inventory field. Recompute every
    # receipt, including partial-file recovery and rejected source records.
    for stem in media.sources(plan):
        for ext in ('.txt','.mp4','.json','.window.json'):
            path = root/(stem+ext)
            if path.exists() or path.is_symlink():
                _regular(path)
    receipts, clips, recovery = media.media_inventory(root, plan, set())
    check(receipts == raw['media'] and recovery == raw['original_rejections'], 'Changed file receipts')
    selected = {}
    for row in raw['windows']:
        uid = row['uid']
        check(uid in index and uid not in selected and isinstance(row['block'], str) and row['block'])
        check(row.get('first_visible') is None and row.get('visible_smoke') is None)
        selected[uid] = row
    check(index.keys()-selected.keys() == raw['omitted'].keys(), 'Inconsistent omissions')
    rows = []
    for uid, original in index.items():
        chosen = registry.select(original, clips)
        if uid not in selected:
            check(chosen is None, 'Complete window omitted')
            continue
        row = selected[uid]
        check(chosen and encode(chosen) == encode({k:row[k] for k in ('source','parts','epochs')}),
              'Window does not match the native recording')
        rows.append(dict(row, camera=original['view']['camera']))
    for item in merge(rows):
        frames = tuple((clips[k],i) for k,i in item['positions'])
        identity = digest(['summer-v1', inventory_sha256, item, sorted({clip.digest for clip,_ in frames})])
        yield item, Window(identity, tuple(item['epochs']), frames)


def load_windows(root, key, inventory_sha256):
    check(type(key) is bytes and len(key) == 32)
    def alias(kind, value):
        return hmac.new(key, encode(['summer-v1', inventory_sha256, kind, value]), 'sha256').hexdigest()[:32]

    clips, cases, groups = {}, [], set()
    for item, window in windows(root, inventory_sha256):
        cid = alias('clip',window.digest)
        group = alias('group',item['block'])
        groups.add(item['block'])
        clips[cid] = window
        cases.append(dict(id=cid, group=group, times=[t-window.epochs[0] for t in window.epochs]))
    check(len(cases) == len(clips) > 0 and len(groups) == len({c['group'] for c in cases}))
    binding = digest(['summer-v1', inventory_sha256, sorted(clip.digest for clip in clips.values())])
    cases.sort(key=lambda c:c['id'])
    return SummerArchive(dict(seal=digest([binding,cases]), cases=cases), clips, binding)


def _sources(receipt=None):
    files = (
        'fire_summer_review.py','fire_summer_registry.py','fire_boundary_review.py',
        'fire_boundary_archive.py','fire_blind_commit.py','fire_blind_archive.py')
    historical = receipt == audit.RECEIPT
    if not historical:
        files += ('fire_summer_intake.py','fire_summer_audit.py')
    return {name: (ORIGINAL_REVIEW if historical and name=='fire_summer_review.py'
                   else sha256(Path(__file__).with_name(name).read_bytes()).hexdigest())
            for name in files}


def _plan(archive, seqs, public, recipe, *, receipt=None):
    from scripts import fire_blind_commit as seal
    seal.PublicKey(public)
    units.fields(recipe, 'arms weights thresholds sources versions provider')
    units.fields(recipe['versions'], 'cv2 numpy ort pillow av libav')
    check(recipe['arms'] == list(infer.ARMS) and recipe['weights'] == units.WEIGHTS
          and recipe['thresholds'] == [.9,.5] and recipe['provider'] == 'cpu'
          and all(units.pin(s) for s in recipe['sources'].values())
          and _sources(receipt).items() <= recipe['sources'].items(), 'Changed comparison recipe')
    return dict(archive=archive.binding, recipe=recipe, inputs=[s.identity() for s in seqs],
                public=public.hex(), version=2, capacity=seal.CAPACITY,
                field_evidence=False, acceptance=False, training=False)


def _runtime():
    recipe = infer.recipe(True)
    recipe['sources'].update(_sources())
    return recipe


def commit(archive, folder, models, workers):
    """Only new collection inputs. Use the existing model workers and sealed checkpoint format."""
    from scripts import fire_blind_commit as seal
    check(type(workers) is int and 1 <= workers <= 8 and isinstance(archive,SummerArchive))
    public = seal.read(folder/'public.key')
    seqs = seal.sequences(archive)
    plan = _plan(archive, seqs, public, _runtime())
    run = freeze(folder/'plan.json',plan)
    sealed = seal.checkpoint(folder, seqs, run)
    todo = [s for s in seqs if s.key not in sealed]
    print(f'已封存 {len(sealed)}/{len(seqs)}', flush=True)
    if todo:
        with ProcessPoolExecutor(max_workers=workers, mp_context=get_context('spawn'),
                                 initializer=infer.init, initargs=(models,)) as pool:
            tasks = {pool.submit(seal._predict, s, run, public):s for s in todo}
            for count, job in enumerate(as_completed(tasks), len(sealed)+1):
                seal.record(folder,tasks[job],run,job.result())
                print(f'已封存 {count}/{len(seqs)}',flush=True)
    check(_plan(archive,seqs,public,_runtime()) == plan,'Runtime or sources changed')
    packets = seal.checkpoint(folder,seqs,run)
    check(len(packets)==len(seqs),'Missing packets')
    return freeze(folder/'index.json',dict(run=run,packets=packets))


def verify(archive, folder, receipt):
    from scripts import fire_blind_commit as seal
    check(isinstance(archive,SummerArchive))
    index = seal.read(folder/'index.json')
    check(sha256(index).hexdigest() == units.pin(receipt), 'Different sealed index')
    run = units.pin(json.loads(index)['run'])
    raw = seal.read(folder/'plan.json')
    check(sha256(raw).hexdigest() == run, 'Changed sealed plan')
    seqs = seal.sequences(archive)
    # The index and its run digest were checked above. Only that exact frozen
    # index can vouch for the registrar used before intake pins were promoted.
    plan = _plan(archive,seqs,seal.read(folder/'public.key'),json.loads(raw)['recipe'],receipt=receipt)
    check(encode(plan) == raw, 'Different media, protocol or permissions')
    packets = seal.checkpoint(folder,seqs,run)
    check(len(packets) == len(seqs) and index == encode(dict(run=run,packets=packets)))


def provision(state, key, archive, inventory, source=None):
    store = server.provision(state,key,archive,source)
    server.publish(state/'collection',encode(['summer-v1',inventory,archive.binding]))
    return store


def main():
    os.umask(0o077)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action', choices=('check','init','serve','backup','export','run','verify'))
    parser.add_argument('--root', type=Path, required=True)
    parser.add_argument('--inventory-sha256', required=True)
    for name in ('state','output','sealed','models'):
        parser.add_argument('--'+name, type=Path)
    parser.add_argument('--workers', type=int, choices=range(1,9), default=2)
    parser.add_argument('--receipt')
    parser.add_argument('--port', type=int, default=0)
    args = parser.parse_args()
    action, state, pin = args.action, args.state, units.pin(args.inventory_sha256)
    _isolated(args.root, state, args.sealed, args.output)
    check(pin==audit.INVENTORY,'Wrong collection inventory')
    if action in ('run','verify'):
        if not args.sealed or (action=='run' and not args.models) or (action=='verify' and not args.receipt):
            parser.error('请指定独立推理目录，以及模型目录或封存回执')
        if state or args.output:
            parser.error('推理与核验不读取复核记录')
        archive = load_windows(args.root,bytes(32),pin)
        if action == 'run':
            print('封存回执',commit(archive,args.sealed,args.models,args.workers))
        else:
            verify(archive,args.sealed,args.receipt)
            print('已核对封存记录',len(archive.clips))
        return

    if action != 'check' and not state:
        parser.error('请指定独立复核目录')
    if action in ('backup','export') and not args.output:
        parser.error('请指定新的保存位置')
    if action in ('check','init'):
        key = secrets.token_bytes(32)
    else:
        server.private_folder(state)
        tag = json.loads(_regular(state/'collection').read_bytes())
        check(tag[:2] == ['summer-v1',pin], 'Different review collection')
        mapping = _regular(state/'mapping')
        check(not mapping.stat().st_mode & 0o077)
        key = mapping.read_bytes()
    archive = load_windows(args.root,key,pin)
    if action == 'check':
        print('已核对录像与原始拍摄时刻',len(archive.clips),archive.binding)
    elif action == 'init':
        provision(state,key,archive,pin)
        print('已建立独立复核档案')
    else:
        check(tag == ['summer-v1',pin,archive.binding])
        _regular(state/'review.sqlite')
        store = server.reopen(state,archive)
        if action == 'serve':
            import av
            from PIL import Image
            with server.ReviewServer(archive,store,server.credentials(state),args.port) as http:
                print('http://'+http.host+'/',flush=True)
                try:
                    http.serve_forever()
                except KeyboardInterrupt:
                    pass
        elif action == 'backup':
            restored = provision(args.output,key,archive,pin,store)
            check(restored.export() == store.export(), '复核期间记录已更新，请另存备份')
            print('复核档案已备份')
        else:
            server.private_folder(args.output.parent)
            server.publish(args.output,encode(archive.snapshot(store)))


if __name__ == '__main__':
    main()
