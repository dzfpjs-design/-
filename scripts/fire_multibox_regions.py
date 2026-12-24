"""Proposal selection for an offline comparison. No changes to live evidence or dispatch."""
from dataclasses import dataclass
from itertools import combinations

from generic_agents.smoke_regions import distinct, local, MAX_EXTRA
from generic_agents.smoke_sequence import _box, _unit
from scripts.fire_onset import require
from scripts.fire_onset_rank import iou


@dataclass(frozen=True)
class Proposal:
    tile: int
    model: int
    rank: int
    score: float
    box: tuple


def proposals(views, *, top):
    require(len(views)==5 and all(len(heads)==3 for heads in views), 'Missing views')
    for tile, heads in enumerate(views):
        for model, output in enumerate(heads):
            peak, first = output['peak']
            require(_unit(peak) and (first is None or _box(first)), 'Invalid peak')
            items = output['proposals']
            # Never promote a second-place detection into the top-only control, including
            # when the highest scoring candidate was in letterbox padding.
            if top:
                items = [dict(score=peak, box=first)] if first and peak>=.05 else []
            require(len(items)<=32, 'Unbounded head')
            bound = peak
            for rank,item in enumerate(items):
                score, box = item['score'],item['box']
                require(_unit(score) and .05<=score<=bound and _box(box), 'Invalid candidate')
                bound = score
                yield Proposal(tile,model,rank,score,tuple(box))


def separated(a,b,size,near):
    """For the close-up review arm only, allow a smaller gap if both extents are clear."""
    if distinct(a,b):
        return True
    if near:
        for axis,pixels in enumerate(size):
            gap = max(a[axis]-b[axis+2], b[axis]-a[axis+2])
            span = min(a[axis+2]-a[axis], b[axis+2]-b[axis])
            if gap >= max(.25*span, 2./pixels):
                return True
    return False


def candidates(items, strong=False):
    """One pair per hypothesis. A single model repeated in several crops cannot qualify."""
    low, high = (.2,.5) if strong else (.05,.2)
    eligible = sorted((p for p in items if p.score>=low and local(p.box)), key=lambda p:-p.score)
    pairs = [(a,b) for a,b in combinations(eligible,2)
             if a.model!=b.model and a.score>=high and iou(a.box,b.box)>=.25]
    return sorted(pairs, key=lambda pair: -(pair[0].score*pair[1].score))


def pick(fixed, pairs, size, *, near=False, maximum=MAX_EXTRA):
    """Keep both supporting boxes clear of all existing and newly proposed regions."""
    require(len(size)==2 and all(type(x) is int and x>0 for x in size), 'Bad dimensions')
    require(type(maximum) is int and 1<=maximum<=MAX_EXTRA, 'Bad review limit')
    reserved = [p['box'] for p in fixed]
    require(all(map(_box,reserved)), 'Invalid baseline')
    additions = []
    for a,b in pairs:
        if not all(separated(p.box,before,size,near) for before in reserved for p in (a,b)):
            continue
        additions.append(dict(box=a.box, score=a.score, witnesses=[
            (p.tile,p.model,p.rank) for p in (a,b)]))
        reserved.extend((a.box,b.box))
        if len(additions)==maximum:
            break
    return additions


def decide(fixed, views, size):
    result = {'primary':list(fixed)}
    for top, tag in ((True,'peak'),(False,'all')):
        items = list(proposals(views,top=top))
        pairs = candidates(items)
        result[tag+'_single'] = fixed + pick(fixed,pairs,size,maximum=1)
        result[tag+'_wide'] = fixed + pick(fixed,pairs,size)
        result[tag+'_near'] = fixed + pick(fixed,pairs,size,near=True)
        result[tag+'_strong'] = fixed + pick(fixed,candidates(items,strong=True),size,near=True)
    return result


def repeat(before, now, fixed):
    """Keep a new tentative location only if both exposures have one unique counterpart.

    The caller must verify the source, time and background before passing a predecessor.
    Include every region when testing ambiguity, even if an operator would not see it.
    """
    require(now[:len(fixed)] == fixed, 'Primary positions changed')
    if not before:
        return list(fixed)
    overlaps = [(i,j) for i,x in enumerate(before) for j,y in enumerate(now)
                if iou(x['box'],y['box'])>0]
    matched = {j for i,j in overlaps if j>=len(fixed)
               and iou(before[i]['box'],now[j]['box'])>=.5
               and sum(u==i or v==j for u,v in overlaps)==1}
    return fixed+[v for j,v in enumerate(now) if j in matched]
