"""Build a self-contained private comparison of the five frozen reference prompts."""
import base64
from hashlib import sha256
import json
import os
from pathlib import Path
import sys

from scripts.fire_quality_compare import checked, inputs, require

PIN = "685937343a1346b2fd1006dde34162269da753582860755be21495839cda5325"


def assemble(root, old, high, results):
    fixed = json.loads(checked(results, PIN))["fixed"]
    clips = []
    for name, clock, scale, standard, detailed in inputs(root, old, high):
        for prompt in fixed[name]["prompts"]:
            i = prompt["frame"]
            require(prompt["low"] == standard[i]["primary"] and prompt["high"] == detailed[i]["primary"])
            frames = []
            for offset in (-1, 0, 1):
                j = min(range(len(clock)), key=lambda t: abs((clock[t]-clock[i])*scale-offset))
                pair = []
                for rows, folder in ((standard, old/name/"relay"), (detailed, high/name/"relay90")):
                    data = checked(folder/f"{j:06}.jpg", rows[j]["jpeg"])
                    pair.append(dict(image=base64.b64encode(data).decode(), box=rows[j]["box"],
                                     score=round(rows[j]["primary"], 3)))
                frames.append(dict(ms=round((clock[j]-clock[0])*scale*1000), pair=pair))
            first = fixed[name]["standard"]["first_ms"]
            clips.append(dict(number=int(name[3:]), context=frames, broad=prompt["broad"], first=first))
    require(len(clips) == 5 and len({c["number"] for c in clips}) == 5)
    return sorted(clips, key=lambda c: (c["first"] is not None, c["number"]))


def build(root, old, high, results, output):
    payload = json.dumps(assemble(root, old, high, results), allow_nan=False, separators=(",", ":"))
    template = Path(__file__).with_suffix(".html").read_text()
    require("<" not in payload and template.count("__EXPOSURES__") == 1)
    data = template.replace("__EXPOSURES__", payload).encode()
    if output.exists():
        require(not output.is_symlink() and output.read_bytes() == data)
    else:
        with output.open("xb") as file:
            file.write(data)
    return sha256(data).hexdigest()


if __name__ == "__main__":
    os.umask(0o077)
    print(build(*map(Path, sys.argv[1:])))
