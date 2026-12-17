"""Frozen YOLO11n feature maps for causal smoke localization. No labels in the cache."""
from concurrent.futures import ProcessPoolExecutor
from hashlib import sha256
from pathlib import Path
from time import perf_counter
import argparse
import io
import json
import os
import tempfile

import numpy as np

from scripts.fire_bench import PRIMARY
from scripts.fire_crop_localization import SOURCES, PINS
from scripts.fire_lens_detect import pack


FILES = {key: (base, inputs, PINS[inputs]) for key, (base, inputs, _, _) in SOURCES.items()}
FILES.update({
    'train': ('样本库', '烟羽专用训练/history/train.json',
              '74bd084f815471db1e057b9235868ccd44e5b18f45a4c7ef14d5261bf11404b1'),
    'valid': ('样本库', '烟羽专用训练/history/valid.json',
              '4c664593ff66e00da711e11404379a02b1a41a70cbed661a6e49a4fe977b5142'),
})
SIZES = (160, 80, 40)
KEEP = 16
COUNT = sum(s*s for s in SIZES)


def digest(raw):
    return sha256(raw).hexdigest()


def checked(file, expected):
    raw = file.read_bytes()
    if digest(raw) != expected:
        raise ValueError('Mismatched file ' + file.name)
    return raw


def store(file, raw):
    file.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=file.parent, delete=False) as handle:
        tmp = Path(handle.name)
        handle.write(raw)
        handle.flush()
        os.fsync(handle.fileno())
    try:
        try:
            os.link(tmp, file)
        except FileExistsError:
            checked(file, digest(raw))
    finally:
        tmp.unlink()
    return digest(raw)


def seal(file, obj):
    return store(file, json.dumps(obj, sort_keys=True, separators=(',', ':'), allow_nan=False).encode())


def manifest(root, part, labels=False):
    _, src, pin = FILES[part]
    rows = json.loads(checked(root / src, pin))
    if len({r['digest'] for r in rows}) != len(rows):
        raise ValueError('Repeated sample in ' + part)
    if labels:
        return rows
    keys = ('group', 'site', 'digest', 'file', 'size', 'stamp')
    return [{k: row[k] for k in keys} for row in rows]


def export():
    """Expose only the fixed local detector's last classification features and logits."""
    import onnx
    weights = checked(Path(os.environ['GA_SMOKE_PRIMARY_ONNX']), PRIMARY)
    net = onnx.shape_inference.infer_shapes(onnx.load_model_from_string(weights))
    shapes = {a.name: a for a in net.graph.value_info}
    params = {p.name: p for p in net.graph.initializer}
    channels = []
    for i, side in enumerate(SIZES):
        target = f'/model.23/cv3.{i}/cv3.{i}.2/Conv'
        head, = [node for node in net.graph.node if node.name == target]
        kernel = onnx.numpy_helper.to_array(params[head.input[1]])
        if kernel.shape != (1, 64, 1, 1):
            raise ValueError('Unexpected smoke classification head')
        channels.append(np.argsort(-np.abs(kernel.ravel()), kind='stable')[:KEEP].tolist())
        for name, width in [(head.input[0], 64), (head.output[0], 1)]:
            out = shapes[name]
            if [x.dim_value for x in out.type.tensor_type.shape.dim] != [1, width, side, side]:
                raise ValueError('Unexpected feature map shape')
            net.graph.output.append(out)
    onnx.checker.check_model(net)
    return net.SerializeToString(), channels


def init(graph, channels):
    import cv2
    import onnxruntime as ort
    global session, selected
    cv2.setNumThreads(1)
    opt = ort.SessionOptions()
    opt.intra_op_num_threads = opt.inter_op_num_threads = 1
    session = ort.InferenceSession(graph, opt, providers=['CPUExecutionProvider'])
    selected = channels


def infer(image):
    batch, geo = pack(image, 1280, True)
    raw, *heads = session.run(None, {session.get_inputs()[0].name: batch})
    if raw.shape != (1, 5, COUNT) or len(heads) != 6:
        raise ValueError('Unexpected prediction geometry')
    planes = []
    for i, side in enumerate(SIZES):
        feats, scores = heads[2*i:2*i+2]
        planes.append(np.vstack([scores[0], feats[0, selected[i]]]).reshape(KEEP+1, side*side))
    grids = np.column_stack(planes)
    probability = 1 / (1 + np.exp(-grids[0].clip(-80, 80)))
    if not np.allclose(probability, raw[0, 4], atol=2e-6, rtol=0):
        raise ValueError('Logit does not describe corresponding anchor')
    values = np.vstack([raw[0, :4], grids]).astype(np.float16)
    if not np.isfinite(values).all():
        raise ValueError('Nonfinite feature map')
    return values, geo


def extract(job):
    import cv2
    base, row, target, recipe = job
    start = perf_counter()
    key = row['digest']
    file = target / (key + '.npy')
    record = file.with_suffix('.json')
    src = (base / row['file']).resolve()
    if not src.is_relative_to(base.resolve()):
        raise ValueError('Unsafe input path')
    blob = checked(src, key)
    if record.exists():
        result = json.loads(record.read_bytes())
        if result['key'] != key or result['recipe'] != recipe:
            raise ValueError('Different checkpoint')
        checked(file, result['sha'])
        return result
    img = cv2.imdecode(np.frombuffer(blob, np.uint8), cv2.IMREAD_COLOR | cv2.IMREAD_IGNORE_ORIENTATION)
    if img is None or list(img.shape[1::-1]) != row['size']:
        raise ValueError('Image size mismatch')
    data, geo = infer(img)
    buf = io.BytesIO()
    np.save(buf, data, allow_pickle=False)
    result = dict(key=key, recipe=recipe, geo=geo, sha=store(file, buf.getvalue()),
                  ms=round((perf_counter()-start)*1000, 2))
    seal(record, result)
    return result


def run(root, output, workers, parts):
    import cv2
    import onnx
    import onnxruntime
    from scripts import fire_lens_detect
    if not 1 <= workers <= 10:
        raise ValueError('Choose 1–10 CPU workers')
    graph, channels = export()
    signature = seal(output/'recipe.json', dict(graph=digest(graph), channels=channels,
        detector=PRIMARY, versions=[cv2.__version__, np.__version__, onnx.__version__, onnxruntime.__version__],
        source=[digest(Path(path).read_bytes()) for path in (__file__, fire_lens_detect.__file__)]))
    with ProcessPoolExecutor(workers, initializer=init, initargs=(graph,channels)) as pool:
        for part in parts:
            samples = manifest(root, part)
            jobs = [(root / FILES[part][0], row, output/'cache', signature) for row in samples]
            rows = []
            for i, result in enumerate(pool.map(extract, jobs), 1):
                rows.append(result)
                if i % 200 == 0:
                    print(part, i, len(samples), flush=True)
            written = seal(output/(part+'.json'), dict(recipe=signature, data=FILES[part][2], rows=rows))
            print(part, len(rows), written, flush=True)


if __name__=='__main__':
    os.umask(0o077)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('root', type=Path)
    parser.add_argument('output', type=Path)
    parser.add_argument('--workers', type=int, default=4)
    parser.add_argument('--parts', nargs='+', choices=FILES, default=['train', 'valid', *SOURCES])
    args = parser.parse_args()
    run(args.root, args.output, args.workers, args.parts)
