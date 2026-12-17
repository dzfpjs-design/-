"""Build local side-by-side original imagery and localization results. No online dependencies."""
from collections import defaultdict
from pathlib import Path
from urllib.parse import quote
import argparse

from scripts import fire_lens_results as results, fire_lens_score as audit
from scripts.fire_onset import serialize, read, require
from scripts.fire_onset_rank import iou
from scripts.fire_plume_inputs import file_sha


def scene(root,item):
    src=(root/item['file']).resolve()
    require(src.is_relative_to(root) and file_sha(src)==item['key'],'Bad local image')
    return dict(src=quote(str(src.relative_to(root))),size=item['size'])


def views(root,folder):
    scores=results.evaluate(root,folder)
    logs=results.review(root,folder)
    samples,labels=audit.load_pairs(folder/'replay')
    controls=audit.matched(labels)
    captures={item['key']:item for item,_ in samples}
    aligned={r['key']:r for part in ('timeline','fresh','extra') for r in logs[part]}
    groups=defaultdict(list)
    for key,rows in controls.items():
        v=aligned[key]
        pos,earlier=sorted(rows,key=lambda r:-r['seconds'])
        past=aligned[earlier['key']]
        require(pos['boxes']==v['truth'] and pos['group']==v['group']==past['group']
                and pos['seconds']==v['seconds'] and earlier['seconds']==past['seconds']
                and past['stamp']<v['stamp'] and captures[key]['size']==captures[earlier['key']]['size'],
                'Originals or clock do not match')
        marks={name:dict(box=v[name],overlaps=[iou(v[name],t) if v[name] else 0 for t in v['truth']])
               for name in results.POLICIES}
        groups[v['group']].append(dict(now=scene(root,captures[key]),past=scene(root,captures[earlier['key']]),
                seconds=v['seconds'],ago=v['stamp']-past['stamp'],truth=v['truth'],marks=marks))
    display=[]
    for group,frames in sorted(groups.items()):
        name=group.split('_')[-1].split('-')
        orientation={'n':'北','e':'东','s':'南','w':'西'}.get(name[1],name[1].upper())
        display.append(dict(day=f'{group[:4]}-{group[4:6]}-{group[6:8]}',
                camera=name[0].upper()+' · '+orientation,frames=sorted(frames,key=lambda f:f['seconds'])))
    metrics={}
    for k,v in scores.items():
        row=v['all']
        hits=sum(any(max(f['marks'][k]['overlaps'])>=.5 for f in g['frames']) for g in display)
        require(hits==row['early_hit'] and len(display)==row['early_views']
                and sum(len(g['frames']) for g in display)==row['early_frames'],'Different visual tally')
        metrics[k]=[f"{hits} / {len(display)}",f"{row['hit']} / {row['views']}",
                    f"{row['prior']} / {row['pre']}",str(sum(d['added'] for d in v['days'].values()))]
    return dict(groups=display,metrics=metrics)


def render(root,folder):
    payload=serialize(views(root,folder)).decode().replace('<',r'\u003c')
    template=Path(__file__).with_suffix('.html').read_text()
    require(template.count('/*DATA*/')==1,'Invalid template')
    file=root/'首分钟烟羽定位核对.html'
    tmp=file.with_suffix('.partial')
    tmp.write_text(template.replace('/*DATA*/',payload),encoding='utf-8')
    tmp.replace(file)
    print(file_sha(file))


if __name__=='__main__':
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('root',type=Path)
    p.add_argument('dest',type=Path)
    arg=p.parse_args()
    render(arg.root.resolve(),arg.dest)
