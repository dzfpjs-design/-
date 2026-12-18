"""Select one checkpoint on held-out dates with a fixed cost for triggering on background."""
import argparse
import math
import os
from pathlib import Path

import numpy as np
import torch

from scripts import fire_sprout_train as fit
from scripts.fire_onset import fingerprint, require, read
from scripts.fire_onset_rank import iou

data = fit.data
model = fit.model
TRAINED = '4ef8c4a7ba10198fa99a558d82691e2218f1976c4a0ed1be12e5a0fae3cbf8f4'
METHODS = ('guided','local','detector_only','change_only')
LIMITS = dict(quiet=0,review=2)
PRIMARY = 'guided_quiet'


def network(root,epoch):
    folder = root/data.HOME/'fit'
    training = read(folder/'trained.json',TRAINED)
    spec = read(folder/'config.json',training['protocol'])
    require(all(spec[k]==v for k,v in fit.protocol().items()),'Code or training changed')
    params = fit.restore(folder,epoch,training['protocol'],training['rounds'][str(epoch)])
    net = model.Finder()
    net.load_state_dict(params['weights'])
    return net.eval().to('mps')


def best(row,values):
    scores = dict.fromkeys(METHODS)
    def add(k,conf,b):
        if scores[k] is None or conf>scores[k]['value']:
            scores[k] = dict(value=conf,box=b)

    for region,output in zip(row['regions'],values,strict=True):
        typ = region['kind']
        require(typ in ('detector','change'),'Reference crop in evaluation')
        box = model.location(region['rect'],output)
        if box is None:
            continue
        confidence = float(output[0])
        support = region['score'] if typ=='detector' else 0.
        # Evidence is local to this detector proposal, never the highest score elsewhere.
        if max(abs(output[1]-.5),abs(output[2]-.5))>.20:
            support = 0.
        add('local',confidence,box)
        combined = confidence+.65*math.log1p(100.*support)
        add('guided',combined,box)
        add(typ+'_only',combined,box)
    return scores


@torch.inference_mode()
def inference(net,tiles):
    if not len(tiles):
        return np.empty((0,5))
    outputs = []
    for start in range(0,len(tiles),96):
        block = np.array(tiles[start:start+96],copy=True,order='C')
        out = net(torch.from_numpy(block).to('mps'))
        outputs.append(model.decode(out.cpu().numpy()))
    return np.concatenate(outputs)


def batch(net,rows,tiles):
    out = inference(net,tiles)
    results = []
    cursor = 0
    for row in rows:
        size = len(row['regions'])
        scores = best(row,out[cursor:cursor+size])
        results.append(dict(key=row['key'],state=row['state'],scores=scores))
        cursor += size
    require(cursor==len(out),'Shifted regions')
    return results


def threshold(rows):
    result = {}
    for method in METHODS:
        controls = sorted([r[method]['value'] for tag,r in rows if not tag.get('box')
                           and r[method] is not None],reverse=True)
        require(len(controls)>max(LIMITS.values()),'Insufficient validation background')
        for name,n in LIMITS.items():
            limit = controls[n]
            summary = dict(early=0,all_hits=0,small=0,background=0,marked=0,first=0,tiny=0,controls=0)
            for tag,scores in rows:
                hit = scores[method]
                box = hit['box'] if hit and hit['value']>limit else None
                truth = tag.get('box')
                if not truth:
                    summary['controls'] += 1
                    summary['background'] += int(bool(box))
                    continue
                summary['marked'] += 1
                good = iou(box,truth)>=.5
                summary['all_hits'] += int(good)
                if tag['t']<=60:
                    summary['early'] += int(good)
                    summary['first'] += 1
                    w,h = tag['size']
                    x,y,u,v = truth
                    if max((u-x)*w,(v-y)*h)<=48:
                        summary['tiny'] += 1
                        summary['small'] += int(good)
            require(summary['background']<=n,'Unexpected calibration load')
            result[method+'_'+name] = dict(method=method,threshold=limit,**summary)
    return result


def apply(scores,settings):
    result = {}
    for key,config in settings.items():
        item = scores[config['method']]
        result[key] = item['box'] if item and item['value']>config['threshold'] else None
    return result


def config():
    return dict(trained=TRAINED,code=fingerprint(Path(__file__).read_bytes()),primary=PRIMARY,
                limits=LIMITS,methods=list(METHODS))


def priority(settings):
    quiet = settings[PRIMARY]
    review = settings['guided_review']
    return (quiet['early'],quiet['small'],quiet['all_hits'],review['early'],review['small'],
            review['all_hits'])


def calibrate(root):
    data.clips.init()
    torch.set_num_threads(2)
    plan = fit.metadata(root)
    dest = root/data.HOME/'select'
    pin = data.seal(dest/'protocol.json',config())
    held = [(tag,m,img) for part in fit.PINS for zone,tag,m,img in fit.samples(root,plan,part)
            if zone=='calibration']
    require(len({m['key'] for _,m,_ in held})==len(held),'Repeated calibration view')
    tiles = np.concatenate([img for _,_,img in held])
    table = [m for _,m,_ in held]
    choices = {}
    for epoch in fit.CHECKS:
        records = batch(network(root,epoch),table,tiles)
        source = data.seal(dest/f'round-{epoch}.json',dict(epoch=epoch,plan=pin,records=records))
        labels = []
        for (tag,row,_),rec in zip(held,records,strict=True):
            require(row['key']==rec['key'],'Wrong observation')
            labels.append((tag,rec['scores']))
        settings = threshold(labels)
        choices[str(epoch)] = dict(epoch=epoch,source=source,settings=settings)
        print(epoch,priority(settings),flush=True)
    chosen = max(choices.values(),key=lambda x:priority(x['settings']))
    print(chosen['epoch'],chosen['settings'][PRIMARY],flush=True)
    print(data.seal(dest/'decision.json',dict(protocol=pin,selected=chosen['epoch'],choices=choices)))


if __name__=='__main__':
    os.umask(0o077)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('root',type=Path)
    calibrate(parser.parse_args().root.resolve())
