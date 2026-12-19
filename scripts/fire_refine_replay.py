"""Freeze development predictions on two devices before comparing any event labels."""

from io import BytesIO
from pathlib import Path
from time import monotonic
import argparse

import cv2
import torch

from scripts import fire_site_fit as site
from scripts.fire_micro_replay import read
from scripts.fire_refine_data import RUNS, code, references, extra
from scripts.fire_refine_crops import dataset, pixels
from scripts.fire_refine_fit import MODES, policy, views
from scripts.fire_refine_model import LocalPlume, predict, windows
from scripts.fire_site_data import require, seal, checked, checksum

EXTRA = "c53dbe35a4b1762b107bf594665f93fa2c710d9b15289b0f8c2d7a023e88776f"
SPLITS = ("valid", "additional", "timeline", "days")


def selection(out, pin):
    folder = out / "fit"
    run = read(folder, "selection", pin)
    require(read(folder, "protocol", run["policy"]) == policy())
    for mode in MODES:
        spec = run["results"][mode]
        require(
            [e["epoch"] for e in spec["history"]] == list(range(1, site.EPOCHS + 1))
        )
        require(site.decision(spec["history"]) == spec["choice"])
    return run


def local_model(out, mode, spec, device):
    weights = checked(out / "fit" / mode / (str(spec["epoch"]) + ".pt"), spec["model"])
    net = LocalPlume()
    net.load_state_dict(
        torch.load(BytesIO(weights), weights_only=True, map_location="cpu")
    )
    return net.to(device).eval()


def replay(root, encoded, prior, archive, out, selected, device):
    cv2.setNumThreads(1)
    torch.set_num_threads(4)
    run = selection(out, selected)
    _, index, inputs = references(archive, device)
    require(run["threshold"] == index["limits"]["history"])
    models = {
        k: local_model(out, k, run["results"][k]["choice"], device) for k in MODES
    }
    sets = site.datasets(root, encoded)
    sets["additional"] = prior / "comparison", extra(prior, sets)
    dest = out / ("replay-" + device)
    config = seal(
        dest / "protocol.json",
        dict(
            device=device,
            inputs=inputs,
            selected=selected,
            extra=EXTRA,
            source=RUNS[device],
            scripts=code("fire_refine_replay"),
        ),
    )
    results = {}
    for name in SPLITS:
        rows = sets[name][1]
        path = dest / (name + ".json")
        marker = dest / (name + ".done")
        if marker.exists():
            digest = marker.read_text().strip()
            previous = read(dest, name, digest)
            require(previous["protocol"] == config and previous["split"] == name)
            results[name] = digest
            continue
        images, peaks = dataset(name, rows, archive, out, device)
        source = pixels(out, name, rows, EXTRA)
        scores = {}
        for mode, net in models.items():
            output = []
            start = monotonic()
            raw = views(images, source, mode)
            available = monotonic()
            for i in range(0, len(rows), 96):
                part = slice(i, i + 96)
                batch = windows(images[part], raw[part], peaks[part])
                output.extend(predict(net, batch, len(images[part]), device))
            require(len(output) == len(rows))
            print(
                name,
                mode,
                len(output),
                sum(map(len, output)),
                round(available - start, 3),
                round(monotonic() - available, 3),
                flush=True,
            )
            scores[mode] = output
            del raw
        digest = seal(
            path,
            dict(
                protocol=config,
                split=name,
                outputs=scores,
                watches=[r["watch"] for r in rows],
            ),
        )
        from scripts.fire_feature_maps import store

        store(marker, digest.encode("ascii"))
        require(checksum(path.read_bytes()) == digest)
        results[name] = digest
        del images, peaks
    print(seal(dest / "index.json", dict(protocol=config, results=results)), flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    for key in ("root", "encoded", "prior", "archive", "out"):
        parser.add_argument(key, type=Path)
    parser.add_argument("--selected", required=True)
    parser.add_argument("--device", choices=("cpu", "mps"), required=True)
    replay(**vars(parser.parse_args()))
