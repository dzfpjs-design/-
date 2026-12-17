"""Replay the deployed two detectors against time-ordered archived camera frames."""
import argparse
from datetime import datetime,timezone
from pathlib import Path
from generic_agents.fire_compute import load_detector
from scripts import fire_bench
from scripts.fire_plume_replay import intake
from scripts.fire_plume_inputs import file_sha, partition
from scripts.fire_onset import fingerprint, require, serialize, lock, read


def run(folder,out):
    items=intake(folder)
    out.mkdir(mode=0o700,parents=True,exist_ok=True)
    detector=load_detector()
    require((detector.primary.digest,detector.secondary.digest)==
        (fire_bench.PRIMARY,fire_bench.SECONDARY),"Unexpected smoke models")
    spec=dict(recipe=file_sha(Path(__file__)),input=file_sha(folder/"inputs.json"),
              detector=fire_bench._pin())
    lock(out/"plan.json",spec)
    results=[]
    for n,group in enumerate(partition(items)):
        for i,row in enumerate(group):
            # Reconstruct context before resuming. Never treat a new process as a
            # continuation of a warm detector unless all its inputs have replayed.
            blob=fire_bench._read(folder.resolve(),dict(file=row["file"],sha256=row["digest"]))
            reply=detector.analyze(blob,captured_at=datetime.fromtimestamp(row["stamp"],timezone.utc),
                        scope_id="isolated-replay",source_id=row["site"],view_id=row["group"],
                        threshold=fire_bench.THRESHOLD)
            require(reply["secondary_score"] is not None,"Missing second detector")
            result=dict(key=row["digest"],stamp=row["stamp"],group=row["group"],
                        dual=reply["follow_up_box"],alarm=reply["alarm"],
                        review=reply["follow_up"],issue=reply["observation_issue"],
                        primary=reply["smoke_probability"],secondary=reply["secondary_score"])
            results.append(result)
            if i%120==119 or i+1==len(group):
                lock(out/f"batch-{n}-{i//120}.json",results[-(1+i%120):])
                print(n,i+1,len(group),flush=True)
    by_key={i["key"]:i for i in results}
    records=[by_key[r["digest"]] for r in items]
    lock(out/"reference.json",dict(records=records,input=spec["input"],
         sha=fingerprint(serialize(records))))
    return records


if __name__=="__main__":
    cli=argparse.ArgumentParser(description=__doc__)
    cli.add_argument("folder",type=Path)
    cli.add_argument("out",type=Path)
    args=cli.parse_args()
    run(args.folder,args.out)
