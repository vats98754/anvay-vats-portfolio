"""Run a family of cases over several seeds.  usage: python run.py <module> [--seeds 3] [--filter substr]
Writes results/<module>.jsonl next to this file's crosscheck/results directory and prints a summary."""
import argparse, importlib, json, os, sys, time, traceback
from collections import Counter
sys.path.insert(0, os.path.dirname(__file__))
from core import check  # noqa: E402
import numpy as np  # noqa: E402

ap = argparse.ArgumentParser()
ap.add_argument("module")
ap.add_argument("--seeds", type=int, default=3)
ap.add_argument("--filter", default="")
ap.add_argument("--out", default=None)
args = ap.parse_args()
mod = importlib.import_module(args.module)
outdir = os.path.join(os.path.dirname(__file__), "..", "..", "results", "ort_diff")
os.makedirs(outdir, exist_ok=True)
outp = args.out or os.path.join(outdir, f"{args.module}.jsonl")
cnt = Counter(); flagged = {}
t0 = time.time()
with open(outp, "w") as f:
    for cid, kw in mod.cases():
        if args.filter and args.filter not in cid:
            continue
        verdicts = []
        for seed in range(args.seeds):
            rng = np.random.default_rng(seed)
            try:
                model, feeds, refs, bounds = mod.make_case(rng, **kw)
                r = check(cid, model, feeds, refs, bounds)
            except Exception as e:  # noqa: BLE001
                r = {"case": cid, "verdict": "HARNESS_ERROR", "error": traceback.format_exc()[-400:]}
            r["seed"] = seed
            f.write(json.dumps(r) + "\n")
            verdicts.append(r["verdict"])
        # a case is FAULT only if every seed says FAULT
        v = "FAULT" if all(x == "FAULT" for x in verdicts) else (
            "FAULT_SOME_SEEDS" if "FAULT" in verdicts else max(set(verdicts), key=verdicts.count))
        cnt[v] += 1
        if v not in ("ok", "suspect"):
            flagged[cid] = verdicts
            print(cid, verdicts, flush=True)
print(f"== {args.module}: {dict(cnt)}  ({time.time()-t0:.0f}s)  -> {outp}")
