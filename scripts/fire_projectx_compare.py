"""Development-only spatial diagnostic on publisher-resized positive frames. No elapsed-time claims."""

import argparse
from collections import Counter
from concurrent.futures import ProcessPoolExecutor, as_completed
from hashlib import sha256
import json
from multiprocessing import get_context
from pathlib import Path
from zipfile import ZipFile

from scripts import fire_bench, fire_canopy
from scripts.fire_blind_compare import MEASURES, match
from scripts.fire_blind_infer import check, freeze, recipe, digest
from scripts.fire_blind_server import private_folder
from scripts.fire_projectx_source import SAMPLED, file_hash

OPENED = "877b2377b4cb6d1c754faebf3da477afc57bb905c3e830f233a467cee7e5940a"
ARMS = ("yolo11n", "quokka", "raccoon")


def start(root):
    global primary, models
    settings = json.loads(
        (Path.home() / ".config/generic-agents/smoke-runtime.json").read_bytes()
    )
    primary = fire_bench._Detector(
        settings["GA_SMOKE_PRIMARY_ONNX"], 1280, fire_bench.PRIMARY
    )
    models = {
        n: fire_canopy.load(root / fire_canopy.HOME / "权重", n) for n in ARMS[1:]
    }


def infer(raw):
    image = fire_bench._decode(raw)
    check(image.shape == (224, 224, 3))
    p, box = primary(image)
    answers = {"yolo11n": list(box) if box and p >= 0.5 else None}
    for arm, model in models.items():
        out = fire_canopy.detect(model, image)
        answers[arm] = out[0][1] if out and out[0][0] >= 0.5 else None
    return dict(key=sha256(raw).hexdigest(), boxes=answers)


def selected(folder):
    raw = (folder / "opened.json").read_bytes()
    check(sha256(raw).hexdigest() == OPENED, "Developer split changed")
    src = json.loads(raw)
    check(
        src["archive"] == SAMPLED == file_hash(folder / "frames.zip")
        and src["reserve_from"] == 2017
    )
    records = src["records"]
    check(
        len({r["sha256"] for r in records}) == len(records) == 149
        and all(int(r["day"][:4]) < 2017 for r in records)
    )
    return records


def score(rows, answers):
    report = {}
    for kind, subset in (
        ("all", rows),
        ("manual_key", [r for r in rows if r["keyframe"]]),
        ("later", [r for r in rows if r["first_label"] > 0]),
        ("initial", [r for r in rows if r["first_label"] == 0]),
    ):
        counts = {k: Counter() for k in ARMS}
        for record in subset:
            predictions = answers[record["sha256"]]["boxes"]
            check(set(predictions) == set(ARMS))
            for name, b in predictions.items():
                hit = match(dict(response=bool(b), box=b), record["boxes"])
                counts[name].update(dict(zip(MEASURES, map(int, hit), strict=True)))
        report[kind] = dict(photos=len(subset), models=counts)
    return report


def run(root, folder, workers):
    private_folder(folder)
    records = selected(folder)
    out = folder / "positive"
    out.mkdir(exist_ok=True, mode=0o700)
    private_folder(out)
    pin = freeze(
        out / "plan.json",
        dict(
            source=OPENED,
            inputs=[r["sha256"] for r in records],
            threshold=0.5,
            runner=sha256(Path(__file__).read_bytes()).hexdigest(),
            detector=sha256(Path(fire_canopy.__file__).read_bytes()).hexdigest(),
            bench=recipe(False),
            models={k: fire_canopy.MODELS[k][2] for k in ARMS[1:]},
            field_evidence=False,
            acceptance=False,
        ),
    )
    ready = {}
    with (
        ZipFile(folder / "frames.zip") as archive,
        ProcessPoolExecutor(
            max_workers=workers,
            mp_context=get_context("spawn"),
            initializer=start,
            initargs=(root,),
        ) as pool,
    ):
        jobs = {}
        for r in records:
            k = r["sha256"]
            path = out / (k + ".json")
            data = archive.read(r["file"])
            check(sha256(data).hexdigest() == k)
            if path.exists():
                saved = json.loads(path.read_bytes())
                check(
                    saved["run"] == pin
                    and saved["row"]["key"] == k
                    and digest(saved["row"]) == saved["digest"]
                )
                ready[k] = saved["row"]
            else:
                check(not (out / "index.json").exists(), "Missing result after freeze")
                jobs[pool.submit(infer, data)] = k
        for job in as_completed(jobs):
            row = job.result()
            k = jobs[job]
            check(row["key"] == k)
            freeze(out / (k + ".json"), dict(row=row, digest=digest(row), run=pin))
            ready[k] = row
    check(len(ready) == len(records))
    index = freeze(
        out / "index.json",
        dict(run=pin, packets={k: digest(row) for k, row in ready.items()}),
    )
    report = score(records, ready)
    print(
        freeze(
            out / "report.json",
            dict(
                index=index,
                results=report,
                independent_fires=None,
                notification_seconds=None,
                field_evidence=False,
                acceptance=False,
            ),
        )
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for arg in ("root", "folder"):
        parser.add_argument(arg, type=Path)
    parser.add_argument("--workers", type=int, choices=range(1, 9), default=4)
    run(**vars(parser.parse_args()))
