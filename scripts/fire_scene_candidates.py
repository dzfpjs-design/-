"""Recover the remaining peaks from already opened camera controls, without field access."""

from pathlib import Path
from itertools import islice
import argparse

from scripts.fire_refine_stream import (
    BASE,
    COUNTS,
    SELECTED,
    candidates,
    check_rows,
    extra,
    features,
    infer,
    local_model,
    notify,
    predict,
    read,
    require,
    seal,
    selection,
    site,
    source,
    windows,
)
from scripts.fire_refine_burden import INPUTS

PRIMARY = "699dde75110bccc0e636bd871b9e13687d31ccf565be1387cd6fb93bff9b53a8"
CONTROL = "4751b0b307f9f51e3790f84213b812ead040befbe23ed491471f41709616b399"


def _verify(actual, recorded):
    # Compare the independently frozen peak and best local score. An empty
    # history must remain empty, not become a low-scoring negative.
    scores = actual["scores"]
    require(
        {k: v for k, v in actual.items() if k != "scores"}
        == {k: v for k, v in recorded.items() if k != "scores"}
    )
    if actual["state"] != "ok":
        require(not scores and not recorded["scores"])
        return
    require(len(scores) == 20)
    for new, prior in zip(
        (scores[0], max(scores, key=lambda x: x["score"])),
        recorded["scores"],
        strict=True,
    ):
        require(prior["valid"] is new["valid"] and type(new["valid"]) is bool)
        for key in ("source", "score"):
            require(abs(prior[key] - new[key]) < 1.0e-4)
        for key in ("box", "original"):
            require(
                all(
                    abs(x - y) < 1.0e-4
                    for x, y in zip(new[key], prior[key], strict=True)
                )
            )


def complete(batch, net, refiner):
    images = [image for image, _ in batch]
    results = infer(net, images, "mps")
    patches = windows(
        images, [im[:, :, 0] if im is not None else None for im in images], results
    )
    predicted = predict(refiner, patches, len(images), "mps")
    return [
        dict(row, scores=picks)
        for (_, row), picks in zip(batch, predicted, strict=True)
    ]


def prepare(root, encoded, site_dir, archive, output):
    import cv2
    import torch

    cv2.setNumThreads(1)
    torch.set_num_threads(4)
    device = "mps"
    folder = archive / "controls"
    check = read(folder, "report", CONTROL)
    expected = read(folder / device, "predictions", check["forecasts"][0])
    manifest = read(folder, "inputs", INPUTS)
    plan = source(root)
    data = site.datasets(root, encoded)
    known = [r for path, rows in data.values() for r in rows] + extra(site_dir, data)
    originals = {r["digest"] for r in known}
    watches = {r["watch"] for r in known}
    require(len(originals) == len(watches) == len(known) == 7142)
    spec = selection(archive, SELECTED)
    net, choice = candidates(site_dir / "training", BASE, device)["history"]
    require(choice["limit"] == spec["threshold"])
    local = local_model(
        archive, "monitor", spec["results"]["monitor"]["choice"], device
    )
    pins = {}
    for group, n in COUNTS.items():
        src = folder / group
        target = output / "peaks" / group
        target.mkdir(parents=True, exist_ok=True)
        frames = read(src, "index", manifest["parts"][group])["sequence"]
        check_rows(frames, plan[group], originals, watches)
        reference = read(folder / device, group, expected["parts"][group])["rows"]
        require(n == len(frames) == len(reference))
        inputs = features(src, frames)
        parts = []
        for start in range(0, n, 96):
            chunk = list(islice(inputs, 96))
            name = str(start)
            prior = reference[start : start + len(chunk)]
            require(len(chunk) == min(n - start, 96))
            marker = target / (name + ".done")
            if marker.exists():
                digest = marker.read_text()
                result = read(target, name, digest)
            else:
                result = complete(chunk, net, local)
                digest = None
            for row, old in zip(result, prior, strict=True):
                _verify(row, old)
            if not digest:
                digest = seal(target / (name + ".json"), result)
                notify(marker, digest)
            parts.append(digest)
            print(group, start + len(chunk), n, flush=True)
        require(next(inputs, None) is None)
        pins[group] = parts
    print(
        seal(
            output / "peaks/index.json",
            dict(control=CONTROL, selection=SELECTED, parts=pins),
        )
    )


def training(root, encoded, archive, output):
    """The local head was previously scored only on validation and evaluation data."""
    import cv2
    import torch
    from scripts.fire_refine_crops import PREPARED
    from scripts.fire_site_data import batches
    from scripts.fire_refine_data import code

    cv2.setNumThreads(1)
    torch.set_num_threads(4)
    spec = selection(archive, SELECTED)
    net = local_model(archive, "monitor", spec["results"]["monitor"]["choice"], "mps")
    folder, rows = site.datasets(root, encoded)["train"]
    proposals = read(archive, "proposals", PREPARED)
    require(
        proposals["training"] == BASE
        and len(rows) == len(proposals["rows"]) == 2826
        and proposals["sources"]
        == code("fire_refine_data", "fire_micro_peaks", "fire_micro_replay")
    )
    target = output / "train"
    target.mkdir(parents=True, exist_ok=True)
    parts = []
    for k, positions in enumerate(batches(rows)):
        name = str(k)
        marker = target / (name + ".done")
        group = [rows[i] for i in positions]
        if marker.exists():
            pin = marker.read_text()
            card = read(target, name, pin)
            require(
                card["watches"] == [r["watch"] for r in group]
                and card["selection"] == SELECTED
                and card["positions"] == positions
                and len(card["picks"]) == len(group)
            )
        else:
            images = [x for x, meta in features_for_training(folder, group)]
            peaks = [proposals["rows"][i] for i in positions]
            cache = windows(
                images,
                [im[:, :, 0] if im is not None else None for im in images],
                peaks,
            )
            picks = predict(net, cache, len(images), "mps")
            pin = seal(
                target / (name + ".json"),
                dict(
                    watches=[r["watch"] for r in group],
                    picks=picks,
                    positions=positions,
                    selection=SELECTED,
                ),
            )
            notify(marker, pin)
        parts.append(pin)
        if k % 10 == 0:
            print("groups", k + 1, flush=True)
    print(
        seal(
            target / "index.json",
            dict(parts=parts, selection=SELECTED, source=PREPARED),
        )
    )


def features_for_training(folder, rows):
    from scripts.fire_site_data import stream, checked

    for clocks, array, _ in stream(
        rows, lambda row: checked(folder / (row["digest"] + ".watch.jpg"), row["watch"])
    ):
        yield array, clocks


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for field in ("root", "encoded", "site_dir", "archive", "output"):
        parser.add_argument(field, type=Path)
    args = parser.parse_args()
    prepare(**vars(args))
    training(args.root, args.encoded, args.archive, args.output)
