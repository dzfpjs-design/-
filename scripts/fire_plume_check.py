"""Sensitivity check after scoring. Do not overwrite locked forecasts or use for release."""
import argparse
from pathlib import Path
from scripts.fire_onset import read, lock, require
from scripts.fire_plume_predict import expand, checked_plan
from scripts.fire_plume_results import assess, evaluate


def alternate(rows, rule):
    for row in rows:
        for model in ("single","fused"):
            scale = rule[model]["scale"]
            require(scale>=1,"Expected outward padding")
            row["inner_"+model] = row["dual"] or (
                expand(row[model],1/scale) if row[model] else None)
        if "secondary" in row:
            row["supplement"] = row["dual"] or row["secondary"]
    return rows


def run(root, folder):
    rule = checked_plan(folder/"dense")["rules"]
    result = {}
    for name in ("old","fresh"):
        rows = alternate(evaluate(root,folder,name),rule)
        methods = ["inner_single","inner_fused"]
        if name=="fresh":
            methods.append("supplement")
        result[name] = {k:assess(rows,k) for k in methods}
    lock(folder/"exploratory.json",result)
    return result


if __name__=="__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("root",type=Path)
    cli.add_argument("folder",type=Path)
    args = cli.parse_args()
    run(args.root,args.folder)
