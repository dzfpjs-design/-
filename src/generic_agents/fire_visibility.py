"""Independent visibility checks. Never replace a detector result or suppress an alert."""


def _status_card(image):
    """Detect a flat background with an isolated high-contrast line of text."""
    import cv2
    import numpy as np

    # The clock can advance while the video source displays a loss notice.
    # Ignore the header, and test the layout independently of the source size.
    body = cv2.resize(image, (80, 60), interpolation=cv2.INTER_AREA)[7:-1]
    distance = cv2.absdiff(body, float(np.median(body)))
    plain = distance <= 8
    if plain.mean() < .55 or min(plain[:, :6].mean(), plain[:, -6:].mean(),
                                  plain[-3:].mean()) < .65:
        return False
    ink = distance >= 80
    # A foreground silhouette or a horizon is not a separate text line.
    # Require blank lines on both sides, a centered span, and multiple strokes.
    gaps = np.flatnonzero(~ink.any(axis=1))
    for top, bottom in zip(gaps[:-1], gaps[1:]):
        if not 3 <= bottom - top - 1 <= 12:
            continue
        line = ink[top+1:bottom]
        columns = np.flatnonzero(line.any(axis=0))
        # Separated lights near the horizon can mimic strokes, but leave
        # large gaps between lit columns, unlike a caption.
        span = columns[-1] - columns[0] + 1
        if (16 <= span <= 68 and len(columns) >= .70*span
                and abs(columns[-1] + columns[0] - 79) <= 24
                and np.count_nonzero(np.diff(line, axis=1), axis=1).max() >= 8):
            return True
    return False


def _blank_footer(image):
    """A broad, nearly uniform mid-grey tail can remain after RTSP packet loss.

    This describes missing visual detail only. The rest of the scene can
    still contain smoke. Never treat the camera as offline on this basis.
    """
    import numpy as np

    height,width = image.shape
    if height<48 or width<64:
        return False
    footer = image[-max(6,height//8):,width//20:width-width//20]
    level = float(np.median(footer))
    if not 126<=level<=134:
        return False
    patch = np.abs(footer.astype(np.float32)-level)<=2
    return bool(patch.mean()>=.985 and np.all(patch.mean(axis=1)>.95))


def _exposure(center, cells):
    """Horizon edges and isolated lights can outlive the visible terrain."""
    import numpy as np

    # Require a broad loss of texture below the horizon. A bright sky or
    # a dark but textured night/IR picture alone is insufficient.
    ground = center[80:]
    dark = (ground < 24).mean()
    if dark < .55 or np.median(cells[5:]) >= 1.0:
        return None
    if (center[40:88] >= 245).mean() >= .12:
        return 'glare'
    if dark >= .80 and (center < 32).mean() >= .60:
        return 'dark'
    return None


def _quality(raw):
    import cv2
    import numpy as np

    # Decode a thumbnail outside the decision model. Ignore the margins where
    # clocks, lens vignetting, black borders and logos can create strong edges.
    image = cv2.imdecode(np.frombuffer(raw, np.uint8),
                         cv2.IMREAD_REDUCED_GRAYSCALE_4 | cv2.IMREAD_IGNORE_ORIENTATION)
    if image is None or min(image.shape) < 16:
        return None, False, False, None
    center = cv2.resize(image, (256, 160), interpolation=cv2.INTER_AREA)[16:144, 32:224]
    residual = cv2.absdiff(center, cv2.GaussianBlur(center, (7, 7), 1.4))
    cells = residual.reshape(8, 16, 12, 16).mean(axis=(1, 3))
    # A smooth gradient across fog may have high overall contrast even when
    # details have disappeared. Demand structure in several distinct tiles.
    missing = _status_card(image)
    detailed = cells > 1.5
    count = int(detailed.sum())
    # Near lights or the edge of a building can supply all the sharp features.
    # A busy foreground alone cannot make a featureless upper view usable.
    # For sparse detail, tolerate a stray edge among ten detailed tiles.
    upper = int(detailed[:5].sum())
    lower_only = (not missing and count >= 5
                  and (upper == 0 or (count <= cells.size // 6 and 10 * upper <= count)))
    limited = count < 5 or missing or _blank_footer(image)
    exposure = None if limited or lower_only else _exposure(center, cells)
    return limited, missing, lower_only, exposure


def low_structure(raw):
    return _quality(raw)[0]


def inspect_frames(rows, frames):
    for row, (_, raw) in zip(rows, frames, strict=True):
        row.pop("signal_missing", None)
        row.pop("lower_detail_only", None)
        row.pop("exposure_issue", None)
        try:
            limited, missing, lower_only, exposure = _quality(raw)
            if missing:
                row["signal_missing"] = True
        except Exception:
            # A thumbnail failure is not a reason to discard a smoke alarm.
            limited = None
        if limited is None:
            row["visibility"] = "unknown"
        elif limited or lower_only or exposure or row.get("observation_issue") == "low_detail":
            row["visibility"] = "limited"
            if exposure:
                row["exposure_issue"] = exposure
            if lower_only:
                row["lower_detail_only"] = True
        else:
            row["visibility"] = "detail"
    return rows


ISSUE_TEXT = {'frozen':'画面冻结', 'stale':'画面时间异常', 'limited':'画面细节不足',
              'dark':'画面过暗，地面难以辨认', 'glare':'强光下地面难以辨认',
              'unknown':'画面质量待核实', 'lower':'清晰细节集中在画面下部',
              'unconfirmed':'监测区域待核实'}


def unconfirmed(result):
    """Recognize both live detector status and the archived per-image flags."""
    return (result.get('view_check') in ('transition','unconfirmed','failed')
            or result.get('picture_issue')=='unconfirmed' or bool(result.get('view_unverified'))
            or bool(result.get('comparison_failed')))


def breaks_view(result):
    """Stop location-based suppression before there is enough evidence to report a pan."""
    return bool(result.get('view_changed') or unconfirmed(result))


def picture_issue(result):
    """A property of this photo, independent of the threshold and the rest of a burst."""
    issue = result.get('observation_issue')
    if issue in ('frozen','stale'):
        return issue
    if result.get('lower_detail_only'):
        return 'lower'
    if result.get('exposure_issue') in ('dark','glare'):
        return result['exposure_issue']
    if issue == 'low_detail' or result.get('visibility') == 'limited':
        return 'limited'
    if result.get('visibility') == 'unknown':
        return 'unknown'
    if unconfirmed(result):
        return 'unconfirmed'
    return None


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
