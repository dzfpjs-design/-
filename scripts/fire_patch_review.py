"""Local inspection of first-minute smoke and new false prompts on confirmed clear photos."""

from hashlib import sha256
from html import escape
import json
import os
from pathlib import Path
import sys

from scripts import fire_patch_assess as test, fire_patch_verify as verify
from scripts.fire_archive_clips import read
from scripts.fire_blind_infer import check, freeze, publish, private_folder

ORIGINAL = "c965c88c53a9e26e8b7b45b86d9a973db73d7b709706cc33a4db7a5a20bbbccc"
PAIRED = "a79ae0429a72f9b71da2d5cdf73118b8d21c2dfae98251d52e046fe41821c04a"


def build(root, previous, before, older, target):
    private_folder(target)
    analysis = json.loads(read(target / "专项对照.json", ORIGINAL))
    both = json.loads(read(target / "同区复核.json", PAIRED))
    check(all(v["prediction"] == verify.INDEX and not v["deploy"] and not v["field_evidence"]
              and not v["acceptance"] for v in (analysis, both)))
    packet = json.loads(read(older / "位置追溯.json", analysis["assessment"]))
    images = test.assess.replay.inputs(root, previous)
    baseline = json.loads(read(before / "同日起点复测/原模型/baseline.json", test.assess.BASELINE))["rows"]
    consensus = verify.agreed(target)
    refined = dict(test.infer.forecasts(target, verify.INDEX))["contrast"]
    shifted = test.infer.select(refined, "strict", "box")
    clear, marked = [], []

    def frame(k, group, boxes, base, t=None):
        guesses = {name: base or value for name, value in consensus[k].items()}
        choices = dict(current=base, corrected=base or shifted[k], **guesses)
        return dict(url=test.review.photo(root, target, images[group][k], k), time=t, boxes=boxes,
                    choices={name: test.review.locate(v, boxes) for name, v in choices.items()})

    for g in packet["groups"]:
        series = [frame(f["key"], "reset", f["boxes"], f["selected"]["current"], f["seconds"])
                  for f in g["frames"]]
        marked.append(dict(frames=series, name=g["date"]+" · "+g["site"].upper(), outside=g["outside"]))
    for k, _, boxes in test.assess.france.references(root):
        if boxes == [] and not baseline[k] and consensus[k]["original"]:
            clear.append(dict(frames=[frame(k, "france", [], None)], name="无烟照片", outside=False))
    check(len(marked) == 50 and sum(len(r["frames"]) for r in marked) == 94)
    check(len(clear) == analysis["report"]["contrast_strict_before"]["photos"]["negative"]["response"]
          - analysis["report"]["current"]["photos"]["negative"]["response"])
    for name, result in [("original", analysis["report"]["contrast_strict_before"]),
                         ("corrected", analysis["report"]["contrast_strict_box"]),
                         ("pair", both["report"]["pair"]), ("triple", both["report"]["triple"])]:
        check(sum(any(f["choices"][name]["ok"] for f in r["frames"]) for r in marked)
              == result["minute"]["all"]["iou50"])
        check(sum(bool(r["frames"][0]["choices"][name]["box"]) for r in clear)
              == result["photos"]["negative"]["response"] - analysis["report"]["current"]["photos"]["negative"]["response"])
    source = Path(__file__).with_suffix(".html").read_text(encoding="utf8")
    check(source.count("{{DATA}}") == 1)
    payload = escape(json.dumps(dict(marked=marked, clear=clear), ensure_ascii=False), quote=False)
    page = source.replace("{{DATA}}", payload).encode()
    output = target / "烟羽与干扰复核.html"
    if output.exists():
        check(not output.is_symlink() and output.read_bytes() == page)
    else:
        publish(output, page)
    return freeze(target / "画面核验.json", dict(
        source=ORIGINAL, consensus=PAIRED, page=sha256(page).hexdigest(), clips=len(marked), clear=len(clear),
        acceptance=False, field_evidence=False))


if __name__ == "__main__":
    os.umask(0o077)
    print(build(*map(Path, sys.argv[1:])))
