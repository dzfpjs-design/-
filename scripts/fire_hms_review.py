"""Build an offline, immutable smoke and thermal comparison for opened historical fires."""

import argparse
from base64 import b64encode
from hashlib import sha256
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory

from scripts import fire_hms_smoke as hms
from scripts.fire_independent_cases import OUTPUT
from scripts.fire_occurrence_review import INPUTS, LABELS, render, verified_json

CASES = '7f5be819413969c3ed4ccda4666d3da8bc7bdc2b048d3e8efb36b56fbfd19944'
JOINT = '10e37051b05c4173f1d1e8dc20f3867abf1a218fbc3df63f7b1c6739cf15ee67'
PAGE = "野火与卫星烟区核对.html"


def clipper(scene):
    """Clip before projection, densify the long geographic segments, then clip in pixels."""
    from pyproj import Transformer
    from shapely import box, intersection, transform

    left, bottom, right, top = scene["bounds"]
    hms.check(right - left == top - bottom == 10240)
    inverse = Transformer.from_crs(scene["epsg"], 4326, always_xy=True)
    forward = Transformer.from_crs(4326, scene["epsg"], always_xy=True)
    nearby = box(*inverse.transform_bounds(left - 100, bottom - 100, right + 100, top + 100))
    tile = box(left, bottom, right, top)

    def draw(polygon):
        shape = intersection(nearby, polygon).segmentize(0.001)
        aligned = intersection(transform(shape, forward.transform, interleaved=False), tile)
        rings = []
        stack = [aligned]
        while stack:
            part = stack.pop()
            if part.geom_type == 'Polygon' and part.area > 0:
                for ring in (part.exterior, *part.interiors):
                    vertices = [(round((x-left)/20, 2), round((top-y)/20, 2))
                                for x, y in ring.simplify(0.5).coords]
                    rings.append("M" + "L".join(f"{x},{y}" for x, y in vertices) + "Z")
            elif hasattr(part, "geoms"):
                stack.extend(part.geoms)
        hms.check(bool(rings), "Matched smoke outside image")
        return "".join(rings)
    return draw


def join(case, archive, context, layers):
    """Compare each individual point, never two arbitrary points within an incident."""
    hms.check(case['key'] == archive['key'] == context['key'])
    hms.check(archive['irwin'] == context['irwin'])
    active = [p for p in case['heat'] if p['t'] >= case['start']]
    earlier = repeated = prompt = False
    refs = set()
    for i, (point, row) in enumerate(zip(active, context['points'], strict=True)):
        hms.check(i == row['index'] and point['t'] == row['t'] and not row['date_gap'])
        point.update(current=row['current'], previous=row['previous'])
        for field, offset in (('current', 0), ('previous', hms.DAY)):
            t = point['t'] - offset
            for k in row[field]:
                refs.add(k)
                hms.check(layers[k]['start'] <= t and t + 60 <= layers[k]['end'])
        if row['current']:
            prompt |= row['t'] + 60 <= case['start'] + 900
            repeated |= bool(row['previous'])
            point['earlier'] = any(layers[k]['end'] < case['start'] for k in row['previous'])
            earlier |= point['earlier']
    case.update(earlier=earlier, repeated=repeated, prompt=prompt,
                smoky=bool(context['points_in_smoke']), cloud=bool(archive['exterior_scl']['cloud_or_shadow']))
    return sorted(refs)


def encode(path):
    mime = "image/png" if path.suffix == ".png" else "image/webp"
    return "data:" + mime + ";base64," + b64encode(path.read_bytes()).decode('ascii')


def build(root, out, work):
    path = root / "火场边界"
    history = json.loads(hms.verified(out/'independent.json', CASES))
    joint = json.loads(hms.verified(out/'smoke.json', JOINT))
    hms.check(joint['original'] == hms.EVENTS and joint['independent'] == CASES)
    hms.check(joint['archives'] == {str(y): s for y, s in hms.PINS.items()})
    hms.check(all(row[k] is False for row in (history, joint)
                  for k in ('field_evidence', 'acceptance', 'training')))
    cases = {v["key"]: v for v in history["events"]}
    events = json.loads(hms.verified(root/'独立火情核实-1218'/'observations.json', hms.EVENTS))
    evidence = {v["key"]: v for v in events["events"]}
    inputs = {s["key"]: s for s in verified_json(path / "inputs.json", INPUTS)}
    labels = {s["key"]: s for s in verified_json(path / "labels.json", LABELS) if s["usable"]}
    layers = joint['layers']
    shapes = {}
    for year in hms.PINS:
        rows, _, _ = hms.parse(hms.source(out/'source', year, False), year)
        for record in rows:
            if record.index in layers:
                hms.check(layers[record.index] == {k: getattr(record, k)
                                                  for k in ('start', 'end', 'satellite', 'density')})
                shapes[record.index] = record.shape
    hms.check(shapes.keys() == layers.keys())
    cards = []
    for context in joint['cases']:
        key = context['key']
        scene = inputs[key]
        c = render(path, scene, labels[key], evidence[key], work)
        refs = join(c, cases[key], context, layers)
        project = clipper(scene)
        c['paths'] = {k: project(shapes[k]) for k in refs}
        c['assets'] = [encode(work/(key + s)) for s in ('-0.webp', '-1.webp', '.png')]
        cards.append(c)
    hms.check(len(cards) == len(cases) == 110 and {c['key'] for c in cards} == cases.keys())
    cards.sort(key=lambda c: (not c['earlier'], not c['repeated'], not c['smoky'], -c['start']))
    print({k: sum(bool(c[k]) for c in cards) for k in ('active', 'smoky', 'repeated', 'earlier', 'prompt')})
    return dict(joint=True, layers=layers, cases=cards)


def run(root):
    root = root.resolve()
    out = root / OUTPUT
    hms.private_folder(out)
    with TemporaryDirectory(dir=out) as scratch:
        data = build(root, out, Path(scratch))
    raw = json.dumps(data, allow_nan=False, separators=(",", ":")).replace("<", r"\u003c")
    template = Path(__file__).with_name("fire_occurrence_review.html").read_text()
    hms.check(template.count("/*DATA*/null") == 1)
    html = template.replace("/*DATA*/null", raw).replace("img-src 'self' file:", "img-src data:").encode()
    target = out / PAGE
    try:
        hms.publish(target, html)
    except FileExistsError:
        hms.verified(target, sha256(html).hexdigest())
    print(sha256(html).hexdigest(), len(html))


if __name__ == "__main__":
    os.umask(0o077)
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("root", type=Path)
    run(cli.parse_args().root)
