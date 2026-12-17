"""Check camera visibility with archived pictures and the unmodified alarm decisions."""
import argparse
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from generic_agents.fire_visibility import low_structure
from scripts.fire_focus_eval import reference, WATCH, CLEAR
from scripts.fire_focus_scan import source, data, pin
from scripts.fire_onset import lock, require


def inspect(root,dest,part):
    src,items=source(root,part)
    before=reference(dest,part,WATCH if part=="watch" else CLEAR)
    def one(pair):
        item,record=pair
        p=(src/item["file"]).resolve()
        require(p.is_relative_to(src.resolve()), "Invalid image path")
        raw=p.read_bytes()
        require(data.raw_sha(raw)==record["key"]==item["digest"] and
                item["stamp"]==record["stamp"], "Invalid camera record")
        coarse=record["issue"]=="low_detail"
        smooth=low_structure(raw)
        require(smooth is not None,"Invalid archived image")
        return dict(stamp=item["stamp"],key=record["key"],previous=coarse,
                    limited=coarse or smooth,alarm=record["alarm"],review=record["review"])
    with ThreadPoolExecutor(5) as pool:
        result=list(pool.map(one,zip(items,before,strict=True)))
    def counts(rows):
        return {s:sum(r[s] for r in rows) for s in ("previous","limited","alarm","review")}
    groups=[counts(result[j:j+60]) for j in range(0,len(result),60)]
    lock(dest/part/"detail.json",dict(sha=pin(result),hours=groups,records=result))
    print(part,len(result),counts(result),"limited alarm frames",
          sum(r["limited"] and r["alarm"] for r in result))
    for a,b in ((7,16),(11,15)):
        print(a,b,counts(result[a*60:b*60]))


if __name__=="__main__":
    cli=argparse.ArgumentParser(description=__doc__)
    cli.add_argument("root",type=Path)
    cli.add_argument("dest",type=Path)
    cli.add_argument("parts",nargs="+",choices=("watch","clear"))
    args=cli.parse_args()
    for name in args.parts:
        inspect(args.root,args.dest,name)
