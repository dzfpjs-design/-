"""Independent visibility checks. Never replace a detector result or suppress an alert."""


def low_structure(raw):
    import cv2
    import numpy as np

    # Decode a thumbnail outside the decision model. Ignore the margins where
    # clocks, lens vignetting, black borders and logos can create strong edges.
    image = cv2.imdecode(np.frombuffer(raw, np.uint8),
                         cv2.IMREAD_REDUCED_GRAYSCALE_4 | cv2.IMREAD_IGNORE_ORIENTATION)
    if image is None or min(image.shape) < 16:
        return None
    center = cv2.resize(image, (256, 160), interpolation=cv2.INTER_AREA)[16:144, 32:224]
    residual = cv2.absdiff(center, cv2.GaussianBlur(center, (7, 7), 1.4))
    cells = residual.reshape(8, 16, 12, 16).mean(axis=(1, 3))
    # A smooth gradient across fog may have high overall contrast even when
    # details have disappeared. Demand structure in several distinct tiles.
    return int((cells > 1.5).sum()) < 5


def inspect_frames(rows, frames):
    for row, (_, raw) in zip(rows, frames, strict=True):
        try:
            limited = low_structure(raw)
        except Exception:
            # A thumbnail failure is not a reason to discard a smoke alarm.
            limited = None
        if limited is None:
            row["visibility"] = "unknown"
        elif limited or row.get("observation_issue") == "low_detail":
            row["visibility"] = "limited"
        else:
            row["visibility"] = "detail"
    return rows


def visibility_status(results):
    if not results or all("visibility" not in r for r in results):
        return None
    states = [r.get("visibility") for r in results]
    if all(s == "limited" for s in states):
        return "limited"
    if any(s == "limited" for s in states):
        return "partial"
    if any(s != "detail" for s in states):
        return "unknown"
    return None
