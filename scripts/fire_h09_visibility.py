"""Pair frozen H09 results with NOAA's same-scan CMSK. Retrospective only.

Never treat the AHI-derived mask, another pixel or a later scan as ground truth.
Only the development days already projected by fire_h09_context are eligible.
"""

import argparse
from collections import Counter, defaultdict
from datetime import datetime, timezone
from hashlib import sha256
from pathlib import Path
import time

from scripts.fire_blind_infer import check, freeze
from scripts.fire_cloud_sources import CloudFile, BLOCK
from scripts.fire_projectx_clock import read

PROFILES = "b9db9c7bf08f5ddbe8030e2efc3dbfe803586f2235f75bd774e57df80ae32918"
REFERENCE = "397ff7176729251b21edf3273f55b296c2bbc79dab27627466e5909a1ec3edcb"
CLASSES = ("clear", "probably_clear", "probably_cloudy", "cloudy")
# Key, S3 version, object length, 64 KiB pages, digest of ordered page contents.
PRODUCT = {
    "202412251540": [
        "AHI-CMSK_v1r1_h09_s202412251540211_e202412251549405_c202412251558311.nc",
        "283ec5528d1c4561e7c93a14cf5a2670-37",
        302844524,
        "0 1 306 2958 2981 3042 3336 3352 3376 3720 3721 4181 4182 4184 4185 4198 4199 4201 4202 4227 4228 4233 4234",
        "1d12d6d1291cf6d3288fb357cef8554f6f9dbc64a89c783b612c7a9b30babf7d",
    ],
    "202412251550": [
        "AHI-CMSK_v1r1_h09_s202412251550211_e202412251559405_c202412251608118.nc",
        "b7f95d1e225a68af3b42b7ece1b019f8-37",
        303250668,
        "0 1 1664 2570 3031 3072 3247 3252 3255 3937 3938 4182 4183 4185 4198 4199 4201 4202 4227 4228 4233 4234",
        "006c3d7a510bfcbcdc67b97cbcc769cee16a455b4e2fa0c326f57907c0fe9dcd",
    ],
    "202412251600": [
        "AHI-CMSK_v1r1_h09_s202412251600211_e202412251609405_c202412251618308.nc",
        "39cc47b362c8e8b7b460fa5693bd0a30-37",
        303255548,
        "0 1 2579 2777 3279 3334 3351 3375 3382 3857 4185 4186 4188 4189 4202 4203 4205 4206 4231 4232 4237 4238",
        "e92a143864d17edb0ffc3c97a6da82bb21f6fd05d142acc3c6b0a87d6b1edece",
    ],
    "202412251610": [
        "AHI-CMSK_v1r1_h09_s202412251610211_e202412251619405_c202412251628050.nc",
        "97e942649acc15a6f955ec8b86fdf06c-37",
        303470543,
        "0 1 1584 2860 3246 3251 3254 3376 3940 4184 4185 4187 4201 4203 4204 4230 4231 4235 4236 4268",
        "cbef99cc7426d00b419344f0f0bef7444fe091aebdf8af9cb88e5736d5043433",
    ],
    "202412251620": [
        "AHI-CMSK_v1r1_h09_s202412251620211_e202412251629405_c202412251638068.nc",
        "33065ad04b5874c66c17a17d68ae2ada-37",
        303712569,
        "0 1 27 2072 3012 3073 3250 3255 3259 3727 4189 4190 4192 4193 4206 4209 4235 4236 4241 4242",
        "cf5d08a9e04ac49ff6d1f2a45db63c4a5224993e5336639dee6e5053565fa1d8",
    ],
    "202412251630": [
        "AHI-CMSK_v1r1_h09_s202412251630211_e202412251639405_c202412251648117.nc",
        "e058f9e6f8bdbdc9ab9b7e7f9c18a94a-37",
        303454862,
        "0 1 2677 3048 3051 3286 3342 3358 3382 3727 3728 4190 4191 4193 4206 4207 4209 4210 4235 4236 4237 4241 4242",
        "132e1091969d481b196002f7a9196b1faa037c200c22e58ed43fed7d57334933",
    ],
    "202512160630": [
        "AHI-CMSK_v1r1_h09_s202512160630207_e202512160639401_c202512160643586.nc",
        "ddc3ccdc4beadf6145b5ec471998d5a1",
        341368591,
        "0 1 2800 2823 3216 3217 3232 3233 3264 3265 3384 4505 4515 4532",
        "31fc0fb3056207bd290d0fd153a132c63b837cfadcabe2b089a0d6321e517e52",
    ],
    "202512160640": [
        "AHI-CMSK_v1r1_h09_s202512160640207_e202512160649401_c202512160654032.nc",
        "6872c352a101f2f4215a50f90f4d646d",
        341030279,
        "0 1 454 1739 3211 3212 3227 3228 3259 3260 4490 4501 4517 4518 4689",
        "c960e1a20b97262de29772931fcb2b467273ac839993f25a8dfcf6a396337c9c",
    ],
    "202512160650": [
        "AHI-CMSK_v1r1_h09_s202512160650207_e202512160659401_c202512160704404.nc",
        "ba2cf8c1e63602cc09f1a11189a93257",
        339475830,
        "0 1 2792 2813 3205 3206 3221 3222 3253 3254 3372 4718 4720 4724",
        "b76a6aeaeb073e71021a7b165af0ff70a64f5909d321eed25cf121ef37b992e1",
    ],
    "202512160700": [
        "AHI-CMSK_v1r1_h09_s202512160700207_e202512160709401_c202512160714387.nc",
        "855a698aa5fcfca5afc832cc0238c36d",
        338568069,
        "0 1 2513 2526 3197 3212 3213 3244 3245 4704 4705 4708",
        "e09a3f11074f3e5399bffe81486ec4cd4169dae5e375112931aeb838072eff76",
    ],
}


class Mask(CloudFile):
    """Verify every page before passing any bytes to the HDF5 reader."""

    def __init__(self, folder, key, download, *, products=PRODUCT):
        name, self.etag, self.size, pages, pin = products[key]
        self.root = Path(folder) / key
        check(not self.root.is_symlink(), "Unexpected mask directory")
        self.root.mkdir(mode=0o700, parents=True, exist_ok=True)
        stamp = datetime.strptime(key, "%Y%m%d%H%M")
        self.url = (
            "https://noaa-himawari9.s3.amazonaws.com/AHI-L2-FLDK-Clouds/"
            + stamp.strftime("%Y/%m/%d/%H%M/")
            + name
        )
        self.blocks, self.offset, self.online = {}, 0, download
        digest = sha256()
        for page in map(int, pages.split()):
            start = page * BLOCK
            path = self.root / f"{start}.bin"
            check(
                not path.is_symlink() and (path.is_file() or download),
                f"Missing mask page {key}/{start}",
            )
            # The inherited offline lookup only knows the H08 inventory.
            # Never call a network-capable reader for a local H09 page.
            if not download or path.exists():
                expected = min(self.size - start, BLOCK)
                with path.open("rb") as handle:
                    chunk = handle.read(expected + 1)
                check(len(chunk) == expected, "Damaged mask page")
                self.blocks[start] = chunk
                digest.update(chunk)
                continue
            for attempt in range(3):
                try:
                    digest.update(super()._block(start))
                    break
                except (OSError, TimeoutError):
                    if attempt == 2 or path.exists():
                        raise
                    time.sleep(1 + attempt)
        self.online = False
        check(digest.hexdigest() == pin, "Changed NOAA mask bytes")

    def _block(self, start):
        check(start in self.blocks, "HDF5 requested an unverified page")
        return self.blocks[start]


def collocate(row, start, end, lat, lon, code, quality, probability):
    slot = datetime.fromisoformat(row["slot"])
    observed = datetime.fromisoformat(row["observed_at"])
    other = datetime.fromisoformat(row["b13_at"])
    check(
        0 <= (start - slot).total_seconds() < 60
        and 0 < (end - slot).total_seconds() <= 600
        and start <= observed <= end
        and start <= other <= end,
        "Cloud scan mismatch",
    )
    check(
        abs(lat - row["latitude"]) <= 0.0001 and abs(lon - row["longitude"]) <= 0.0001,
        "Mask is not on the same cell",
    )
    check(
        type(code) is int
        and 0 <= code < 4
        and type(quality) is int
        and 0 <= quality <= 6
        and 0 <= probability <= 1,
        "Missing or invalid cloud information",
    )
    return dict(mask=CLASSES[code], flag=quality, probability=round(probability, 6))


def extract(folder, key, rows, download, *, products=PRODUCT):
    import h5py

    with Mask(folder, key, download, products=products) as obj, h5py.File(obj, "r") as file:
        check(
            file.attrs["satellite_name"] == b"Himawari-9"
            and file.attrs["title"] == b"AHI-CMSK"
        )
        start, end = [
            datetime.fromisoformat(file.attrs[k].decode())
            for k in ("time_coverage_start", "time_coverage_end")
        ]
        fields = [
            file[k]
            for k in (
                "Latitude",
                "Longitude",
                "CloudMask",
                "CloudMaskQualFlag",
                "CloudProbability",
            )
        ]
        check(all(t.shape == (5500, 5500) for t in fields))
        check(
            tuple(fields[2].attrs["flag_meanings"].decode().split()) == CLASSES
            and list(fields[2].attrs["flag_values"]) == [0, 1, 2, 3]
        )
        for r in rows:
            loc = r["y"] - 1, r["x"] - 1
            lat, lon, code, flag, prob = (t[loc].item() for t in fields)
            yield collocate(r, start, end, lat, lon, code, flag, prob)


def stamp(row):
    return (
        datetime.fromisoformat(row["slot"])
        .astimezone(timezone.utc)
        .strftime("%Y%m%d%H%M")
    )


def watch(history):
    """Candidate for human review only. No future epochs or polar features."""
    if len(history) < 3:
        return False
    seq = history[-3:]
    for r in seq:
        if (
            r["daylight"] != "night"
            or r["quality"] != "usable"
            or r["anomaly"] is not False
            or r["cloud"]["mask"] != "clear"
            or r["cloud"]["flag"] != 0
            or (r.get("margins") or {}).get("failed") != ["bt07"]
        ):
            return False
        if any(r[k] != seq[0][k] for k in ("x", "y", "satellite")):
            return False
    for a, b in zip(seq, seq[1:]):
        for k in ("observed_at", "b13_at", "slot"):
            gap = (
                datetime.fromisoformat(b[k]) - datetime.fromisoformat(a[k])
            ).total_seconds()
            if not 540 <= gap <= 660:
                return False
    return True


def classify(rows, points):
    """Deduplicate overpass centres within each scan; report all statuses."""
    reports = Counter((r["x"], r["y"], r["slot"]) for r in points)
    counts = defaultdict(Counter)
    history = defaultdict(list)
    seen = set()
    cases = []
    for r in sorted(rows, key=lambda item: item["slot"]):
        xy = r["x"], r["y"]
        key = (*xy, r["slot"])
        check(key not in seen, "Duplicate satellite grid time")
        seen.add(key)
        track = history[xy]
        track.append(r)
        extra = watch(track)
        r["study_review"] = extra
        r["polar_points"] = reports[key]
        if not reports[key]:
            continue
        check(r["role"] == "polar")
        category = {True: "alert", False: "no_alert", None: "unresolved"}[r["anomaly"]]
        counts[r["cloud"]["mask"]][category] += 1
        if extra:
            counts[r["cloud"]["mask"]]["additional_review"] += 1
        cases.append(key)
    check(set(cases) == set(reports), "Omitted reference")
    return dict(
        points=sum(reports.values()),
        matched=len(cases),
        by_mask=dict(counts),
        study_cells={
            role: len(
                {
                    (r["x"], r["y"])
                    for r in rows
                    if r["role"] == role and r["study_review"]
                }
            )
            for role in ("polar", "offset")
        },
    )


def evaluate(context, folder, dest, download=False):
    refs = read(context / "reference.json", REFERENCE)
    rows = read(context / "profiles.json", PROFILES)
    groups = defaultdict(list)
    for day, table in rows.items():
        for r in table:
            check(r["slot"][:10] == day)
            groups[stamp(r)].append(r)
    check(groups.keys() == PRODUCT.keys())
    for key, items in sorted(groups.items()):
        for r, mask in zip(items, extract(folder, key, items, download), strict=True):
            r["cloud"] = mask
    stats = {day: classify(table, refs[day]["points"]) for day, table in rows.items()}
    check(sum(x["matched"] for x in stats.values()) == 111)
    return freeze(
        dest,
        dict(
            acceptance=False,
            field_evidence=False,
            blind=False,
            profiles=PROFILES,
            reference=REFERENCE,
            source_products={k: v[0] for k, v in PRODUCT.items()},
            summary=stats,
            study=rows,
        ),
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("context", type=Path)
    parser.add_argument("folder", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--download", action="store_true")
    args = parser.parse_args()
    print(evaluate(args.context, args.folder, args.output, args.download))
