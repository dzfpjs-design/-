"""Read-only review of cross-file camera windows, with one copy of each capture."""
from collections import defaultdict
from dataclasses import dataclass
from functools import lru_cache
import hmac
import json
from pathlib import Path

from scripts.fire_archive_clips import read
from scripts.fire_blind_archive import Archive, Clip
from scripts.fire_blind_infer import check, digest
from scripts import fire_blind_server as server
from scripts.fire_boundary_archive import PLAN, select, times

INVENTORY = '33a7e93eb6b4c9f8cfabcdf649a83f434139a77bd8cc4890f05320a9b7162c7f'
FOLDER = '跨段火场原始录像-0223'


def merge(rows):
    """A registration is a search cue. Combine overlapping spans from the same view."""
    by_camera = defaultdict(list)
    for row in rows:
        by_camera[row['camera']].append(row)
    for camera, batch in sorted(by_camera.items()):
        result = []
        for row in sorted(batch, key=lambda w:(w['epochs'][0],w['uid'])):
            frames = [(p['stem'],i) for p in row['parts'] for i in range(p['start'],p['stop'])]
            stamps = dict(zip(row['epochs'], frames, strict=True))
            check(len(stamps) == len(frames) and sorted(stamps) == row['epochs'])
            if not result or max(result[-1]['frames']) < row['epochs'][0]:
                result.append(dict(block=row['block'], frames={}, ids=[]))
            current = result[-1]
            check(current['block'] == row['block'])
            for epoch, pos in stamps.items():
                check(current['frames'].setdefault(epoch,pos) == pos, 'Conflicting clock association')
            current['ids'].append(row['uid'])
        for item in result:
            clocks = sorted(item['frames'])
            positions = [item['frames'][t] for t in clocks]
            check(all(b//60-a//60 == 1 for a,b in zip(clocks,clocks[1:])))
            check(len(set(positions)) == len(positions))
            yield dict(camera=camera, block=item['block'], ids=item['ids'],
                       epochs=clocks, positions=positions)


@lru_cache(maxsize=1)
def _reader():
    # The outer Frames dispatches verified_frame. Use its original byte checks and JPEG
    # conversion for each underlying movie. Keep the decoder out of worker serialization.
    return server.Frames()


@dataclass(frozen=True)
class Window:
    digest: str
    epochs: tuple
    frames: tuple

    def verified_frame(self, index):
        check(type(index) is int and 0 <= index < len(self.epochs))
        clip, local = self.frames[index]
        check(clip.epochs[local] == self.epochs[index])
        return _reader().get(clip, local)


def windows(root, verify_bytes=True):
    target = root/FOLDER
    server.private_folder(target)
    raw = json.loads(read(target/'inventory.json', INVENTORY))
    plan = json.loads(read(target/'plan.json', PLAN))
    index = {x['uid']:x for x in plan['rows']}
    check(raw['plan'] == PLAN and raw['acceptance'] is raw['field_evidence'] is raw['training'] is False)
    clips, rows = {}, []
    for w in raw['windows']:
        for p in w['parts']:
            stem = p['stem']
            pins = raw['media'][stem]['files']
            check(pins['mp4'] == p['sha256'])
            if stem not in clips:
                media = target/(stem+'.mp4')
                clock = target/(stem+'.txt')
                check(not media.is_symlink() and not clock.is_symlink() and media.is_file())
                if verify_bytes:
                    read(media, pins['mp4'])
                epochs = times(stem,read(clock,pins['txt']),full=stem not in raw['original_rejections'])
                clips[stem] = Clip(media,pins['mp4'],tuple(epochs))
        record = index.pop(w['uid'])
        check(select(record, clips) == {k:w[k] for k in ('source','parts','epochs')})
        rows.append(dict(w,camera=record['view']['camera']))
    check(index.keys() == raw['omitted'].keys())
    for item in merge(rows):
        frames = tuple((clips[k],i) for k,i in item['positions'])
        identity = digest([INVENTORY, item, sorted({clip.digest for clip,_ in frames})])
        yield item, Window(identity, tuple(item['epochs']), frames)


BINDING = 'd64ddbac8511a2f3a6029436719c5d67beee26e9bae388a1bae048856aa7a7b8'
SHAPE = (60,16)


class BoundaryArchive(Archive):
    """Only this pinned second collection may use the cross-file review path."""


def load_windows(root, key, verify_bytes=True):
    check(type(key) is bytes and len(key) == 32)
    def opaque(label):
        return hmac.new(key, label.encode(), 'sha256').hexdigest()[:32]
    clips, cases, identities = {}, [], []
    for item, window in windows(root, verify_bytes):
        cid = opaque('boundary:'+window.digest)
        group = opaque('linked:'+item['block'])
        identities.append(window.digest)
        clips[cid] = window
        cases.append(dict(id=cid, group=group, times=[t-window.epochs[0] for t in window.epochs]))
    check(digest([INVENTORY,identities]) == BINDING and len(cases) == len(clips)
          and (len(cases),len({x['group'] for x in cases})) == SHAPE, 'Changed cross-file inputs')
    cases.sort(key=lambda c:c['id'])
    return BoundaryArchive(dict(seal=digest([BINDING,cases]), cases=cases), clips)


def main():
    import argparse
    import os
    import secrets
    os.umask(0o077)
    parser = argparse.ArgumentParser(description='跨段录像独立复核')
    parser.add_argument('action', choices=('check','init','serve','backup','export'))
    parser.add_argument('--root', type=Path, required=True)
    parser.add_argument('--state', type=Path)
    parser.add_argument('--output', type=Path)
    parser.add_argument('--port', type=int, default=0)
    args = parser.parse_args()
    if args.action != 'check' and not args.state:
        parser.error('请指定复核目录')
    state = args.state
    if args.action in ('check','init'):
        key = secrets.token_bytes(32)
    else:
        server.private_folder(state)
        key = (state/'mapping').read_bytes()
    archive = load_windows(args.root, key, verify_bytes=args.action!='serve')
    if args.action == 'check':
        print('已核对录像与原始拍摄时刻',len(archive.clips))
    elif args.action == 'init':
        server.provision(state,key,archive)
        print('已建立独立复核档案')
    else:
        store = server.reopen(state, archive)
        if args.action == 'serve':
            import av
            from PIL import Image
            with server.ReviewServer(archive,store,server.credentials(state),args.port) as http:
                print('http://'+http.host+'/',flush=True)
                try:
                    http.serve_forever()
                except KeyboardInterrupt:
                    pass
        elif not args.output:
            parser.error('请指定新的保存位置')
        elif args.action == 'backup':
            restored = server.provision(args.output,key,archive,store)
            check(restored.export() == store.export(), '复核期间记录已更新，请另存一份新的备份')
            print('复核档案已备份')
        else:
            server.publish(args.output,json.dumps(archive.snapshot(store),allow_nan=False).encode())
            print('复核档案已导出')


if __name__ == '__main__':
    main()
