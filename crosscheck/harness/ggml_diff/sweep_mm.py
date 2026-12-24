"""Sweep mul_mat / mul_mat_id over every weight type. One subprocess per type so
that an abort in ggml does not kill the sweep. Writes JSONL to --out.

usage: python3 sweep_mm.py --out results.jsonl [--types Q4_0,Q4_K] [--seeds 0]
"""
import argparse
import itertools
import json
import os
import subprocess
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))


def configs(t, bs):
    Ks = [bs * m for m in (1, 3, 5)] if bs > 1 else [32, 96, 288]
    MN = [1, 2, 3, 7, 17, 33]
    out = []
    K = Ks[1]
    for M, N in itertools.product(MN + [64], MN + [8, 65]):
        out.append(dict(K=K, M=M, N=N, nth=1 + (M * 7 + N) % 4))
    for K in Ks:
        out.append(dict(K=K, M=17, N=9, nth=3))
        out.append(dict(K=K, M=7, N=1, nth=1))
    big = dict(K=Ks[1], M=33, N=128, nth=4)
    out.append(big)
    for lay in ("perm", "view"):
        out.append(dict(K=K, M=7, N=9, nth=2, layout=lay, b23=(3, 2)))
        out.append(dict(K=K, M=7, N=1, nth=1, layout=lay, b23=(3, 2)))
    out.append(dict(K=Ks[1], M=7, N=9, nth=3, a23=(2, 1), b23=(6, 2)))
    out.append(dict(K=Ks[1], M=3, N=17, nth=4, a23=(1, 1), b23=(5, 3)))
    for xd in ("extreme", "outlier"):
        out.append(dict(K=Ks[1], M=17, N=9, nth=2, xdist=xd))
        out.append(dict(K=Ks[1], M=17, N=1, nth=1, xdist=xd))
    out.append(dict(K=Ks[1], M=17, N=9, nth=2, wdist="outlier"))
    out.append(dict(K=Ks[1], M=7, N=9, nth=2, use_ref=True))
    out.append(dict(K=Ks[1], M=7, N=9, nth=2, scale="channel"))
    for M, N, nth in [(7, 1, 1), (17, 9, 3), (33, 65, 4)]:
        out.append(dict(K=Ks[1], M=M, N=N, nth=nth, dst="BF16"))
    out.append(dict(K=Ks[1], M=7, N=9, nth=2, scale="channel", dst="BF16"))
    for buft in ("CPU_REPACK", "AMX"):
        for M, N in itertools.product((8, 16, 32, 64, 96), (1, 3, 4, 8, 17, 33, 65)):
            out.append(dict(K=Ks[1], M=M, N=N, nth=1 + (M + N) % 4, buft=buft))
        out.append(dict(K=Ks[2], M=32, N=16, nth=4, buft=buft, xdist="extreme"))
    return out


def id_configs(bs):
    K = bs * 3 if bs > 1 else 96
    out = []
    for N, M, ne, nu in [(1, 7, 4, 2), (3, 17, 4, 2), (9, 33, 8, 3), (33, 16, 4, 4), (64, 8, 2, 2)]:
        out.append(dict(K=K, M=M, N=N, n_exp=ne, n_used=nu, nth=1 + N % 4))
    out.append(dict(K=K, M=16, N=17, n_exp=4, n_used=2, nth=3, neg_ids=True))
    out.append(dict(K=K, M=16, N=17, n_exp=4, n_used=2, nth=2, b_bcast=True))
    out.append(dict(K=K, M=16, N=40, n_exp=3, n_used=3, nth=4, xdist="extreme"))
    for sc in ("tensor", "expert", "chexp"):
        out.append(dict(K=K, M=8, N=20, n_exp=3, n_used=2, nth=2, scale=sc))
    out.append(dict(K=K, M=8, N=33, n_exp=2, n_used=2, nth=3, dst="BF16"))
    out.append(dict(K=K, M=8, N=33, n_exp=2, n_used=2, nth=3, dst="BF16", scale="chexp", neg_ids=True))
    return out


def child(t, seeds, out):
    import suite_mm as s
    bs = s.refq.blck(t)
    with open(out, "a") as f:
        for seed in seeds:
            for kind, cfgs in (("mul_mat", configs(t, bs)), ("mul_mat_id", id_configs(bs))):
                for c in cfgs:
                    t0 = time.time()
                    try:
                        if kind == "mul_mat":
                            r = s.run_mm(t, seed=seed, **c)
                        else:
                            r = s.run_mm_id(t, seed=seed, **c)
                    except Exception as e:  # harness errors are recorded, not hidden
                        r = {"status": "error", "error": repr(e)}
                    r.update(op=kind, type=t, seed=seed, cfg=c, sec=round(time.time() - t0, 3))
                    f.write(json.dumps(r, default=str) + "\n")
                    f.flush()


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", required=True)
    ap.add_argument("--types", default=None)
    ap.add_argument("--seeds", default="0")
    ap.add_argument("--child", default=None)
    a = ap.parse_args()
    seeds = [int(x) for x in a.seeds.split(",")]
    if a.child:
        child(a.child, seeds, a.out)
        return
    sys.path.insert(0, HERE)
    import refq
    types = a.types.split(",") if a.types else refq.FTYPES + refq.QTYPES
    for t in types:
        p = subprocess.run([sys.executable, __file__, "--out", a.out, "--seeds", a.seeds, "--child", t],
                           cwd=HERE, capture_output=True, text=True)
        if p.returncode != 0:
            with open(a.out, "a") as f:
                f.write(json.dumps({"status": "crash", "type": t, "rc": p.returncode,
                                    "stderr": p.stderr[-2000:]}) + "\n")
        print(t, "rc", p.returncode, flush=True)


if __name__ == "__main__":
    main()
