"""Review originally missed cases using sealed predictions, without publishing an alarm."""
from datetime import datetime
from html import escape
from pathlib import Path
import argparse
import os
from tempfile import NamedTemporaryFile
from urllib.parse import unquote

from scripts import fire_motion_verify as audit
from scripts.fire_motion_report import clips,photos,replay,read
from scripts.fire_onset import fingerprint,serialize,require


def matching(box,truth):
    x,y=(box[0]+box[2])/2,(box[1]+box[3])/2
    return any(l<=x<=r and t<=y<=b for l,t,r,b in truth)


def select(root):
    folder=root/clips.HOME/'replay'
    pins={p:clips.source.file_sha(folder/(p+'.json')) for p in replay.PARTS}
    require(fingerprint(serialize(pins))==audit.PREDICTIONS,'Unknown predictions')
    scores={r['key']:r for p in ('timeline','fresh','extra') for r in read(folder/(p+'.json'),pins[p])['rows']}
    cut=read(root/clips.HOME/'fit/selected.json',replay.SELECTED)['calibration']['cutoff']
    cases=[]
    for g in read(root/'高敏烟雾/first-minute.json',audit.report.SILENT)['groups']:
        if g['state']!='silent':
            continue
        matches={k:False for k in replay.TRIALS}
        frames=[]
        for r in g['frames']:
            pair=scores[r['key']]
            path=(root/clips.HOME/unquote(r['src'])).resolve()
            require(path.is_relative_to(root) and clips.source.file_sha(path)==r['key'],'Unknown frame')
            for key,item in pair['scores'].items():
                if matching(item['box'],r['truth']):
                    matches[key]=True
            mark=pair['scores'].get('ordered')
            require(not mark or mark['score']<=cut,'A firing result needs a separate view')
            frames.append(dict(r,box=mark['box'] if mark else None))
        cases.append(dict(group=g['group'],matches=matches,frames=frames))
    return cases


def pct(n):
    return f'{100*n:.4f}%'


def mark(box,name):
    l,t,r,b=box
    return f'<i class="{name}" style="left:{pct(l)};top:{pct(t)};width:{pct(r-l)};height:{pct(b-t)}"></i>'


def panel(frame):
    labels=''.join(mark(b,'truth') for b in frame['truth'])
    if frame['box']:
        box=frame['box']
        labels+=mark(box,'model')
        status='中心在标注内' if matching(box,frame['truth']) else '中心偏离'
    else:
        status='缺少可靠时序'
    return (f'<figure><figcaption>起点 +{frame["seconds"]} 秒 · {status}</figcaption>'
            f'<a target="_blank" rel="noopener" href="{escape(frame["src"])}">'
            f'<img src="{escape(frame["src"])}" alt="档案原片">{labels}</a></figure>')


def render(cases):
    totals=[sum(g['matches'][k] for g in cases) for k in replay.TRIALS]
    cards=[]
    for g in sorted(cases,key=lambda g:not g['matches']['ordered']):
        date=datetime.strptime(g['group'][:8],'%Y%m%d').strftime('%Y-%m-%d')
        frames=''.join(panel(r) for r in g['frames'])
        status='有低分线索' if g['matches']['ordered'] else '未找到烟羽中心'
        cards.append(f'<article><h2>{date}　{escape(photos.site(g["group"]))}　{status}</h2><section>{frames}</section></article>')
    return (PAGE+f'<h1>首分钟漏检的 {len(cases)} 组原片</h1>'
            f'<p>预测框中心落入标注的组数　<b>连续帧 {totals[0]}</b>　逆序 {totals[1]}　静态 {totals[2]}</p>'
            '<p>全部低于提示门槛或缺少可用历史。下方显示各帧的最高分位置，点击画面打开原图。</p>'
            '<input id="show" type="checkbox" checked><label for="show">显示标记 · 黄框为标注，蓝框为连续帧预测，白点为预测中心</label>'
            '<main>'+''.join(cards)+'</main>'
            '<footer>Data courtesy of HPWREN, University of California San Diego (https://www.hpwren.ucsd.edu/). '
            'HPWREN data are not intended to be used as a decision-making tool, or as a replacement for such tools. '
            '© The Regents of the University of California. CC BY-NC 4.0. 归档图片加注定位框，仅供离线研究。</footer></body></html>')


PAGE="""<!DOCTYPE html><html lang="zh-CN"><meta charset="utf-8"><title>连续帧首烟核对</title>
<meta name="viewport" content="width=device-width,initial-scale=1">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; img-src file: 'self'; style-src 'unsafe-inline'">
<style>
*{box-sizing:border-box}body{font:15px/1.5 system-ui,sans-serif;background:#f1f6f7;color:#18383a;max-width:1400px;margin:auto;padding:1.5vw}
article{background:white;padding:14px;border-radius:10px;margin:16px 0}h1{font-size:23px}h2{font-size:16px;margin:0 0 7px}p{margin:8px 0}
section{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:12px}figure{margin:0}figcaption,footer{color:#47626c;font-size:13px}
a,img{display:block;position:relative;width:100%}i{position:absolute;pointer-events:none;outline:2px solid #ffcf32;box-shadow:0 0 0 3px #0006}
.model{outline:2px dashed #38f6ff}.model:after{content:"";position:absolute;left:50%;top:50%;width:5px;height:5px;border-radius:50%;background:white;box-shadow:0 0 1px 1px #133;transform:translate(-50%,-50%)}
input:not(:checked)~main i{display:none}footer{overflow-wrap:anywhere}@media(max-width:660px){section{grid-template-columns:1fr}}
</style><body>"""


if __name__=='__main__':
    os.umask(0o077)
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('root',type=Path)
    root=parser.parse_args().root.resolve()
    folder=root/clips.HOME
    cases=select(root)
    print('centered',*(sum(g['matches'][k] for g in cases) for k in replay.TRIALS))
    with NamedTemporaryFile(dir=folder,delete=False) as temp:
        temp.write(render(cases).encode())
        temp.flush()
        os.fsync(temp.fileno())
    os.replace(temp.name,folder/'首烟漏检原图核对.html')
