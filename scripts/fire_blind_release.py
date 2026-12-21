"""Use the precommitted camera predictions only after review and arbitration close."""
import argparse
from hashlib import sha256
import json
import os
from pathlib import Path

from nacl.public import PrivateKey, SealedBox

from scripts import fire_blind_commit as seal, fire_blind_compare as compare
from scripts import fire_blind_intervals as intervals, fire_incident_units as units
from scripts.fire_blind_infer import ARMS, check, digest, encode, freeze
from scripts.fire_blind_server import reopen


def verify(folder, archive, receipt):
    """Check every encrypted checkpoint without the key, labels or model outputs."""
    # The external receipt binds the original plan. Only a worker adding a
    # missing packet needs to reproduce the exact model software installation.
    index_bytes = seal.read(folder / "index.json")
    check(sha256(index_bytes).hexdigest() == units.pin(receipt), "Different sealed index")
    run = units.pin(json.loads(index_bytes)["run"])
    raw = seal.read(folder / "plan.json")
    check(sha256(raw).hexdigest() == run, "Different original plan")
    recipe = json.loads(raw)["recipe"]
    units.fields(recipe, "arms weights thresholds sources versions provider")
    units.fields(recipe["versions"], "cv2 numpy ort pillow av libav")
    check(recipe["arms"] == list(ARMS) and recipe["weights"] == units.WEIGHTS
          and recipe["thresholds"] == [.9, .5] and recipe["provider"] == "cpu"
          and recipe["sources"] and all(units.pin(s) for s in recipe["sources"].values()),
          "Different comparison recipe")
    seqs = seal.sequences(archive)
    public = seal.read(folder / "public.key")
    plan = dict(archive=seal.HOLDOUT, recipe=recipe, inputs=[s.identity() for s in seqs],
                public=public.hex(), version=1, capacity=seal.CAPACITY,
                field_evidence=False, acceptance=False, training=False)
    check(raw == encode(plan), "Different recordings or permission")
    packets = seal.checkpoint(folder, seqs, run)
    index = dict(run=run, packets=packets)
    check(len(packets) == len(seqs) and digest(index) == receipt
          and seal.read(folder / "index.json") == encode(index), "Wrong or unfinished commitment")
    return plan, index


def _restore(folder, custody, archive, plan, index):
    private = PrivateKey(seal.read(custody / "private.key"))
    check(bytes(private.public_key).hex() == plan["public"], "Wrong custody key")
    reader = SealedBox(private)
    results = {}
    for review_id, clip in archive.clips.items():
        key = clip.digest[:32]
        blob = seal.read(folder / (key + ".sealed"))
        check(seal.validate(blob, index["run"]) == index["packets"][key], "Packet changed")
        packet = json.loads(reader.decrypt(blob[128:]))
        rows = packet["rows"]
        check(packet["run"] == index["run"] and packet["source"] == clip.digest
              and [r["epoch"] for r in rows] == list(clip.epochs)
              and all(set(ARMS) <= r.keys() for r in rows), "Prediction and footage disagree")
        results[review_id] = rows
    return results


def release(archive, store, folder, custody, receipt, destination):
    # Require the original dual review including any adjudications, independent
    # of whether the key is present. A partial review cannot reveal other views.
    review = compare.closed(archive, store)
    units.check_export(review)
    for x in (folder, custody):
        seal.private(x)
    for a, b in ((folder, custody), (destination, custody), (destination, folder)):
        check(not a.resolve().is_relative_to(b.resolve())
              and not b.resolve().is_relative_to(a.resolve()), "Separate review, results and custody")
    result_plan, sealed = verify(folder, archive, receipt)
    sequences = sorted((intervals._sequence(c) for c in review["cases"]), key=lambda s:s.key)
    check({s.key: (s.hashes[0], s.epochs) for s in sequences}
          == {k: (clip.digest, clip.epochs) for k, clip in archive.clips.items()},
          "Review clock or media changed")
    packets = _restore(folder, custody, archive, result_plan, sealed)
    labels = compare.review_labels(review)
    result = compare.score(packets, labels, "reviewed")
    check(compare.closed(archive, store) == review, "Review changed during comparison")

    # Match the existing per-incident and timing readers. No second inference.
    plan = dict(binding=dict(mode="reviewed", manifest=review["seal"], reviews=digest(review)),
                inputs=[s.identity() for s in sequences], recipe=result_plan["recipe"],
                field_evidence=False, acceptance=False)
    destination.mkdir(mode=0o700, exist_ok=True)
    seal.private(destination)
    freeze(destination / "commitment.json", dict(index=receipt, run=sealed["run"],
                                                reviews=digest(review)))
    freeze(destination / "export.json", review)
    run = freeze(destination / "plan.json", plan)
    for key, rows in packets.items():
        packet = freeze(destination / (key + ".json"), dict(id=key, run=run, rows=rows))
        freeze(destination / (key + ".sha256"), packet)
    views = {k:digest(v) for k,v in packets.items()}
    result.update(index=freeze(destination / "index.json", dict(run=run, views=views)),
                  labels=digest(labels), commitment=receipt,
                  scorer={p.name:sha256(p.read_bytes()).hexdigest() for p in
                          map(Path, (compare.__file__, intervals.__file__, __file__))})
    pin = freeze(destination / "comparison.json", result)
    intervals._checked_score(destination, review)
    return pin


def main():
    os.umask(0o077)
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("root", "folder"):
        parser.add_argument(name, type=Path)
    parser.add_argument("receipt")
    parser.add_argument("--release", action="store_true")
    for name in ("state", "custody", "destination"):
        parser.add_argument("--" + name, type=Path)
    parser.add_argument("--land", type=Path, help="Optional fixed cover inventory for diagnostic slices")
    args = parser.parse_args()
    if not args.release:
        if args.state or args.custody or args.destination or args.land:
            parser.error("Offline verification needs no review or private key")
        archive = seal.load_pack(args.root, bytes(32))
        plan, checked = verify(args.folder, archive, args.receipt)
        print("Verified sealed views", len(checked["packets"]),
              "frames", sum(len(x["epochs"]) for x in plan["inputs"]))
        return
    if not all((args.state, args.custody, args.destination)):
        parser.error("Provide the completed review, private custody and a separate output")
    for x in (args.custody, args.folder, args.destination):
        check(not x.resolve().is_relative_to(args.state.resolve())
              and not args.state.resolve().is_relative_to(x.resolve()), "Separate review folder")
    archive = seal.load_pack(args.root, seal.read(args.state / "mapping"))
    store = reopen(args.state, archive)
    print("Verified comparison", release(archive, store, args.folder, args.custody,
                                         args.receipt, args.destination))
    if args.land:
        from scripts.fire_cohort_land import LAND_PIN, strata
        data = units.locked(args.land, LAND_PIN)
        review = compare.closed(archive, store)
        result = intervals._checked_score(args.destination, review)
        print("Cover groups", freeze(args.destination/"by-cover.json",
                                      strata(data, review=review, scored=result)))


if __name__ == "__main__":
    main()
