"""Freeze all same-image plume predictions before reading the historical outcomes."""
import argparse
from collections import Counter
from pathlib import Path
import os

import numpy as np

from scripts import fire_plume_calibrate as fit, fire_motion_verify
from scripts.fire_onset import read,require,fingerprint,serialize

source = fit.source
maps = source.maps
CALIBRATION = '0092d6c6288bbfbedfdefc39fb1e634fdec9e25e17c01eab9047c7297e6d9ab7'
PRIMARY = 'joint_review'


def predict(top,settings):
    result = {}
    for choice,mode in settings.items():
        method = mode['method']
        peak = top[method]
        send = peak is not None and peak[method]>mode['cutoff']
        result[choice] = fit.extent(peak['box'],mode['scale']) if send else None
        if choice==PRIMARY:
            result['joint_original_extent'] = peak['box'] if send else None
            result['joint_detector_extent'] = peak['pair'] if send else None
    return result


def setup(root, folder):
    calibration = read(folder/'calibration.json', CALIBRATION)
    require(all(calibration[k]==v for k,v in fit.protocol(folder).items()),'Different calibration inputs')
    spec = maps.plan(root,'mps')
    require(spec==read(folder/'response/plan.json'),'Mismatched camera or checkpoint')
    require(abs(calibration['settings']['peak_review']['cutoff']-spec['threshold'])<1.e-5,
            'Original peak calibration changed')
    archive = root/maps.clips.HOME/'replay'
    reference = {p:fingerprint((archive/(p+'.json')).read_bytes()) for p in maps.REPLAY}
    require(fingerprint(serialize(reference))==fire_motion_verify.PREDICTIONS,'Changed six-frame baseline')
    local = {p:fingerprint((folder/'local'/(p+'.json')).read_bytes()) for p in maps.REPLAY}
    protocol = dict(calibration=CALIBRATION,primary=PRIMARY,local=local,reference=reference,
                    code=fingerprint(Path(__file__).read_bytes()))
    return protocol,calibration


def run(root,folder):
    spec,calibration = setup(root,folder)
    signature = maps.clips.maps.seal(folder/'protocol.json',spec)
    archive = root/maps.clips.HOME/'replay'
    settings = calibration['settings']
    model = read(folder/'forest.json',calibration['model'])
    output,counts,errors = {},Counter(),[]
    for part in maps.REPLAY:
        before = read(archive/(part+'.json'),spec['reference'][part])['rows']
        rows = source.load(folder,part,spec['local'][part])
        ranks = fit.rank(model,[r['peaks'] for r in rows])
        for prev,obs,peaks in zip(before,rows,ranks,strict=True):
            key = obs['key']
            require(key==prev['key'] and obs['state']==prev['state'] and key not in output,'Mixed samples')
            counts[obs['state']]+=1
            original = prev['scores'].get('ordered')
            best = peaks['peak']
            require(bool(original)==bool(best),'Missing motion response')
            if best:
                errors.append(abs(original['score']-best['peak']))
                require(errors[-1]<1.e-4 and np.allclose(original['box'],best['box'],atol=1.e-5),
                        'Previous top location was not reproduced')
            hints = predict(peaks,settings)
            active = original and original['score']>settings['peak_review']['cutoff']
            require(bool(hints['peak_review'])==bool(active),'Changed baseline firing')
            hints['ordered'] = original['box'] if active else None
            output[key] = hints
    payload = dict(protocol=signature,stats=dict(frames=len(output),states=dict(counts),
                   max_score_drift=max(errors)),predictions=output)
    print(payload['stats'])
    print(maps.clips.maps.seal(folder/'predictions.json',payload))


def measure(root,folder,expected):
    from scripts import fire_plume_metrics as metrics
    spec,_ = setup(root,folder)
    snapshot = read(folder/'predictions.json',expected)
    require(read(folder/'protocol.json',snapshot['protocol'])==spec,'Different frozen predictions')
    result = metrics.score(root,snapshot['predictions'])
    record = dict(predictions=expected,primary=PRIMARY,stats=snapshot['stats'],metrics=result,
                  evaluator=fingerprint(Path(metrics.__file__).read_bytes()))
    print(maps.clips.maps.seal(folder/'assessment.json',record))


if __name__=='__main__':
    os.umask(0o077)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('root',type=Path)
    parser.add_argument('folder',type=Path)
    parser.add_argument('--score', metavar='SHA256')
    args=parser.parse_args()
    if args.score is None:
        run(args.root.resolve(),args.folder)
    else:
        measure(args.root.resolve(),args.folder,args.score)
