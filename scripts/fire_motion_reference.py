"""Replay the original unmodified CPU detector pair only on the new station-day."""
from concurrent.futures import ProcessPoolExecutor
import argparse
import os
from pathlib import Path

import cv2
import onnxruntime
from generic_agents import smoke_detector,smoke_fixed_view,smoke_sequence,fire_visibility
from scripts import fire_raw_day, fire_season_reference as baseline, fire_motion_frames as clips


def run(root):
    folder,frames=fire_raw_day.dataset(root)
    home=root/clips.HOME
    freeze=clips.source.file_sha(home/'fit/selected.json')
    path=home/'reference'
    code=[clips.source.file_sha(Path(m.__file__)) for m in
          (baseline,smoke_detector,smoke_fixed_view,smoke_sequence,fire_visibility,fire_raw_day)]
    plan=clips.maps.seal(path/'plan.json',dict(frozen=freeze,models=[baseline.PRIMARY,baseline.SECONDARY],
        memory=baseline.MEMORY,code=code,versions=[cv2.__version__,onnxruntime.__version__],
        inputs=clips.source.file_sha(folder/'inputs.json')))
    predictions=[]
    with ProcessPoolExecutor(8) as pool:
        jobs=[pool.submit(baseline.clip,folder,rows,keep,plan,path/(str(rows[keep]['stamp'])+'.json'))
              for seq in baseline.partition(frames) for rows,keep in baseline.windows(seq)]
        for job in jobs:
            predictions.extend(job.result())
            print('completed',len(predictions),flush=True)
    if [r['key'] for r in predictions]!=[r['digest'] for r in frames]:
        raise ValueError('Missing reference image')
    print(clips.maps.seal(path/'predictions.json',dict(plan=plan,rows=predictions)),flush=True)


if __name__=='__main__':
    os.umask(0o077)
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('root',type=Path)
    run(p.parse_args().root.resolve())
