"""Inspect the pinned Sage ONNX protobuf before handing any bytes to ORT.

Read only selected ONNX wire fields. No model imports, external weights,
custom domains, function bodies, graph attributes or executable deserialization.
This gate is specific to the audited file, not a validator for arbitrary graphs.
"""
from collections import Counter, defaultdict
import hashlib


SIZE = 222_140_990
PIN = '15b1d3759e7859a36f03fd1363ddc7e51a5811d58d6299f2d4b306b42954b8b5'
ALLOWED = set(("Cast Shape Constant Gather Mul Unsqueeze Concat Reshape Conv Relu MaxPool Add "
               "GlobalAveragePool Flatten Gemm ConstantOfShape Transpose Slice LSTM Squeeze MatMul "
               "Equal Where Expand ReduceMean Sub Pow Sqrt Div Softmax Erf").split())


def check(ok, reason):
    if not ok:
        raise ValueError(reason)


def fields(raw):
    """Walk bounded protobuf fields without interpreting tensor contents."""
    data = memoryview(raw)
    result = defaultdict(list)
    pos = 0

    def integer():
        nonlocal pos
        value = 0
        for shift in range(0, 64, 7):
            check(pos < len(data), 'Truncated protobuf')
            b = data[pos]
            pos += 1
            value |= (b & 127) << shift
            if b < 128:
                return value
        raise ValueError('Invalid varint')

    while pos < len(data):
        key = integer()
        tag, kind = divmod(key, 8)
        check(tag and kind in {0, 1, 2, 5}, 'Invalid protobuf wire type')
        if kind == 0:
            value = integer()
        else:
            length = integer() if kind == 2 else (8 if kind == 1 else 4)
            check(pos + length <= len(data), 'Truncated field')
            value = data[pos:pos+length]
            pos += length
        result[tag].append(value)
    return result


def value_type(value):
    value = fields(value)
    tensor = fields(fields(value[2][0])[1][0])
    dims = [p[1][0] if p[1] else bytes(p[2][0]).decode() for p in map(fields, fields(tensor[2][0])[1])]
    return bytes(value[1][0]).decode(), tensor[1][0], dims


def tensor(raw):
    data = fields(raw)
    check(not data[13] and not any(data[14]), 'External data rejected')


def inventory(raw):
    model = fields(raw)
    check(len(model[7]) == 1 and not model[20] and not model[25], 'Unexpected model graph')
    graph = fields(model[7][0])
    check(not graph[15], 'Sparse weights not expected')
    sets = [fields(v) for v in model[8]]
    check(len(sets) == 1 and not any(sets[0][1]), 'Unexpected operator domain')
    for source in graph[5]:
        tensor(source)
    ops = Counter()
    for n in graph[1]:
        node = fields(n)
        check(not any(node[7]) and len(node[4]) == 1, 'Custom operator not permitted')
        ops[bytes(node[4][0]).decode()] += 1
        for attr in node[5]:
            a = fields(attr)
            check(not any(a[k] for k in (6, 11, 22, 23)), 'Nested or sparse attribute rejected')
            for item in a[5] + a[10]:
                tensor(item)
    return dict(opset=sets[0][2][0], ops=dict(ops), weights=len(graph[5]),
                inputs=[value_type(x) for x in graph[11]],
                outputs=[value_type(x) for x in graph[12]])


def session(path):
    check(path.stat().st_size == SIZE, 'Unexpected ONNX length')
    data = path.read_bytes()
    check(hashlib.sha256(data).hexdigest() == PIN, 'Unverified weights')
    report = inventory(data)
    check(report['ops'].keys() == ALLOWED and report['opset'] == 10 and report['weights'] == 228,
          'Graph changed')
    check(report['inputs'] == [('input', 11, ['batch_size', 45, 2, 3, 224, 224])]
          and len(report['outputs']) == 1 and report['outputs'][0][:2] == ('output', 1),
          'Unexpected input or output')
    import onnxruntime as ort
    options = ort.SessionOptions()
    options.intra_op_num_threads = 3
    options.inter_op_num_threads = 1
    options.execution_mode = ort.ExecutionMode.ORT_SEQUENTIAL
    options.add_session_config_entry('session.intra_op.allow_spinning', '0')
    result = ort.InferenceSession(data, sess_options=options, providers=['CPUExecutionProvider'])
    result.disable_fallback()
    check(result.get_providers() == ['CPUExecutionProvider'], 'CPU-only replay required')
    return result, report
