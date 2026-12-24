"""mul_mat / mul_mat_id differential tests for every weight type."""
import numpy as np
import gg
import refq


def classify(err, bound):
    r = err / bound
    i = np.unravel_index(np.argmax(r), r.shape)
    worst = float(r[i])
    if not np.all(np.isfinite(err)):
        return "fault", float("inf"), i
    return ("fault" if worst > 1.0 else "ok"), worst, i


def x_dist(rng, shape, dist):
    if dist == "normal":
        return rng.standard_normal(shape).astype(np.float32)
    if dist == "extreme":  # drives int8 activations to +-127 and sums to their max
        s = np.sign(rng.standard_normal(shape)).astype(np.float32)
        return s * 3.0
    if dist == "outlier":
        x = rng.standard_normal(shape).astype(np.float32)
        x[rng.random(shape) < 0.005] *= 50
        return x
    raise ValueError(dist)


def run_mm(t, K, M, N, nth=1, buft=None, layout="contig", seed=0, wdist="normal", xdist="normal",
           a23=(1, 1), b23=(1, 1), use_ref=False, scale=None, dst="F32", xtype="F32"):
    rng = np.random.default_rng(seed)
    tid = gg.T[t]
    a2, a3 = a23
    b2, b3 = b23
    nA = M * a2 * a3
    raw, w, info = refq.make_weight(t, nA, K, rng, wdist)
    w4 = w.reshape(a3, a2, M, K)
    x = x_dist(rng, (b3, b2, N, K), xdist)
    if xtype == "F16":
        x = x.astype(np.float16).astype(np.float32)
    elif xtype == "BF16":
        x = gg.from_bf16(gg.to_bf16(x)).reshape(x.shape)
    g = gg.Graph()
    try:
        A = g.new(tid, [K, M, a2, a3], raw, weight=True)
        if xtype != "F32":
            Bt = g.new(gg.T[xtype], [K, N, b2, b3], x.astype(np.float16) if xtype == "F16" else gg.to_bf16(x).reshape(x.shape))
        elif layout == "perm":  # src1 stored as [K, b2, N, b3] then permuted to [K, N, b2, b3]
            xs = np.ascontiguousarray(x.transpose(0, 2, 1, 3))
            Bs = g.new(gg.T["F32"], [K, b2, N, b3], xs)
            Bt = g.permute(Bs, 0, 2, 1, 3)
        elif layout == "view":  # src1 is a row-strided view (padding between rows)
            pad = 32
            xs = np.zeros((b3, b2, N, K + pad), np.float32)
            xs[..., :K] = x
            Bs = g.new(gg.T["F32"], [K + pad, N, b2, b3], xs)
            Bt = g.view_4d(Bs, K, N, b2, b3, (K + pad) * 4, (K + pad) * 4 * N, (K + pad) * 4 * N * b2, 0)
        else:
            Bt = g.new(gg.T["F32"], [K, N, b2, b3], x)
        if gg.lib.needs_scale(tid) and scale is None:
            scale = "scalar"
        sv = None
        if scale is not None:
            sv = (rng.uniform(0.5, 2.0, 1) if scale == "scalar" else rng.uniform(0.5, 2.0, M)).astype(np.float32)
            S = g.new(gg.T["F32"], [len(sv)], sv)
            Cm = g.mul_mat_ext(A, Bt, S, None)
        else:
            Cm = g.mul_mat(A, Bt)
        if dst != "F32":
            gg.lib.set_type(Cm, gg.T[dst])
        bt = gg.EXTRA.get(buft) if buft else None
        if buft and bt is None:
            return {"status": "n/a"}
        res = g.run(Cm, nth, weight_buft=bt, use_ref=use_ref)
        if res is None:
            return {"status": "n/a"}
        got = res[0]  # (b3, b2, N, M)
    finally:
        g.close()
    r2, r3 = b2 // a2, b3 // a3
    ref = np.empty((b3, b2, N, M))
    bnd = np.empty((b3, b2, N, M))
    wm = refq.wmag(t, w).reshape(a3, a2, M, K)
    for i3 in range(b3):
        for i2 in range(b2):
            ww = w4[i3 // r3, i2 // r2]
            xx = x[i3, i2].astype(np.float64)
            ref[i3, i2] = xx @ ww.T
            bnd[i3, i2] = refq.mm_bound(t, ww, xx, wm[i3 // r3, i2 // r2])
    if sv is not None:  # one extra fp32 rounding for the scale multiply
        ref = ref * sv.astype(np.float64)
        bnd = bnd * sv.astype(np.float64) + np.abs(ref) * 2 * refq.U32
    if dst == "BF16":  # the result is rounded to bf16 (and a scale may be applied after that rounding)
        bnd = bnd * (1 + 2 * 2.0 ** -8) + np.abs(ref) * 2 * 2.0 ** -8 + 1e-38
    err = np.abs(got - ref)
    st, worst, idx = classify(err, bnd)
    # SUSPECT tier: compare with the activations converted exactly as ggml's from_float does;
    # only fp32 accumulation is left, so a much tighter (but not hard: a path may use another
    # activation format or round a tie differently) bound applies
    tight = None
    if sv is None and dst == "F32":
        xs = refq.sim_act(x, t)
        reft = np.empty_like(ref)
        bt2 = np.empty_like(ref)
        for i3 in range(b3):
            for i2 in range(b2):
                ww = w4[i3 // r3, i2 // r2]
                reft[i3, i2] = xs[i3, i2] @ ww.T
                bt2[i3, i2] = (refq.gamma(K + 8) + (refq.U16 if t in refq.HAS_MIN else 0)) * (np.abs(xs[i3, i2]) @ wm[i3 // r3, i2 // r2].T) + 1e-30
        tr = np.abs(got - reft) / bt2
        tight = float(np.nanmax(tr))
    return {"status": st, "ratio": worst, "tight": tight, "maxerr": float(np.nanmax(err)) if np.isfinite(err).any() else float("nan"),
            "where": [int(v) for v in idx], "dq": info, "got": float(got[idx]), "ref": float(ref[idx]),
            "bound": float(bnd[idx])}


def run_mm_id(t, K, M, N, n_exp=4, n_used=2, nth=1, seed=0, neg_ids=False, b_bcast=False, xdist="normal",
              scale=None, dst="F32"):
    """mul_mat_id: as [K, M, n_exp], b [K, n_b, N], ids [n_used, N] -> [M, n_used, N]."""
    rng = np.random.default_rng(seed)
    tid = gg.T[t]
    raw, w, info = refq.make_weight(t, M * n_exp, K, rng)
    w3 = w.reshape(n_exp, M, K)
    nb_ = 1 if b_bcast else n_used
    x = x_dist(rng, (N, nb_, K), xdist)
    ids = np.stack([rng.permutation(n_exp)[:n_used] for _ in range(N)]).astype(np.int32)
    if neg_ids:
        ids[rng.random(ids.shape) < 0.25] = -1
    g = gg.Graph()
    try:
        A = g.new(tid, [K, M, n_exp], raw, weight=True)
        Bt = g.new(gg.T["F32"], [K, nb_, N], x)
        I = g.new(gg.T["I32"], [n_used, N], ids)
        if gg.lib.needs_scale(tid) and scale is None:
            scale = "tensor"
        sv = None
        if scale is not None:
            shp = {"tensor": [1], "expert": [n_exp], "chexp": [M, n_exp]}[scale]
            sv = rng.uniform(0.5, 2.0, int(np.prod(shp))).astype(np.float32)
            S = g.new(gg.T["F32"], shp, sv)
            Cm = gg.lib.mul_mat_id_ext(g.ctx, A, Bt, I, S, None)
        else:
            Cm = g.mul_mat_id(A, Bt, I)
        if dst != "F32":
            gg.lib.set_type(Cm, gg.T[dst])
        res = g.run(Cm, nth)
        if res is None:
            return {"status": "n/a"}
        got = res[0][0]  # (N, n_used, M)
    finally:
        g.close()
    ref = np.zeros((N, n_used, M))
    bnd = np.full((N, n_used, M), 1e-30)
    wm = refq.wmag(t, w).reshape(n_exp, M, K)
    for n in range(N):
        for u in range(n_used):
            e = ids[n, u]
            if e < 0:
                continue
            xx = x[n, 0 if b_bcast else u].astype(np.float64)[None]
            ref[n, u] = (xx @ w3[e].T)[0]
            bnd[n, u] = refq.mm_bound(t, w3[e], xx, wm[e])[0]
            if sv is not None:
                f = {"tensor": lambda: sv[0], "expert": lambda: sv[e], "chexp": lambda: sv.reshape(n_exp, M)[e]}[scale]()
                ref[n, u] *= f
                bnd[n, u] = bnd[n, u] * f + np.abs(ref[n, u]) * 2 * refq.U32
    if dst == "BF16":
        bnd = bnd * (1 + 2 * 2.0 ** -8) + np.abs(ref) * 2 * 2.0 ** -8 + 1e-38
    err = np.abs(got - ref)
    st, worst, idx = classify(err, bnd)
    return {"status": st, "ratio": worst, "maxerr": float(np.nanmax(err)), "where": [int(v) for v in idx],
            "got": float(got[idx]), "ref": float(ref[idx]), "bound": float(bnd[idx]), "dq": info}


def run_hadamard(n, N, nth=1, src1="F32", layout="contig", seed=0, b23=(1, 1)):
    """mul_mat(H_n, x) with GGML_HINT_SRC0_IS_HADAMARD (CPU computes an FWHT instead of the product)."""
    rng = np.random.default_rng(seed)
    H = np.array([[1.0]])
    while H.shape[0] < n:
        H = np.block([[H, H], [H, -H]])
    H = H / np.sqrt(n)
    b2, b3 = b23
    x = rng.standard_normal((b3, b2, N, n)).astype(np.float32)
    if src1 == "F16":
        x = x.astype(np.float16).astype(np.float32)
    g = gg.Graph()
    try:
        A = g.new(gg.T["F32"], [n, n], H.astype(np.float32), weight=True)
        if layout == "perm":
            xs = np.ascontiguousarray(x.transpose(0, 2, 1, 3))
            Bs = g.new(gg.T[src1], [n, b2, N, b3], xs.astype(np.float16) if src1 == "F16" else xs)
            Bt = g.permute(Bs, 0, 2, 1, 3)
        else:
            Bt = g.new(gg.T[src1], [n, N, b2, b3], x.astype(np.float16) if src1 == "F16" else x)
        Cm = g.mul_mat(A, Bt)
        gg.lib.mul_mat_set_hint(Cm, 1)
        res = g.run(Cm, nth)
        if res is None:
            return {"status": "n/a"}
        got = res[0]
    finally:
        g.close()
    Hs = H.astype(np.float32).astype(np.float64)  # the matrix as stored
    ref = x.astype(np.float64) @ Hs.T
    # FWHT: log2(n) add/sub levels plus the 1/sqrt(n) scaling; the stored matrix differs
    # from the exact one by one fp32 rounding per entry
    L = int(np.log2(n)) if n > 1 else 0
    absum = np.abs(x.astype(np.float64)).sum(-1, keepdims=True) / np.sqrt(n)
    bnd = (refq.gamma(L + 3) + 2 * refq.U32) * absum + 1e-30
    err = np.abs(got - ref)
    st, worst, idx = classify(err, bnd + 0 * ref)
    return {"status": st, "ratio": worst, "maxerr": float(np.nanmax(err)), "where": [int(v) for v in idx],
            "got": float(got[idx]), "ref": float(ref[idx]), "bound": float((bnd + 0 * ref)[idx])}


def run_positive_control_ragged_q8_0(K=40, M=8, N=4, nth=1, seed=0):
    """Positive control (known, already reported upstream as llama.cpp #35414): a Q8_0
    weight whose row length is not a multiple of 32. Every stored block is filled; the
    reference is the product of the values actually stored. The harness must flag it."""
    rng = np.random.default_rng(seed)
    nblk = K // 32
    tid = gg.T["Q8_0"]
    g = gg.Graph()
    try:
        A = g.new(tid, [K, M], None, weight=True)
        # bytes per row as ggml lays the tensor out (divide first): 34 * (K // 32)
        rowb = 34 * nblk
        raw = np.zeros((M, rowb), np.uint8)
        w = np.zeros((M, K))
        for r in range(M):
            for b in range(nblk):
                raw[r, b * 34:b * 34 + 2] = np.frombuffer(np.float16(1 / 64).tobytes(), np.uint8)
                q = rng.integers(-8, 9, 32).astype(np.int8)
                raw[r, b * 34 + 2:b * 34 + 34] = q.view(np.uint8)
                w[r, b * 32:b * 32 + 32] = q / 64.0
        flat = np.zeros(gg.lib.nbytes(A), np.uint8)  # ggml_nbytes may exceed M*rowb for a ragged row
        flat[:raw.size] = raw.reshape(-1)
        g.data[A] = flat
        x = rng.uniform(-1, 1, (1, 1, N, K)).astype(np.float32)
        Bt = g.new(gg.T["F32"], [K, N], x)
        res = g.run(g.mul_mat(A, Bt), nth)
        got = res[0]
    finally:
        g.close()
    ref = x.astype(np.float64) @ w.T
    bnd = refq.mm_bound("Q8_0", w, x.astype(np.float64)) if K % 32 == 0 else \
        (np.abs(x.astype(np.float64)) @ np.abs(w).T) * (1 / 254 + refq.U16 + refq.gamma(K + 8)) + 1e-30
    err = np.abs(got - ref)
    st, worst, idx = classify(err, bnd)
    return {"status": st, "ratio": worst, "maxerr": float(np.nanmax(err)), "got": float(got[idx]), "ref": float(ref[idx])}
