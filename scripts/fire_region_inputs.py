"""Lock detector proposals for model fitting and calibration, excluding replay frames."""

from hashlib import sha256
from pathlib import Path
import sys

from scripts import fire_restart_consensus as pair
from scripts.fire_blind_infer import check, digest, freeze
from scripts.fire_blind_server import private_folder


def build(root, previous, horizon, out):
    from scripts import fire_canopy as net, fire_horizon_data as data

    rows, files = data.rows(root, previous, horizon / "补充图像")
    check(len(rows["train"]) == 841 and len(rows["valid"]) == 195)
    out.mkdir(mode=0o700, exist_ok=True)
    private_folder(out)
    for split in ("valid", "train"):
        directory = out / split
        directory.mkdir(mode=0o700, exist_ok=True)
        private_folder(directory)
        chosen = {r["digest"]: (root, files[r["digest"]]) for r in rows[split]}
        plan = freeze(directory / "plan.json", dict(
            split=split, sources=digest(rows[split]), keys=sorted(chosen),
            models=net.MODELS, field_evidence=False, acceptance=False,
            software=[sha256(Path(f).read_bytes()).hexdigest() for f in
                      (__file__, net.__file__, net.images.runtime.__file__, pair.__file__, data.__file__)],
            versions=[net.cv2.__version__, net.np.__version__, net.ort.__version__],
        ))
        records = pair.infer(directory, root / net.HOME / "权重", chosen, plan, 3)
        for entry in records.values():
            check(entry.keys() == set(pair.MODELS))
            for boxes in entry.values():
                pair.valid(boxes)
        token = freeze(directory / "outputs.json", dict(plan=plan, rows=records))
        print(split, token, flush=True)


if __name__ == "__main__":
    build(*map(Path, sys.argv[1:]))
