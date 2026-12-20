"""Paired original/thumbnail check, on a size-bounded development subset only."""

import argparse
from concurrent.futures import ThreadPoolExecutor
from hashlib import sha256
import io
from pathlib import Path
from zipfile import ZipFile

from scripts import fire_projectx_source as source, fire_projectx_frames as frames
from scripts.fire_blind_infer import check, freeze, digest


def subset(rows, selected):
    opened = {r["id"]: r for r in selected if r["first_label"] > 0}
    days = set()
    for r in sorted(rows, key=lambda s: (s["video"][1], s["id"])):
        if r["id"] not in opened or r["day"] in days or r["size"] != [1280, 720]:
            continue
        check(r["year"] < frames.RESERVE_FROM)
        days.add(r["day"])
        yield r, opened[r["id"]]
        if len(days) == 10:
            return


def original(folder, pieces, entry):
    row, _ = entry
    start, length, total, crc = row["video"]
    check(length <= 20 * 1024**2 and total <= 32 * 1024**2)
    parts = []
    with ZipFile(source.Window(sorted(pieces))) as index:
        end = min(
            [p.header_offset for p in index.infolist() if p.header_offset > start]
            + [index.start_dir]
        )
    check(30 <= end - start - length <= 1024)
    for pos in range(start, end, source.CHUNK):
        parts.append(
            source.chunk(folder, pos, min(pos + source.CHUNK, end), str(pos) + ".bin")
        )
    with ZipFile(source.Window(sorted(pieces + parts))) as archive:
        info = archive.getinfo("smokenet-projectx/raw_data/" + row["file"])
        check(
            (info.header_offset, info.compress_size, info.file_size, info.CRC)
            == tuple(row["video"])
        )
        return archive.read(info)


def decode(raw, number):
    import av

    with av.open(
        io.BytesIO(raw),
        format="mov",
        mode="r",
        options={"enable_drefs": "0", "use_absolute_path": "0"},
    ) as video:
        (stream,) = video.streams.video
        check(
            0 < stream.width <= 4096
            and 0 < stream.height <= 2160
            and number < stream.frames <= 100000
        )
        picture = None
        count = 0
        for frame in video.decode(video=0):
            check(
                not frame.is_corrupt
                and (frame.width, frame.height) == (stream.width, stream.height)
            )
            if count == number:
                picture = frame.to_ndarray(format="bgr24")
            count += 1
        check(count == stream.frames and picture is not None, "Short or damaged clip")
        return picture, count


def run(root, folder):
    import cv2
    from scripts import fire_projectx_compare as replay
    import numpy as np

    rows = frames.catalog(folder)
    queue = list(subset(rows, replay.selected(folder)))
    check(len(queue) == 10)
    parts = source.inputs(folder)
    target = folder / "originals"
    target.mkdir(mode=0o700, exist_ok=True)
    source.private_folder(target)
    plan = freeze(
        target / "plan.json",
        dict(
            subset=[[s["id"], img["frame"]] for s, img in queue],
            code=sha256(Path(__file__).read_bytes()).hexdigest(),
            catalog=source.RANGES["catalog"][2],
            opened=replay.OPENED,
            thumbnail=source.SAMPLED,
            field_evidence=False,
            acceptance=False,
        ),
    )
    answers = {}
    replay.start(root)
    with (
        ThreadPoolExecutor(max_workers=2) as pool,
        ZipFile(folder / "frames.zip") as archive,
    ):
        jobs = [pool.submit(original, target, parts, entry) for entry in queue]
        for (row, img), future in zip(queue, jobs, strict=True):
            raw = future.result()
            key = img["sha256"]
            thumb = archive.read(img["file"])
            check(sha256(thumb).hexdigest() == key)
            frame, number = decode(raw, img["frame"])
            reduced = cv2.resize(frame, (224, 224), interpolation=cv2.INTER_LINEAR)
            reference = replay.fire_bench._decode(thumb)
            difference = float(
                np.abs(reduced.astype(np.int16) - reference.astype(np.int16)).mean()
            )
            # Verification of frame pairing, not a substitute for validating the incident.
            record = dict(
                id=row["id"],
                video=sha256(raw).hexdigest(),
                frame=img["frame"],
                difference=difference,
            )
            ok, coded = cv2.imencode(".jpg", reduced)
            check(ok)
            ww, hh = row["size"]
            actual_h, actual_w = frame.shape[:2]
            record.update(
                source_size=[actual_w, actual_h],
                label_size=row["size"],
                source_count=number,
                label_count=row["count"],
                same_bytes=thumb == coded.tobytes(),
                consistent=(number == row["count"] and actual_w * hh == actual_h * ww),
            )
            if difference <= 5:
                ok, png = cv2.imencode(".png", frame, [cv2.IMWRITE_PNG_COMPRESSION, 1])
                check(ok)
                original_data = png.tobytes()
                check(np.array_equal(replay.fire_bench._decode(original_data), frame))
                boxes = {}
                for name, model in replay.models.items():
                    hits = replay.fire_canopy.detect(model, frame)
                    boxes[name] = hits[0][1] if hits and hits[0][0] >= 0.5 else None
                conf, box = replay.primary(frame)
                boxes["yolo11n"] = list(box) if conf >= 0.5 and box else None
                record.update(boxes=boxes, pixels=sha256(frame.tobytes()).hexdigest())
            freeze(target / (key + ".json"), record)
            answers[key] = record
            print("Paired", len(answers), flush=True)
    index = freeze(target / "index.json", dict(plan=plan, rows=digest(answers)))
    accepted = [r for _, r in queue if "boxes" in answers[r["sha256"]]]
    from json import loads

    small = {
        r["sha256"]: loads((folder / "positive" / (r["sha256"] + ".json")).read_bytes())
        for r in accepted
    }
    check(
        all(
            v["row"]["key"] == k and v["digest"] == digest(v["row"])
            for k, v in small.items()
        )
    )
    inspected = [
        r
        for r in accepted
        if answers[r["sha256"]]["consistent"] and answers[r["sha256"]]["same_bytes"]
    ]

    def counts(packets):
        return {
            name: sum(bool(v["boxes"][name]) for v in packets) for name in replay.ARMS
        }

    print(
        freeze(
            target / "comparison.json",
            dict(
                index=index,
                selected=len(queue),
                accepted=len(accepted),
                source_and_annotation_counts_agree=sum(
                    r["consistent"] for r in answers.values()
                ),
                reencoded_identical=sum(r["same_bytes"] for r in answers.values()),
                original_responses=counts([answers[r["sha256"]] for r in accepted]),
                thumbnail_responses=counts([r["row"] for r in small.values()]),
                matched_original=replay.score(inspected, answers)["all"],
                matched_thumbnail=replay.score(
                    inspected, {k: v["row"] for k, v in small.items()}
                )["all"],
                unmatched_positions_excluded=len(queue) - len(inspected),
                field_evidence=False,
                acceptance=False,
            ),
        )
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path)
    parser.add_argument("folder", type=Path)
    run(**vars(parser.parse_args()))
