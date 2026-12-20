"""Learn to prioritize unmodified smoke boxes. Cross-fit by site with a date purge."""

from collections import defaultdict
from hashlib import sha256
import json
import math
import os
from pathlib import Path
import sys

import numpy as np
import torch
import torch.nn.functional as F

from scripts import fire_patch_train as base
from scripts.fire_archive_clips import read
from scripts.fire_blind_infer import check, digest, freeze
from scripts.fire_blind_server import private_folder, publish

model = base.model
METHODS = ("contrast", "rank")
N = 5


def day(row):
    return str(row["event"]).replace("-", "")


def site(row):
    return row["site"].strip().casefold()


def disjoint(train, held):
    check(bool(train) and bool(held))
    for field in (day, site, lambda r: r["group"], lambda r: r["digest"]):
        check(not {field(x) for x in train}.intersection(field(x) for x in held))


def folds(rows, n=N):
    """Balance counts without reading positives, negative flags, proposals or output scores."""
    members = defaultdict(list)
    check(n >= 2 and len({r["digest"] for r in rows}) == len(rows))
    for row in rows:
        check(site(row) and len(day(row)) == 8 and day(row).isdigit())
        members[site(row)].append(row)
    check(len(members) >= n)
    buckets = [[] for _ in range(n)]
    for name in sorted(members, key=lambda k: (-len(members[k]), k)):
        min(buckets, key=len).extend(members[name])
    splits = []
    for held in buckets:
        sites, dates = {site(r) for r in held}, {day(r) for r in held}
        train = [r for r in rows if site(r) not in sites and day(r) not in dates]
        disjoint(train, held)
        splits.append((train, held))
    return splits


def choose(records, rows, training):
    items, tensors = records
    keys = {r["digest"] for r in rows}
    indices = [i for i, s in enumerate(items) if s["key"] in keys and (training or not s["control"])]
    batch = [items[i] for i in indices]
    check(all(not s["control"] or s["source"][0] in keys for s in batch))
    return batch, tensors.index_select(0, torch.tensor(indices, device=tensors.device))


def rivals(rows, items):
    """One well-localized anchor and one strongest inaccurate alternative from that same image."""
    truth = {r["digest"]: r["box"] for r in rows}
    groups = defaultdict(list)
    quality = []
    for i, b in enumerate(items):
        target = truth[b["key"]]
        score = base.data.pair.iou(b["box"], target) if target else 0.
        quality.append(score)
        if target and not b["control"]:
            groups[b["key"]].append(i)
    pairs = []
    for ids in groups.values():
        winner = max(ids, key=lambda i: quality[i])
        other = [i for i in ids if quality[i] <= .25]
        if quality[winner] >= .50 and other:
            pairs.append((winner, max(other, key=lambda i: items[i]["aux"][0])))
    return np.array(pairs), quality


class Ranking(model.Training):
    def __init__(self, rows, items, maps, device):
        super().__init__(rows, items, maps, device)
        self.rivals, quality = rivals(rows, items)
        check(len(self.rivals) > 0)
        self.quality = torch.tensor(quality, dtype=torch.float32, device=device)
        self.counts["rivals"] = len(self.rivals)

    def loss(self, net, rng, contrast):
        check(contrast)
        indices, flip = self.sample(rng, True)
        extra = self.rivals[rng.integers(len(self.rivals), size=32)].T.reshape(-1)
        x, aux, ids = model.take(self.maps, self.aux, np.concatenate((indices, extra)), self.device, flip)
        scores = net(x, aux)[:, 0]
        quality = self.quality.index_select(0, ids[:80])
        # Increase the preference for a tight original box. Never change its geometry.
        labels = ((quality-.15)/.5).clamp(.1, 1.)
        cls = F.binary_cross_entropy_with_logits(scores[:80], labels)
        negatives = F.softplus(scores[80:240]).mean()
        same_site = F.softplus(.8 + scores[272:304] - scores[240:272]).mean()
        same_frame = F.softplus(.8 + scores[336:] - scores[304:336]).mean()
        return cls + negatives + .3*same_site + .4*same_frame


def account(rows, predictions):
    """Strictly compare equal queue sizes within each held fold. Never use a future quota for alarms."""
    check(predictions.keys() <= {x["digest"] for x in rows})
    out = []
    for row in rows:
        p = predictions.get(row["digest"])
        if p:
            check(math.isfinite(p["score"]))
            out.append((p["score"], row["digest"], p["before"], row["box"]))
    out.sort(key=lambda r: (-r[0], r[1]))
    check(len(out) >= math.ceil(len(rows)*.40), "Not enough proposals for a matched queue")
    def summarize(batch):
        return dict(presented=len(batch), clear=sum(not y for _, _, _, y in batch),
                    correct=sum(bool(y) and base.data.pair.iou(x, y) >= .5 for _, _, x, y in batch),
                    tiny=sum(bool(y) and base.data.pair.area(y) <= .001 and base.data.pair.iou(x, y) >= .5
                             for _, _, x, y in batch))
    return {str(pct): summarize(out[:math.ceil(len(rows)*pct/100)]) for pct in (10, 20, 40)}


def task(rows):
    return dict(training=digest(rows), base=base.specification(), methods=list(METHODS),
                source=sha256(Path(__file__).read_bytes()).hexdigest(), folds=N, rank_at=20,
                field_evidence=False, acceptance=False, deploy=False)


def fit(out, binding, method, train, held, fit_data, eval_data, through):
    check(method in METHODS and 1 <= through <= model.EPOCHS)
    disjoint(train, held)
    out.mkdir(mode=0o700, exist_ok=True)
    private_folder(out)
    torch.manual_seed(model.SEED)
    learner = model.Refiner("contrast").to("mps")
    optimizer = torch.optim.AdamW(learner.parameters(), lr=base.RATE, weight_decay=.01)
    cls = Ranking if method == "rank" else model.Training
    trainer = cls(train, *fit_data, "mps")
    pin = freeze(out/"plan.json", dict(task=binding, method=method, train=digest(train), held=digest(held),
                                      counts=trainer.counts, deploy=False, field_evidence=False))
    entries = []
    for epoch in range(1, through+1):
        file = out / f"{epoch:02d}.json"
        if file.exists():
            entry = base.head.object_at(out, file.name)
            check(entry["plan"] == pin and entry["epoch"] == epoch and entry["prior"] == digest(entries))
            observations = json.loads(read(out/f"{epoch:02d}-held.json", entry["held"]))
            check(observations["plan"] == pin and observations["epoch"] == epoch)
            check(entry["report"] == account(held, observations["rows"]))
            token = entry["weights"]
            base.head.restore(learner, read(base.head.snapshot_path(out, token), token), optimizer)
        else:
            loss = base.epoch_fit(learner, optimizer, trainer, "contrast", epoch)
            best = model.infer(learner, *eval_data, "mps")
            snapshot = base.head.weights(learner, optimizer)
            token = sha256(snapshot).hexdigest()
            dest = base.head.snapshot_path(out, token)
            if dest.exists():
                read(dest, token)
            else:
                publish(dest, snapshot)
            saved = freeze(out/f"{epoch:02d}-held.json", dict(plan=pin, epoch=epoch, rows=best,
                                                               acceptance=False, field_evidence=False))
            entry = dict(plan=pin, epoch=epoch, prior=digest(entries), weights=token, loss=loss,
                         report=account(held, best), held=saved)
            freeze(file, entry)
        entries.append(entry)
    return entries


def selection(histories):
    candidates = {}
    for method in METHODS:
        trials = []
        for records in zip(*histories[method], strict=True):
            check(len({v["epoch"] for v in records}) == 1)
            counts = {p: {k: sum(r["report"][p][k] for r in records)
                          for k in ("presented", "clear", "correct", "tiny")} for p in ("10", "20", "40")}
            trials.append(dict(epoch=records[0]["epoch"], totals=counts))
        # Fixed selection priority and earliest tie break. No access to the old calibration or replay.
        candidates[method] = max(trials, key=lambda x: (x["totals"]["20"]["correct"],
                                 -x["totals"]["20"]["clear"], x["totals"]["20"]["tiny"]))
    return candidates


def run(root, previous, horizon, older, patches, target, through=N):
    check(1 <= through <= N)
    torch.set_num_threads(4)
    folder = target / "站点轮换"
    folder.mkdir(mode=0o700, exist_ok=True)
    private_folder(folder)
    rows, records = base.inputs(root, previous, horizon, older, patches, ("train",), "mps")
    data = rows["train"]
    check(len(data) == 841)
    binding = freeze(folder/"plan.json", task(data))
    history = {method: [] for method in METHODS}
    split = []
    for i, (train, held) in enumerate(folds(data)[:through]):
        training, testing = [choose(records["train"], r, yes) for r, yes in ((train, True), (held, False))]
        split.append(dict(fitting=len(train), held=len(held), sites=len({site(r) for r in held}),
                          days=len({day(r) for r in held}), removed=len(data)-len(train)-len(held),
                          tiny=sum(bool(r["box"]) and base.data.pair.area(r["box"]) <= .001 for r in held)))
        for method in METHODS:
            entries = fit(folder/f"{i}-{method}", binding, method, train, held, training, testing, model.EPOCHS)
            history[method].append(entries)
            print(i, method, len(train), len(held), len(entries), flush=True)
    if through < N:
        return digest(history)
    return freeze(folder/"selected.json", dict(
        plan=binding, histories=digest(history), splits=split, chosen=selection(history),
        field_evidence=False, acceptance=False, deploy=False))


if __name__ == "__main__":
    os.umask(0o077)
    print(run(*map(Path, sys.argv[1:7]), *map(int, sys.argv[7:])))
