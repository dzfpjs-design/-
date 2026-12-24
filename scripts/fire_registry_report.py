"""Generate an offline, read-only source comparison for the archive custodian."""
from collections import defaultdict
import json
from pathlib import Path

from scripts.fire_blind_infer import check
from scripts.fire_blind_server import private_folder, publish


def display_data(data):
    """Expose only public registry references, sample intervals and aggregate coverage."""
    catalog, views = data["catalog"], data["views"]
    cameras, clips = defaultdict(list), defaultdict(list)
    for v in views:
        cameras[v["uid"]].append(v)
        clips[v["clip"]].append(v)
    targets = sorted(cameras,key=lambda k:(catalog[k]["start"],catalog[k]["number"]))
    ids = {k:n for n,k in enumerate(targets)}

    def reference(k):
        source = catalog[k]
        return dict(name=source["name"] or source["number"], number=source["number"],
                    start=source["start"], index=ids.get(k))

    def span(view):
        return dict(**reference(view["uid"]), begin=view["epochs"][0], end=view["epochs"][-1],
                    coverage=view.get("coverage"))

    def detail(v):
        group = sorted(clips[v["clip"]], key=lambda row:row["epochs"][0])
        peers = []
        for r in v["rivals"]:
            peers.append(dict(**reference(r["uid"]),
                **{k:r[k] for k in ("initial","mapped","original","prior","possible","open_end",
                                     "revised","added","unplaced")}))
        return dict(camera=v["camera"], station=v.get("station",v["camera"]),
                    extra=v["kind"]=="extra",linked=v["cross_group"],
                    center=v["center_deg"], width=v["hfov"], target=v["target"],
                    periods=[span(w) for w in group], rivals=peers)

    items = []
    for k in targets:
        rows = sorted(cameras[k],key=lambda v:v["kind"]=="extra")
        flags = []
        if any(v["shared"] for v in rows):
            flags.append("shared")
        if any(v["cross_group"] for v in rows):
            flags.append("linked")
        if any(r["possible"] and not r["original"] for v in rows for r in v["rivals"]):
            flags.append("new")
        if any(v["unplaced"] for v in rows):
            flags.append("missing")
        if any(v["other"] for v in rows):
            flags.append("other")
        for v in rows:
            if c := v.get("coverage"):
                if c["both"] < c["total"]:
                    flags.append("gap")
                if c["multiple"]:
                    flags.append("multi")
        items.append(dict(**reference(k), flags=flags, views=[detail(v) for v in rows]))
    return dict(records=items, reviewed="closed_export" in data)


def render(data, path):
    private_folder(path.parent)
    body = json.dumps(display_data(data),ensure_ascii=False,allow_nan=False,separators=(",",":"))
    # Untrusted station names and public labels stay in a JSON text node.
    html = Path(__file__).with_suffix(".html").read_text(encoding="utf-8")
    check(html.count("<!--catalog-->")==1)
    raw = html.replace("<!--catalog-->",body.replace("<","\\u003c")).encode("utf-8")
    try:
        publish(path,raw)
    except FileExistsError:
        check(not path.is_symlink() and path.is_file() and path.read_bytes()==raw,
              "Report changed. Keep previous copies in separate directories.")
