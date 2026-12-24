"""soft_max_ext and flash_attn_ext against float64 references with hard bounds."""
import math
import os
import numpy as np
import gg
import refq
from suite_mm import classify

U = refq.U32
C_EXP = 16 * U  # generous relative error allowance for expf/tanhf (libm and SIMD approximations are <= 4 ulp)


def alibi_slopes(n_head, max_bias):
    if max_bias <= 0:
        return np.ones(n_head)
    n2 = 1 << int(math.floor(math.log2(n_head)))
    m0 = 2.0 ** (-max_bias / n2)
    m1 = 2.0 ** (-(max_bias / 2.0) / n2)
    return np.array([m0 ** (h + 1) if h < n2 else m1 ** (2 * (h - n2) + 1) for h in range(n_head)])


def make_mask(rng, shape, kind):
    m = np.zeros(shape, np.float32)
    if kind == "causal":  # shape (..., N, nkv): row i may see keys <= i + (nkv - N)
        N, nkv = shape[-2], shape[-1]
        i = np.arange(N)[:, None]
        j = np.arange(nkv)[None, :]
        m = np.where(j <= i + (nkv - N), 0.0, -np.inf).astype(np.float32) + 0 * m
    elif kind == "random":
        m = rng.uniform(-3, 1, shape).astype(np.float32)
        m[rng.random(shape) < 0.3] = -np.inf
    elif kind == "allinf_rows":
        m = rng.uniform(-1, 1, shape).astype(np.float32)
        m[..., ::3, :] = -np.inf
    return m.astype(np.float16).astype(np.float32)


# ---------------------------------------------------------------- soft_max_ext
def run_softmax(ne0, ne1, ne2, ne3, nth=1, scale=1.0, max_bias=0.0, mask=None, mask_f16=True,
                mask_bcast=(1, 1), sinks=False, seed=0, xscale=3.0):
    rng = np.random.default_rng(seed)
    x = (rng.standard_normal((ne3, ne2, ne1, ne0)) * xscale).astype(np.float32)
    g = gg.Graph()
    try:
        X = g.new(gg.T["F32"], [ne0, ne1, ne2, ne3], x)
        M = None
        if mask:
            m2, m3 = max(1, ne2 // mask_bcast[0]), max(1, ne3 // mask_bcast[1])
            mv = make_mask(rng, (m3, m2, ne1, ne0), mask)
            md = mv.astype(np.float16) if mask_f16 else mv
            M = g.new(gg.T["F16" if mask_f16 else "F32"], [ne0, ne1, m2, m3], md)
        Y = g.soft_max_ext(X, M, scale, max_bias)
        sk = None
        if sinks:
            sk = rng.standard_normal(ne2).astype(np.float32) * 2
            S = g.new(gg.T["F32"], [ne2], sk)
            gg.lib.soft_max_add_sinks(Y, S)
        res = g.run(Y, nth)
        if res is None:
            return {"status": "n/a"}
        got = res[0]
    finally:
        g.close()
    sl = alibi_slopes(ne2, max_bias)
    z = x.astype(np.float64) * scale
    zmag = np.abs(z)
    if mask:
        mm = np.empty_like(z)
        mt = np.empty_like(z)
        for i3 in range(ne3):
            for i2 in range(ne2):
                mm[i3, i2] = mv[i3 % mv.shape[0], i2 % mv.shape[1]] * sl[i2]
        with np.errstate(invalid="ignore"):
            z = z + mm
            zmag = zmag + np.where(np.isfinite(mm), np.abs(mm), 0)
    zmax = np.max(z, axis=-1, keepdims=True)
    if sinks:
        zmax = np.maximum(zmax, sk.astype(np.float64)[None, :, None, None])
    e = np.exp(z - zmax)
    den = e.sum(-1, keepdims=True)
    if sinks:
        den = den + np.exp(sk.astype(np.float64)[None, :, None, None] - zmax)
    with np.errstate(invalid="ignore", divide="ignore"):
        ref = np.where(den > 0, e / den, 0.0)
    # bound: relative error rho_j in each exponent argument (z_j and z_j - max both
    # rounded in fp32), plus exp error; output perturbation <= y_i (rho_i + max rho)
    fin = np.isfinite(z)
    rho = np.where(fin, 3 * U * zmag + 2 * U * np.where(fin, np.abs(z - zmax), 0) + C_EXP, 0)
    bound = ref * (rho + rho.max(-1, keepdims=True) + 4 * U) * 1.01 + 1e-37
    err = np.abs(got - ref)
    # a row with every logit masked and no sink is 0/0: undefined, not compared
    undefined = ~np.isfinite(zmax) & np.ones_like(z, bool)
    if os.environ.get("GGML_DIFF_STRICT") != "1":
        err = np.where(undefined, 0.0, err)
    st, worst, idx = classify(err, bound)
    return {"status": st, "ratio": worst, "maxerr": float(np.nanmax(err)), "where": [int(v) for v in idx],
            "got": float(got[idx]), "ref": float(ref[idx]), "bound": float(bound[idx])}


# ---------------------------------------------------------------- flash_attn_ext
def _kv_store(t, arr, rng):
    """Return (raw bytes, values as stored float64) for K/V rows of type t."""
    sh = arr.shape
    flat = arr.reshape(-1, sh[-1])
    if t == "F32":
        return flat.astype(np.float32), flat.astype(np.float64).reshape(sh)
    if t == "F16":
        h = flat.astype(np.float16)
        return h, h.astype(np.float64).reshape(sh)
    if t == "BF16":
        b = gg.to_bf16(flat)
        return b, gg.from_bf16(b).astype(np.float64).reshape(sh)
    tid = gg.T[t]
    raw = gg.quantize_c(tid, flat)
    deq = gg.to_float_c(tid, raw, flat.size).astype(np.float64).reshape(sh)
    return raw, deq


def run_fa(DK, DV, N, nkv, nh, nh_kv, ne3=1, ktype="F16", vtype="F16", nth=1, mask="causal",
           max_bias=0.0, softcap=0.0, sinks=False, seed=0, use_ref=False, qscale=1.0, kv_rows=False, bias=False):
    rng = np.random.default_rng(seed)
    q = (rng.standard_normal((ne3, nh, N, DK)) * qscale).astype(np.float32)
    k = rng.standard_normal((ne3 if not kv_rows else 1, nh_kv, nkv, DK)).astype(np.float32)
    v = rng.standard_normal((ne3 if not kv_rows else 1, nh_kv, nkv, DV)).astype(np.float32)
    kraw, kval = _kv_store(ktype, k, rng)
    vraw, vval = _kv_store(vtype, v, rng)
    scale = 1.0 / math.sqrt(DK)
    n_cols = nkv
    rows = None
    if kv_rows:
        n_cols = nkv + 3
        rows = np.stack([rng.integers(0, nkv, n_cols) for _ in range(ne3)]).astype(np.int32)
        rows[:, -2:] = -1  # padding entries; their mask must be -inf
    g = gg.Graph()
    try:
        # q is [DK, N, nh, ne3]; k, v are [D, nkv, nh_kv, ne3]
        Q = g.new(gg.T["F32"], [DK, N, nh, ne3], q)
        kv3 = 1 if kv_rows else ne3
        K = g.new(gg.T[ktype], [DK, nkv, nh_kv, kv3], kraw)
        V = g.new(gg.T[vtype], [DV, nkv, nh_kv, kv3], vraw)
        Mt = None
        mv = None
        if mask:
            mv = make_mask(rng, (ne3, 1, N, n_cols), mask)
            if kv_rows:
                mv[..., -2:] = -np.inf
            Mt = g.new(gg.T["F16"], [n_cols, N, 1, ne3], mv.astype(np.float16))
        if kv_rows:
            R = g.new(gg.T["I32"], [n_cols, ne3], rows)
            fn = gg.lib.flash_attn_ext_rows
            O = fn(g.ctx, Q, K, V, Mt, R, scale, max_bias, softcap)
        else:
            O = g.flash_attn_ext(Q, K, V, Mt, scale, max_bias, softcap)
        sk = None
        if sinks:
            sk = (rng.standard_normal(nh) * 2).astype(np.float32)
            S = g.new(gg.T["F32"], [nh], sk)
            gg.lib.flash_attn_ext_set_sinks(O, S)
        if bias:  # indexed bias: s += slope*(mask + bias[bins[key, q], head, q]), q flattened over streams
            n_bins = 5
            bv = rng.standard_normal((N * ne3, nh, n_bins)).astype(np.float32)
            bi = rng.integers(0, n_bins, (N * ne3, n_cols)).astype(np.int32)
            Bb = g.new(gg.T["F32"], [n_bins, nh, N * ne3], bv)
            Bi = g.new(gg.T["I32"], [n_cols, N * ne3], bi)
            gg.lib.flash_attn_ext_set_bias(O, Bb, Bi)
        res = g.run(O, nth, use_ref=use_ref)
        if res is None:
            return {"status": "n/a"}
        got = res[0]  # dst [DV, nh, N, ne3] -> numpy (ne3, N, nh, DV)
    finally:
        g.close()
    sl = alibi_slopes(nh, max_bias)
    r = nh // nh_kv
    ref = np.zeros((ne3, N, nh, DV))
    bnd = np.zeros((ne3, N, nh, DV))
    kvdt = refq.vec_dot_type(ktype) if ktype not in ("F32",) else "F32"
    for i3 in range(ne3):
        for h in range(nh):
            kk = kval[0 if kv_rows else i3, h // r]
            vv = vval[0 if kv_rows else i3, h // r]
            if kv_rows:
                idx = np.maximum(rows[i3], 0)
                kk, vv = kk[idx], vv[idx]
            qq = q[i3, h].astype(np.float64)
            s0 = qq @ kk.T  # (N, ncols)
            # error in q.k: q converted to K's vec_dot type, fp32 accumulation
            eq = refq.act_err(qq, kvdt if kvdt in ("F32", "F16", "BF16") else "Q8")
            ds = eq @ np.abs(kk).T + refq.gamma(DK + 4) * ((np.abs(qq) + eq) @ np.abs(kk).T)
            s = s0 * scale
            ds = ds * scale + 2 * U * np.abs(s)
            if softcap:
                s = softcap * np.tanh(s / softcap)
                ds = ds / 1.0 + C_EXP * np.abs(s) + 2 * U * softcap  # |tanh'| <= 1
            if mask:
                mm = mv[i3, 0].astype(np.float64)
                if bias:
                    qi = i3 * N + np.arange(N)
                    mm = mm + bv[qi[:, None], h, bi[qi]].astype(np.float64)
                mm = mm * sl[h]
                with np.errstate(invalid="ignore"):
                    s = s + mm
                ds = ds + U * (np.abs(np.where(np.isfinite(s), s, 0)) + np.where(np.isfinite(mm), np.abs(mm), 0))
            if kv_rows:
                s[:, rows[i3] < 0] = -np.inf
            smax = s.max(-1, keepdims=True)
            if sinks:
                smax = np.maximum(smax, sk[h])
            fin = np.isfinite(s)
            with np.errstate(invalid="ignore"):
                e = np.where(fin, np.exp(s - smax), 0.0)
            den = e.sum(-1, keepdims=True) + (np.exp(sk[h] - smax) if sinks else 0)
            with np.errstate(invalid="ignore", divide="ignore"):
                p = np.where(den > 0, e / den, 0.0)
            ref[i3, :, h] = p @ vv
            rho = np.where(fin, ds + C_EXP + 2 * U * np.abs(np.where(fin, s - smax, 0)), 0)
            pv = p @ np.abs(vv)
            nterm = 3 * s.shape[-1] + DV + 16
            bnd[i3, :, h] = (p * rho) @ np.abs(vv) + rho.max(-1, keepdims=True) * pv + refq.gamma(nterm) * pv + 1e-30
            bnd[i3, :, h] *= 1.01
    err = np.abs(got - ref)
    st, worst, idx = classify(err, bnd)
    return {"status": st, "ratio": worst, "maxerr": float(np.nanmax(err)), "where": [int(v) for v in idx],
            "got": float(got[idx]), "ref": float(ref[idx]), "bound": float(bnd[idx])}
