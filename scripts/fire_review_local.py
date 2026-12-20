"""Fixed local specialist for offline camera-worker integration. No network or application credentials."""
import json
import os
from pathlib import Path
import subprocess
import sys

REVISION = "ae17d4a96ffac366b5f09b23756a2dddb0e91d828412fe0975dac6e96af0b1de"
PINS = ("a57792ebf357366d93c1ab01f9e9054c306ed2fad6cddf8df5fc2bd2df9005bf",
        "a79cedbe557230f2e16af2a3506cd524dcb6afd2a8fdd9c1c5b9173b5d8c94e6")
LIMIT = 8*1024*1024


class LocalReview:
    """Interpreter and library locations are supplied by the local operator only."""

    def __init__(self, python, root, bundle, libraries=()):
        paths = [Path(v) for v in (python, root, bundle, *libraries)]
        if not all(p.is_absolute() and p.exists() for p in paths):
            raise ValueError("Incomplete local model installation")
        self.command = [str(python), "-B", "-I", str(Path(__file__).resolve()), *map(str, paths[1:])]

    def __call__(self, raw):
        if not isinstance(raw, bytes) or not 0 < len(raw) <= LIMIT:
            raise ValueError("Invalid photo")
        process = subprocess.run(self.command, input=raw, check=True, timeout=15,
                                 stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, close_fds=True,
                                 env={"PATH": os.defpath, "LANG": "C.UTF-8", "OMP_NUM_THREADS": "1",
                                      "OPENBLAS_NUM_THREADS": "1", "VECLIB_MAXIMUM_THREADS": "1"})
        return json.loads(process.stdout)

    def lane(self, workspace, *, node=None):
        from generic_agents.fire_parallel_review import ReviewLane
        return ReviewLane(workspace, PINS, REVISION, self, node=node)


def locate(root, bundle, raw):
    import torch
    from scripts import fire_station_runtime as runtime
    if not 0 < len(raw) <= LIMIT:
        raise ValueError("Invalid input")
    torch.set_num_threads(1)
    model = runtime.Local(bundle, REVISION, root/runtime.core.net.HOME/"权重",
                          root/"SmokeyNet/smokeynet.onnx")
    output = model.predict(raw)["contrast"]
    return output["before"] if output and output["prompt"] else None


if __name__ == "__main__":
    if not sys.flags.isolated or len(sys.argv) < 3:
        raise SystemExit(2)
    project = Path(__file__).resolve().parents[1]
    sys.path[:0] = [str(project/"src"), str(project)]
    sys.path.extend(sys.argv[3:])
    print(json.dumps(locate(Path(sys.argv[1]), Path(sys.argv[2]), sys.stdin.buffer.read(LIMIT+1)), allow_nan=False))
