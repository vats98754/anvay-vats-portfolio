"""Check the tolerance model itself, independent of ggml's kernels.

1. False alarms: a simulated *correct* implementation (activations quantized exactly
   as the CPU does, then fp32 accumulation in a random order) must never exceed the
   hard bound. Reports the max ratio over many trials (must be < 1).
2. Detection power: simulated *buggy* implementations (one block's scale read from
   the neighbouring block; one element dropped; activations scaled by (1+2^-7))
   must be flagged. Reports the fraction flagged.

usage: python3 validate_bounds.py [trials]
"""
import sys
import numpy as np
import gg
import refq

TYPES = ["Q4_0", "Q4_1", "Q5_0", "Q8_0", "Q2_K", "Q4_K", "Q6_K", "IQ2_XXS", "IQ4_NL", "IQ4_XS", "MXFP4", "TQ2_0",
         "Q1_0", "F16", "BF16", "F32"]


def fp32_dot_random_order(w, x, rng):
    """sum_k w_k x_k with fp32 products and fp32 accumulation in a random order."""
    p = (w.astype(np.float32) * x.astype(np.float32)).astype(np.float32)
    p = p[rng.permutation(p.size)]
    acc = np.float32(0)
    for v in p:
        acc = np.float32(acc + v)
    return float(acc)


def main():
    trials = int(sys.argv[1]) if len(sys.argv) > 1 else 40
    rng = np.random.default_rng(123)
    worst_ok = {}
    flagged = {"swap_scale": [0, 0], "drop_elem": [0, 0], "scale_x": [0, 0]}
    tflag = {"swap_scale": 0, "drop_elem": 0, "scale_x": 0}
    tworst = {}
    for t in TYPES:
        bs = refq.blck(t)
        K = bs * 3 if bs > 1 else 96
        wmax = 0.0
        for tr in range(trials):
            raw, w, _ = refq.make_weight(t, 1, K, rng, "outlier" if tr % 3 == 0 else "normal")
            x = (rng.standard_normal((1, K)) * (3.0 if tr % 2 else 1.0)).astype(np.float32)
            xs = refq.sim_act(x, t)
            ref = float((x.astype(np.float64) @ w.T)[0, 0])
            bnd = float(refq.mm_bound(t, w, x.astype(np.float64))[0, 0])
            got = fp32_dot_random_order(w[0], xs[0], rng)
            wmax = max(wmax, abs(got - ref) / bnd)
            reft = float(xs[0] @ w[0])
            tb = (refq.gamma(K + 8) + (refq.U16 if t in refq.HAS_MIN else 0)) * float(np.abs(xs[0]) @ refq.wmag(t, w)[0]) + 1e-30
            tworst[t] = max(tworst.get(t, 0), abs(got - reft) / tb)
            # buggy variants
            if bs > 1 and K >= 2 * bs:
                wb = w[0].copy()
                b0 = slice(0, bs)
                s0 = np.abs(wb[b0]).max()
                s1 = np.abs(wb[bs:2 * bs]).max()
                if s0 > 0:
                    wb[b0] = wb[b0] * (s1 / s0)
                g = fp32_dot_random_order(wb, xs[0], rng)
                flagged["swap_scale"][0] += abs(g - ref) > bnd
                tflag["swap_scale"] += abs(g - reft) > tb
                flagged["swap_scale"][1] += 1
            j = int(np.argmax(np.abs(w[0] * x[0])))
            xd = xs[0].copy()
            xd[j] = 0
            g = fp32_dot_random_order(w[0], xd, rng)
            flagged["drop_elem"][0] += abs(g - ref) > bnd
            tflag["drop_elem"] += abs(g - reft) > tb
            flagged["drop_elem"][1] += 1
            g = fp32_dot_random_order(w[0], xs[0] * (1 + 2.0 ** -7), rng)
            flagged["scale_x"][0] += abs(g - ref) > bnd
            tflag["scale_x"] += abs(g - reft) > tb
            flagged["scale_x"][1] += 1
        worst_ok[t] = wmax
    print("correct-implementation max |err|/bound per type (must be < 1):")
    for t, v in worst_ok.items():
        print(f"  {t:8s} {v:.3f}")
    print("false alarms:", sum(v >= 1 for v in worst_ok.values()), "of", len(worst_ok), "types")
    print("SUSPECT tier (exact activation simulation) on the correct implementation, max ratio:",
          f"{max(tworst.values()):.3f}")
    print("detection power on injected bugs (FAULT tier hard bound | SUSPECT tier):")
    for k, (a, b) in flagged.items():
        print(f"  {k:10s} {a}/{b} | {tflag[k]}/{b}")


if __name__ == "__main__":
    main()
