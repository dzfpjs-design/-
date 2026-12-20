"""Audit background alignment on every same-PTZ pair, never select by image quality."""

from collections import Counter, deque
import argparse
from pathlib import Path

from scripts.fire_blind_infer import check, freeze, prior
from scripts.fire_blind_time import difference
from scripts.fire_projectx_review import load_views, VIEWS


def paired(clip, images, estimate, counts):
    """Same selection rule as the paired smoke model, without loading any model."""
    history = deque()
    rows = []
    for index, image in enumerate(images):
        stamp = clip.epochs[index]
        pin = clip.hashes[index]
        while history and difference(stamp, history[0][0]) > 72:
            history.popleft()
        match = prior(history, stamp, image.shape, pin)
        source = clip.start + index
        if match is None:
            status = "warmup" if stamp < 48 else "no_pair"
            rows.append([source, None, None, status])
        else:
            delta = difference(stamp, match[0])
            _, status = estimate(image, match[3])
            rows.append([source, match[4], delta, status])
        counts[status] += 1
        history.append((stamp, image.shape, pin, image, source))
    check(len(rows) == len(clip.epochs))
    return rows


def audit(root, output, minute=False):
    import cv2
    import numpy as np
    from scripts.fire_plume_registration import estimate, SHAPE

    cv2.setNumThreads(1)
    cv2.setRNGSeed(0)
    archive = load_views(root, bytes(32), verify_bytes=False)
    counts = {} if minute else {name: Counter() for name in ("previous", "anchor")}
    results = {}
    for clip in archive.clips.values():

        def images(view):
            for index in range(len(view.epochs)):
                raw = view.verified_frame(index)
                im = cv2.imdecode(np.frombuffer(raw, np.uint8), cv2.IMREAD_GRAYSCALE)
                check(im.shape == (1008, 1920))
                yield cv2.resize(im, SHAPE[::-1], interpolation=cv2.INTER_AREA)

        if minute:
            results.setdefault(clip.digest, {})[str(clip.start)] = paired(
                clip, images(clip), estimate, counts.setdefault("paired", Counter())
            )
            continue
        pairs = []
        anchor = last = None
        for index, image in enumerate(images(clip)):
            if index:
                _, previous = estimate(image, last)
                reference = previous if index == 1 else estimate(image, anchor)[1]
                counts["previous"][previous] += 1
                counts["anchor"][reference] += 1
                pairs.append([clip.start + index, previous, reference])
            else:
                anchor = image
            last = image
        results.setdefault(clip.digest, {})[str(clip.start)] = pairs
    pin = freeze(
        output,
        dict(
            views=VIEWS,
            counts=counts,
            pairs=results,
            excluded_by_alignment=0,
            field_evidence=False,
            acceptance=False,
        ),
    )
    print(counts, pin)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--minute", action="store_true")
    args = parser.parse_args()
    audit(args.root, args.output, args.minute)
