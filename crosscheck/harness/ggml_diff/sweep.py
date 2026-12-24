"""Generic crash-isolated sweep runner.

A suite module exposes CONFIGS() -> list of (function_name, kwargs). Each config
is run in a child process (resumed after a crash at the next index), results go
to a JSONL file, one line per config.

usage: python3 sweep.py --suite cfg_attn --out r.jsonl [--seeds 0,1,2]
"""
import argparse
import importlib
import json
import os
import subprocess
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)


def child(suite, start, seeds, out, marker):
    mod = importlib.import_module(suite)
    cfgs = mod.CONFIGS()
    jobs = [(c, s) for c in cfgs for s in seeds]
    with open(out, "a") as f:
        for i in range(start, len(jobs)):
            (fname, kw), seed = jobs[i]
            with open(marker, "w") as m:
                m.write(str(i))
            mname, fn = fname.split(".")
            func = getattr(importlib.import_module(mname), fn)
            t0 = time.time()
            try:
                r = func(seed=seed, **kw)
            except Exception as e:
                r = {"status": "error", "error": repr(e)[:500]}
            r.update(op=fname, cfg=kw, seed=seed, sec=round(time.time() - t0, 3))
            f.write(json.dumps(r, default=str) + "\n")
            f.flush()
    with open(marker, "w") as m:
        m.write("done")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--suite", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--seeds", default="0")
    ap.add_argument("--child-start", type=int, default=None)
    a = ap.parse_args()
    seeds = [int(x) for x in a.seeds.split(",")]
    marker = a.out + ".marker"
    if a.child_start is not None:
        child(a.suite, a.child_start, seeds, a.out, marker)
        return
    start = 0
    mod = importlib.import_module(a.suite)
    n = len(mod.CONFIGS()) * len(seeds)
    while start < n:
        p = subprocess.run([sys.executable, __file__, "--suite", a.suite, "--out", a.out, "--seeds", a.seeds,
                            "--child-start", str(start)], cwd=HERE, capture_output=True, text=True)
        st = open(marker).read().strip() if os.path.exists(marker) else "done"
        if p.returncode == 0 or st == "done":
            break
        i = int(st)
        cfgs = mod.CONFIGS()
        jobs = [(c, s) for c in cfgs for s in seeds]
        (fname, kw), seed = jobs[i]
        with open(a.out, "a") as f:
            f.write(json.dumps({"status": "crash", "op": fname, "cfg": kw, "seed": seed, "rc": p.returncode,
                                "stderr": p.stderr[-1500:]}, default=str) + "\n")
        start = i + 1
    os.path.exists(marker) and os.remove(marker)


if __name__ == "__main__":
    main()
