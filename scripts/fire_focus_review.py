"""Two-day operator review, generated beside private source material, offline only."""
from datetime import datetime
from pathlib import Path
import argparse
from urllib.parse import quote
from zoneinfo import ZoneInfo

from scripts.fire_focus_scan import WATCH, CLEAR, source, pin, data
from scripts.fire_focus_eval import reference, spans
from scripts.fire_onset import read, require, serialize


def export(root,dest):
    entries=[]
    for part,expected in (("watch",WATCH),("clear",CLEAR)):
        base=reference(dest,part,expected)
        folder,inputs=source(root,part)
        output=dest/part
        detail=read(output/"detail.json")
        local=read(output/"locations.json")
        require(all(pin(x["records"])==x["sha"] for x in (detail,local)),"Changed trial")
        frames=[]
        for raw,ref,item,cand in zip(inputs,base,detail["records"],local["records"],strict=True):
            file=(folder/raw["file"]).resolve()
            require(file.is_relative_to(folder.resolve()) and
                    data.file_sha(file)==raw["digest"]==item["key"]==ref["key"]==cand["key"]
                    and raw["stamp"]==ref["stamp"]==cand["stamp"]==item["stamp"],
                    "Frame and detector clocks differ")
            date=datetime.fromtimestamp(raw["stamp"],ZoneInfo("America/Los_Angeles"))
            frames.append(dict(url=quote(file.relative_to(root.resolve()).as_posix()),
                   time=date.strftime("%H:%M:%S"),day=date.strftime("%m 月 %d 日"),
                   alarm=ref["alarm"],review=ref["review"],score=round(ref["primary"]*100,1),
                   box=ref["dual"],limited=item["limited"],local=cand["local"]))
        times={r["stamp"]:i for i,r in enumerate(inputs)}
        alerts=[dict(start=times[x["start"]],end=times[x["end"]],count=x["frames"])
                for x in spans(base,"alarm")]
        entries.append(dict(frames=frames,alerts=alerts))
    raw=serialize(entries).decode().replace("<",r"\u003c")
    document=Path(__file__).with_suffix(".html").read_text().replace("/*INPUT*/null",raw)
    result=root/"连续值守复核.html"
    temp=result.with_suffix(".partial")
    temp.write_text(document,encoding="utf-8")
    temp.replace(result)


if __name__=="__main__":
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root",type=Path)
    parser.add_argument("dest",type=Path)
    args=parser.parse_args()
    export(args.root,args.dest)
