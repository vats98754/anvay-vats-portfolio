"""Norms, rope, rows/copies, activations, sorting, scans, pad/concat, ssm_conv."""
import math
import numpy as np
import gg
import refq
from suite_mm import classify

U = refq.U32
U16 = refq.U16
C_EXP = 16 * U
import os
STRICT = os.environ.get("GGML_DIFF_STRICT") == "1"  # keep tolerance-violating inputs (for the false-alarm count)
UNDERFLOW_FLOOR = 0.0 if STRICT else 1e-36
F32 = gg.T["F32"]


def _result(got, ref, bnd, undefined=None):
    err = np.abs(got - ref)
    if undefined is not None:
        err = np.where(undefined, 0.0, err)
    st, worst, idx = classify(err, bnd)
    return {"status": st, "ratio": worst, "maxerr": float(np.nanmax(err)) if err.size else 0.0,
            "where": [int(v) for v in idx], "got": float(got[idx]), "ref": float(ref[idx]), "bound": float(bnd[idx])}


def _input(g, rng, shape4, layout, scale=1.0, offset=0.0):
    """Create an F32 input (ne0..ne3) possibly as a permuted / strided view. Returns (tensor, x as (ne3,ne2,ne1,ne0))."""
    ne0, ne1, ne2, ne3 = shape4
    x = (rng.standard_normal((ne3, ne2, ne1, ne0)) * scale + offset).astype(np.float32)
    if layout == "contig":
        return g.new(F32, shape4, x), x
    if layout == "perm12":  # stored as (ne0, ne2, ne1, ne3), permuted back
        st = np.ascontiguousarray(x.transpose(0, 2, 1, 3))
        t = g.new(F32, [ne0, ne2, ne1, ne3], st)
        return g.permute(t, 0, 2, 1, 3), x
    if layout == "rowpad":  # rows padded by 8 floats
        st = np.zeros((ne3, ne2, ne1, ne0 + 8), np.float32)
        st[..., :ne0] = x
        t = g.new(F32, [ne0 + 8, ne1, ne2, ne3], st)
        rb = (ne0 + 8) * 4
        return g.view_4d(t, ne0, ne1, ne2, ne3, rb, rb * ne1, rb * ne1 * ne2, 0), x
    raise ValueError(layout)


# ------------------------------------------------------------------ norms
def run_norm(kind, ne0, ne1=3, ne2=2, ne3=1, nth=1, layout="contig", eps=1e-6, seed=0, offset=0.0,
             groups=2, fuse_mul=None):
    rng = np.random.default_rng(seed)
    g = gg.Graph()
    try:
        X, x = _input(g, rng, [ne0, ne1, ne2, ne3], layout, 1.0, offset)
        if kind == "rms_norm":
            Y = g.rms_norm(X, eps)
        elif kind == "norm":
            Y = g.norm(X, eps)
        elif kind == "l2_norm":
            Y = g.l2_norm(X, eps)
        elif kind == "group_norm":
            Y = g.group_norm(X, groups, eps)
        w = None
        if fuse_mul is not None:  # rms_norm followed by mul (the CPU fuses RMS_NORM+MUL)
            wsh = {"row": (1, 1, 1, ne0), "full": (ne3, ne2, ne1, ne0), "bcast2": (1, ne2, 1, ne0)}[fuse_mul]
            w = rng.standard_normal(wsh).astype(np.float32)
            W = g.new(F32, [wsh[3], wsh[2], wsh[1], wsh[0]], w)
            Y = g.mul(Y, W)
        res = g.run(Y, nth)
        if res is None:
            return {"status": "n/a"}
        got = res[0]
    finally:
        g.close()
    xd = x.astype(np.float64)
    n = ne0
    if kind == "rms_norm":
        ms = (xd ** 2).mean(-1, keepdims=True)
        ref = xd / np.sqrt(ms + eps)
        bnd = np.abs(ref) * (refq.gamma(n + 8))
    elif kind == "l2_norm":
        nr = np.sqrt((xd ** 2).sum(-1, keepdims=True))
        ref = xd / np.maximum(nr, eps)
        bnd = np.abs(ref) * refq.gamma(n + 8)
    elif kind == "norm":
        mu = xd.mean(-1, keepdims=True)
        var = ((xd - mu) ** 2).mean(-1, keepdims=True)
        sd = np.sqrt(var + eps)
        ref = (xd - mu) / sd
        dmu = refq.gamma(n + 2) * np.abs(xd).mean(-1, keepdims=True)
        # numerator error |dmu| + u|x - mu|; variance relative error from the shifted
        # sum (two-pass, fp32) gamma_n plus the effect of dmu (second order, bounded by 2|dmu|/sd)
        bnd = (dmu + 2 * U * np.abs(xd - mu) + U * np.abs(xd)) / sd + np.abs(ref) * (refq.gamma(n + 8) + 2 * dmu / sd + (dmu / sd) ** 2)
    elif kind == "group_norm":
        # groups over ne2 (channels); group size = ceil(ne2/groups)
        step = (ne2 + groups - 1) // groups
        ref = np.empty_like(xd)
        bnd = np.empty_like(xd)
        for gs in range(0, ne2, step):
            ge = min(gs + step, ne2)
            blk = xd[:, gs:ge]
            mu = blk.mean(axis=(1, 2, 3), keepdims=True)
            var = ((blk - mu) ** 2).mean(axis=(1, 2, 3), keepdims=True)
            sd = np.sqrt(var + eps)
            r = (blk - mu) / sd
            m = blk[0].size
            dmu = refq.gamma(m + 2) * np.abs(blk).mean(axis=(1, 2, 3), keepdims=True)
            ref[:, gs:ge] = r
            bnd[:, gs:ge] = (dmu + 2 * U * np.abs(blk - mu) + U * np.abs(blk)) / sd + np.abs(r) * (refq.gamma(m + 8) + 2 * dmu / sd + (dmu / sd) ** 2)
    if w is not None:
        ref = ref * w
        bnd = bnd * np.abs(w) + np.abs(ref) * 2 * U
    return _result(got, ref, bnd * 1.01 + 1e-30)


# ------------------------------------------------------------------ rope
def _corr_dims(n_dims, n_ctx_orig, base, beta_fast, beta_slow, truncate, f32):
    ty = np.float32 if f32 else np.float64
    def cd(n_rot):
        return ty(n_dims) * ty(np.log(ty(n_ctx_orig) / (ty(n_rot) * ty(2) * ty(math.pi)))) / (ty(2) * ty(np.log(ty(base))))
    s, e = cd(beta_fast), cd(beta_slow)
    if truncate:
        s, e = math.floor(s), math.ceil(e)
    return max(0.0, float(s)), min(n_dims - 1.0, float(e))


def run_rope(ne0=64, n_head=3, n_tok=5, ne3=1, mode=0, n_dims=None, nth=1, freq_base=10000.0, freq_scale=1.0,
             ext_factor=0.0, attn_factor=1.0, beta_fast=32.0, beta_slow=1.0, n_ctx_orig=4096, ff=False,
             sections=None, pos_max=4096, dtype="F32", layout="contig", n_offs=0, seed=0):
    rng = np.random.default_rng(seed)
    n_dims = n_dims or ne0
    mrope = bool(mode & 8)
    vision = mode == 24
    npos = 4 if mrope else 1
    pos = rng.integers(0, pos_max, (npos, n_tok)).astype(np.int32)
    ffv = rng.uniform(0.5, 4.0, n_dims // 2).astype(np.float32) if ff else None
    cdf = _corr_dims(n_dims, n_ctx_orig, freq_base, beta_fast, beta_slow, True, True)
    cdd = _corr_dims(n_dims, n_ctx_orig, freq_base, beta_fast, beta_slow, True, False)
    if ext_factor != 0 and cdf != cdd:
        return {"status": "n/a", "why": "corr_dims floor/ceil ambiguous in fp32"}
    g = gg.Graph()
    try:
        if dtype == "F32":
            X, x = _input(g, rng, [ne0, n_head, n_tok, ne3], layout)
        else:
            x = rng.standard_normal((ne3, n_tok, n_head, ne0)).astype(np.float16).astype(np.float32)
            X = g.new(gg.T["F16"], [ne0, n_head, n_tok, ne3], x.astype(np.float16))
        Pt = g.new(gg.T["I32"], [npos * n_tok], pos.reshape(-1))
        Ft = g.new(F32, [n_dims // 2], ffv) if ff else None
        if mrope:
            import ctypes
            sec = (ctypes.c_int * 4)(*sections)
            Y = gg.lib.rope_multi(g.ctx, X, Pt, Ft, n_dims, sec, mode, n_ctx_orig, freq_base, freq_scale,
                                  ext_factor, attn_factor, beta_fast, beta_slow)
        else:
            Y = g.rope_ext(X, Pt, Ft, n_dims, mode, n_ctx_orig, freq_base, freq_scale, ext_factor, attn_factor,
                           beta_fast, beta_slow)
        if n_offs:
            gg.lib.rope_set_offset(Y, n_offs)
        res = g.run(Y, nth)
        if res is None:
            return {"status": "n/a"}
        got = res[0]
    finally:
        g.close()
    xd = x.astype(np.float64)
    ref = xd.copy()
    bnd = np.zeros_like(xd)
    corr = cdd
    nd_cache = ne0 if (mrope or vision) else n_dims
    i = np.arange(nd_cache // 2)
    theta_scale = freq_base ** (-2.0 / n_dims)
    eps_ts = 2 * U + math.log(freq_base) * (2.0 / n_dims) * U
    mscale0 = attn_factor
    for t in range(n_tok):
        if not mrope:
            th_base = np.full(len(i), float(pos[0, t]))
        else:
            sect = sections
            sd = sum(sect)
            sec_w = sect[0] + sect[1]
            sec_e = sec_w + sect[2]
            pt, ph, pw, pe = (float(pos[k, t]) for k in range(4))
            th_base = np.empty(len(i))
            first = np.zeros(len(i), int)  # index where the section's theta restarts (vision)
            for j in range(len(i)):
                sector = j % sd
                if mode == 40:  # imrope
                    if sector % 3 == 1 and sector < 3 * sect[1]:
                        p = ph
                    elif sector % 3 == 2 and sector < 3 * sect[2]:
                        p = pw
                    elif sector % 3 == 0 and sector < 3 * sect[0]:
                        p = pt
                    else:
                        p = pe
                else:
                    if sect[0] <= sector < sec_w:
                        p = ph
                    elif sec_w <= sector < sec_w + sect[2]:
                        p = pw
                    elif sector >= sec_w + sect[2]:
                        p = pe
                    else:
                        p = pt
                th_base[j] = p
                if vision:
                    if sector == 0 or sector == sect[0] or sector == sec_w or sector == sec_e:
                        first[j] = j
                    else:
                        first[j] = first[j - 1] if j else 0
        expo = (i - first) if (mrope and vision) else i
        theta_ext = th_base * theta_scale ** expo
        if ff:
            theta_ext = theta_ext / np.concatenate([ffv.astype(np.float64), np.ones(max(0, len(i) - len(ffv)))])[:len(i)]
        theta_int = freq_scale * theta_ext
        mscale = np.full(len(i), mscale0)
        theta = theta_int
        if ext_factor != 0:
            y = (np.floor(2 * i / 2) - corr[0]) / max(0.001, corr[1] - corr[0])
            ramp = (1 - np.minimum(1, np.maximum(0, y))) * ext_factor
            theta = theta_int * (1 - ramp) + theta_ext * ramp
            mscale = mscale * (1.0 + 0.1 * math.log(1.0 / freq_scale))
        c, s = np.cos(theta) * mscale, np.sin(theta) * mscale
        dth = np.abs(theta) * ((expo + 6) * (eps_ts + U) + 8 * U) + np.abs(theta_ext - theta_int) * 8 * U
        dcs = np.abs(mscale) * (dth + 4 * U) + 1e-30
        for h in range(n_head):
            for b in range(ne3):
                row = xd[b, t, h]
                out = ref[b, t, h]
                eb = bnd[b, t, h]
                if vision:
                    a0, a1 = np.arange(n_dims), np.arange(n_dims) + n_dims
                    cc, ss, dd = c[:n_dims], s[:n_dims], dcs[:n_dims]
                elif mode == 0:
                    a0 = n_offs + 2 * np.arange(n_dims // 2)
                    a1 = a0 + 1
                    cc, ss, dd = c, s, dcs
                else:
                    a0 = n_offs + np.arange(n_dims // 2)
                    a1 = a0 + n_dims // 2
                    cc, ss, dd = c[:n_dims // 2], s[:n_dims // 2], dcs[:n_dims // 2]
                x0, x1 = row[a0], row[a1]
                out[a0] = x0 * cc - x1 * ss
                out[a1] = x0 * ss + x1 * cc
                mag = (np.abs(x0) + np.abs(x1))
                e = mag * dd + 3 * U * mag * abs(mscale[0])
                eb[a0] = e
                eb[a1] = e
    if dtype == "F16":
        bnd = bnd + np.abs(ref) * U16 * 1.001 + 2.0 ** -25
    return _result(got, ref, bnd * 1.01 + 1e-30)


# ------------------------------------------------------------------ rows / copies
def run_get_rows(t, ne0, nrows=7, nidx=5, nb2=1, nth=1, seed=0):
    rng = np.random.default_rng(seed)
    raw, w, info = refq.make_weight(t, nrows * nb2, ne0, rng)
    idx = rng.integers(0, nrows, (nb2, nidx)).astype(np.int32)
    g = gg.Graph()
    try:
        A = g.new(gg.T[t], [ne0, nrows, nb2], raw)
        I = g.new(gg.T["I32"], [nidx, nb2], idx)
        Y = g.get_rows(A, I)
        res = g.run(Y, nth)
        if res is None:
            return {"status": "n/a"}
        got = res[0]  # (1, nb2, nidx, ne0)
    finally:
        g.close()
    w3 = w.reshape(nb2, nrows, ne0)
    ref = np.stack([w3[b][idx[b]] for b in range(nb2)])[None]
    bnd = np.abs(ref) * 4 * U + 1e-30
    r = _result(got, ref, bnd)
    r["dq"] = info
    return r


def quant_err_bound(t, x):
    """Hard worst-case |x - deq(quant(x))| per element for block types with a closed form, else None."""
    bs = refq.blck(t)
    n = x.shape[-1]
    xb = x.reshape(*x.shape[:-1], n // bs, bs)
    amax = np.abs(xb).max(-1, keepdims=True)
    mn, mx = xb.min(-1, keepdims=True), xb.max(-1, keepdims=True)
    if t == "Q8_0":
        e = amax * (1 / 254 + U16 + 4 * U)
    elif t == "Q4_0":
        e = amax / 8 * (1 + 8 * U16) + amax * 4 * U
    elif t == "Q5_0":
        e = amax / 16 * (1 + 16 * U16) + amax * 4 * U
    elif t == "Q4_1":
        e = (mx - mn) / 30 + (mx - mn) * U16 + np.abs(mn) * U16 + (mx - mn) * 4 * U  # d/2 + 15|d - fp16(d)| + |m - fp16(m)|
    elif t == "Q5_1":
        e = (mx - mn) / 62 + (mx - mn) * U16 + np.abs(mn) * U16 + (mx - mn) * 4 * U
    elif t in ("F16",):
        return np.abs(x) * U16 + 2.0 ** -25
    elif t == "BF16":
        return np.abs(x) * 2.0 ** -8 + 1e-38
    elif t == "F32":
        return np.zeros_like(x) + 1e-38
    else:
        return None
    return np.broadcast_to(e, xb.shape).reshape(x.shape)


def run_set_rows(t, ne0, nrows=9, nsrc=4, nb2=1, nth=1, seed=0, idx64=False):
    """set_rows(dst[t], src f32, idx): quantize src rows into dst rows idx; untouched rows must be unchanged."""
    rng = np.random.default_rng(seed)
    tid = gg.T[t]
    base = rng.standard_normal((nb2 * nrows, ne0)).astype(np.float32)
    if t == "F32":
        draw = base
    elif t == "F16":
        draw = base.astype(np.float16)
    elif t == "BF16":
        draw = gg.to_bf16(base)
    else:
        draw = gg.quantize_c(tid, base)
    x = rng.standard_normal((nb2, nsrc, ne0)).astype(np.float32) * 2
    idx = np.stack([rng.permutation(nrows)[:nsrc] for _ in range(nb2)]).astype(np.int64 if idx64 else np.int32)
    g = gg.Graph()
    try:
        D = g.new(tid, [ne0, nrows, nb2], draw)
        S = g.new(F32, [ne0, nsrc, nb2], x)
        I = g.new(gg.T["I64" if idx64 else "I32"], [nsrc, nb2], idx)
        Y = g.set_rows(D, S, I)
        res = g.run(Y, nth)
        if res is None:
            return {"status": "n/a"}
        out = res[0]
    finally:
        g.close()
    if t in ("F32", "F16", "BF16"):
        deq = out.reshape(nb2, nrows, ne0)
    else:
        deq = gg.to_float_c(tid, out, nb2 * nrows * ne0).astype(np.float64).reshape(nb2, nrows, ne0)
    if t == "F32":
        base_d = base
    elif t == "F16":
        base_d = draw.astype(np.float64)
    elif t == "BF16":
        base_d = gg.from_bf16(draw).astype(np.float64)
    else:
        base_d = gg.to_float_c(tid, draw, base.size).astype(np.float64)
    ref = base_d.reshape(nb2, nrows, ne0).copy()
    bnd = np.full(ref.shape, 1e-30)
    exact_ref = None
    if quant_err_bound(t, x[0]) is None:
        exact_ref = gg.to_float_c(tid, gg.quantize_c(tid, x.reshape(-1, ne0)), x.size).astype(np.float64).reshape(x.shape)
    for b in range(nb2):
        for j in range(nsrc):
            r = idx[b, j]
            ref[b, r] = x[b, j]
            qb = quant_err_bound(t, x[b, j][None])
            if qb is not None:
                bnd[b, r] = qb[0] * 1.001 + 1e-30
            else:  # gross-error bound only: twice the reference quantizer's error + 5% of the row rms
                e = np.abs(exact_ref[b, j] - x[b, j])
                bnd[b, r] = 2 * e.max() + 0.05 * np.sqrt((x[b, j].astype(np.float64) ** 2).mean()) + 1e-30
    r = _result(deq, ref, bnd)
    r["bound_kind"] = "hard" if quant_err_bound(t, x[0]) is not None else "gross"
    return r


def run_cpy(src_t, dst_t, ne0, ne1=5, ne2=3, nth=1, layout="contig", seed=0):
    rng = np.random.default_rng(seed)
    g = gg.Graph()
    try:
        if src_t == "F32":
            X, x = _input(g, rng, [ne0, ne1, ne2, 1], layout, 2.0)
        else:  # F16 source
            x = rng.standard_normal((1, ne2, ne1, ne0)).astype(np.float16).astype(np.float32)
            X = g.new(gg.T["F16"], [ne0, ne1, ne2], x.astype(np.float16))
            if layout == "perm12":
                X = g.permute(X, 0, 2, 1, 3)
                x = x.transpose(0, 2, 1, 3)
        sh = x.shape
        D = g.new(gg.T[dst_t], [sh[3], sh[2], sh[1], sh[0]])
        Y = g.cpy(X, D)
        res = g.run(Y, nth)
        if res is None:
            return {"status": "n/a"}
        out = res[0]
    finally:
        g.close()
    if dst_t in ("F32", "F16", "BF16"):
        deq = out.reshape(sh)
    else:
        deq = gg.to_float_c(gg.T[dst_t], out, x.size).astype(np.float64).reshape(sh)
    xd = x.astype(np.float64)
    qb = quant_err_bound(dst_t, xd.reshape(-1, sh[-1]))
    kind = "hard"
    if qb is None:
        kind = "gross"
        er = gg.to_float_c(gg.T[dst_t], gg.quantize_c(gg.T[dst_t], x.reshape(-1, sh[-1])), x.size).astype(np.float64)
        e = np.abs(er.reshape(-1, sh[-1]) - xd.reshape(-1, sh[-1]))
        qb = 2 * e.max(-1, keepdims=True) + 0.05 * np.sqrt((xd.reshape(-1, sh[-1]) ** 2).mean(-1, keepdims=True)) + np.zeros_like(e)
    r = _result(deq, xd, qb.reshape(sh) * 1.001 + 1e-30)
    r["bound_kind"] = kind
    return r


# ------------------------------------------------------------------ activations
def run_unary(kind, ne0, ne1=4, nth=1, layout="contig", seed=0, scale=3.0):
    rng = np.random.default_rng(seed)
    g = gg.Graph()
    try:
        glu = kind in ("swiglu", "geglu", "swiglu_split")
        ne0x = 2 * ne0 if kind in ("swiglu", "geglu") else ne0
        X, x = _input(g, rng, [ne0x, ne1, 2, 1], layout if not glu else "contig", scale)
        if kind == "swiglu_split":
            X2, x2 = _input(g, rng, [ne0, ne1, 2, 1], "contig", scale)
            Y = g.swiglu_split(X, X2)
        else:
            Y = getattr(g, kind)(X)
        res = g.run(Y, nth)
        if res is None:
            return {"status": "n/a"}
        got = res[0]
    finally:
        g.close()
    xd = x.astype(np.float64)

    def sig(v):
        return 1 / (1 + np.exp(-v))

    def gelu(v):
        return 0.5 * v * (1 + np.tanh(math.sqrt(2 / math.pi) * v * (1 + 0.044715 * v * v)))

    if kind == "silu":
        ref = xd * sig(xd)
        bnd = np.abs(ref) * (C_EXP + 4 * U) + 1e-38
    elif kind in ("gelu", "geglu"):
        a = xd[..., :ne0] if kind == "geglu" else xd
        r = gelu(a)
        # CPU gelu reads a table indexed by fp16(x) holding fp16 results (GGML_GELU_FP16)
        b = 1.13 * (np.abs(a) * U16 + 2.0 ** -25) + np.abs(r) * U16 * 1.01 + C_EXP * np.abs(r) + 2.0 ** -24
        if kind == "geglu":
            gv = xd[..., ne0:]
            ref, bnd = r * gv, b * np.abs(gv) + np.abs(r * gv) * 2 * U
        else:
            ref, bnd = r, b
    elif kind == "gelu_erf":
        from math import erf
        ref = 0.5 * xd * (1 + np.vectorize(erf)(xd / math.sqrt(2)))
        bnd = 1.13 * (np.abs(xd) * U16 + 2.0 ** -25) + np.abs(ref) * U16 * 1.01 + C_EXP * np.abs(ref) + 2.0 ** -24
    elif kind == "gelu_quick":
        ref = xd * sig(1.702 * xd)
        bnd = 1.2 * (np.abs(xd) * U16 + 2.0 ** -25) + np.abs(ref) * U16 * 1.01 + C_EXP * np.abs(ref) + 2.0 ** -24
    elif kind in ("swiglu", "swiglu_split"):
        a, b2 = (xd[..., :ne0], xd[..., ne0:]) if kind == "swiglu" else (xd, x2.astype(np.float64))
        ref = a * sig(a) * b2
        bnd = np.abs(ref) * (C_EXP + 6 * U) + 1e-38
    elif kind == "sigmoid":
        ref = sig(xd)
        bnd = np.abs(ref) * (C_EXP + 4 * U) + 1e-38
    elif kind == "tanh":
        ref = np.tanh(xd)
        bnd = np.abs(ref) * (C_EXP + 4 * U) + 1e-38
    elif kind == "exp":
        ref = np.exp(xd)
        bnd = np.abs(ref) * (C_EXP + 4 * U)
    elif kind == "softplus":
        ref = np.log1p(np.exp(xd))
        bnd = np.abs(ref) * (C_EXP + 4 * U) + 1e-30
    # results below ~1e-36 sit at the fp32 underflow edge (SIMD expf flushes there):
    # an absolute floor, so a 7e-38 vs -0.0 difference is not called a fault
    return _result(got, ref, bnd * 1.01 + UNDERFLOW_FLOOR)


# ------------------------------------------------------------------ sort / topk / cumsum / sum_rows
def run_argsort(ne0, ne1=4, order=0, nth=1, seed=0, k=None, ties=False):
    rng = np.random.default_rng(seed)
    x = rng.standard_normal((1, 1, ne1, ne0)).astype(np.float32)
    if ties:
        x = np.round(x * 2).astype(np.float32)
    g = gg.Graph()
    try:
        X = g.new(F32, [ne0, ne1], x)
        Y = g.top_k(X, k) if k else g.argsort(X, order)
        res = g.run(Y, nth)
        if res is None:
            return {"status": "n/a"}
        got = res[0][0, 0]
    finally:
        g.close()
    bad = 0
    for r in range(ne1):
        row = x[0, 0, r]
        gi = got[r].astype(np.int64)
        if np.any(gi < 0) or np.any(gi >= ne0) or len(set(gi.tolist())) != len(gi):
            bad += 1
            continue
        vals = row[gi]
        if k:
            thr = np.sort(row)[::-1][k - 1]
            if not np.all(vals >= thr):
                bad += 1
        else:
            d = np.diff(vals)
            if (order == 0 and np.any(d < 0)) or (order == 1 and np.any(d > 0)):
                bad += 1
    return {"status": "fault" if bad else "ok", "ratio": float(bad), "bad_rows": bad}


def run_cumsum(ne0, ne1=3, nth=1, seed=0, layout="contig"):
    rng = np.random.default_rng(seed)
    g = gg.Graph()
    try:
        X, x = _input(g, rng, [ne0, ne1, 2, 1], layout)
        Y = g.cumsum(X)
        res = g.run(Y, nth)
        if res is None:
            return {"status": "n/a"}
        got = res[0]
    finally:
        g.close()
    xd = x.astype(np.float64)
    ref = np.cumsum(xd, -1)
    bnd = refq.gamma(ne0 + 2) * np.cumsum(np.abs(xd), -1) + 1e-30
    return _result(got, ref, bnd)


def run_sum_rows(kind, ne0, ne1=3, nth=1, seed=0, layout="contig"):
    rng = np.random.default_rng(seed)
    g = gg.Graph()
    try:
        X, x = _input(g, rng, [ne0, ne1, 2, 1], layout)
        Y = getattr(g, kind)(X)
        res = g.run(Y, nth)
        if res is None:
            return {"status": "n/a"}
        got = res[0]
    finally:
        g.close()
    xd = x.astype(np.float64)
    ref = xd.sum(-1, keepdims=True) / (ne0 if kind == "mean" else 1)
    bnd = refq.gamma(ne0 + 2) * np.abs(xd).sum(-1, keepdims=True) / (ne0 if kind == "mean" else 1) + 1e-30
    return _result(got, ref, bnd)


# ------------------------------------------------------------------ pad / concat
def run_pad(ne0, ne1=3, ne2=2, p=(1, 2, 0, 1), nth=1, layout="contig", seed=0):
    rng = np.random.default_rng(seed)
    g = gg.Graph()
    try:
        X, x = _input(g, rng, [ne0, ne1, ne2, 1], layout)
        Y = g.pad(X, *p)
        res = g.run(Y, nth)
        if res is None:
            return {"status": "n/a"}
        got = res[0]
    finally:
        g.close()
    ref = np.zeros((1 + p[3], ne2 + p[2], ne1 + p[1], ne0 + p[0]))
    ref[:1, :ne2, :ne1, :ne0] = x
    return _result(got, ref, np.full(ref.shape, 1e-30))


def run_concat(ne0, ne1=3, ne2=2, dim=0, nth=1, layout="contig", seed=0):
    rng = np.random.default_rng(seed)
    g = gg.Graph()
    try:
        A, a = _input(g, rng, [ne0, ne1, ne2, 1], layout)
        shb = [ne0, ne1, ne2, 1]
        shb[dim] += 3
        B, b = _input(g, rng, shb, "contig")
        Y = g.concat(A, B, dim)
        res = g.run(Y, nth)
        if res is None:
            return {"status": "n/a"}
        got = res[0]
    finally:
        g.close()
    ref = np.concatenate([a, b], axis=3 - dim).astype(np.float64)
    return _result(got, ref, np.full(ref.shape, 1e-30))


# ------------------------------------------------------------------ ssm_conv
def run_ssm_conv(d_conv=4, d_inner=24, n_t=5, n_s=2, nth=1, seed=0):
    rng = np.random.default_rng(seed)
    sx = rng.standard_normal((n_s, d_inner, d_conv - 1 + n_t)).astype(np.float32)
    c = rng.standard_normal((d_inner, d_conv)).astype(np.float32)
    g = gg.Graph()
    try:
        SX = g.new(F32, [d_conv - 1 + n_t, d_inner, n_s], sx)
        Ct = g.new(F32, [d_conv, d_inner], c)
        Y = g.ssm_conv(SX, Ct)
        res = g.run(Y, nth)
        if res is None:
            return {"status": "n/a"}
        got = res[0][0]  # (n_s, n_t, d_inner)
    finally:
        g.close()
    ref = np.zeros((n_s, n_t, d_inner))
    bnd = np.zeros_like(ref)
    for s in range(n_s):
        for t in range(n_t):
            win = sx[s, :, t:t + d_conv].astype(np.float64)
            ref[s, t] = (win * c).sum(-1)
            bnd[s, t] = refq.gamma(d_conv + 2) * (np.abs(win) * np.abs(c)).sum(-1)
    return _result(got, ref, bnd + 1e-30)


# ------------------------------------------------------------------ ssm_scan
def run_ssm_scan(d_state=16, head_dim=8, n_head=4, n_group=1, n_t=5, n_s=2, mamba1=False, K=1, nth=1, seed=0,
                 n_slots=None):
    """s {d_state, head_dim, n_head, n_slots}, x {head_dim, n_head, n_t, n_s}, dt {n_head, n_t, n_s},
    A {d_state or 1, n_head}, B/C {d_state, n_group, n_t, n_s}, ids {n_s}."""
    rng = np.random.default_rng(seed)
    n_slots = n_slots or n_s + 1
    s0 = rng.standard_normal((n_slots, n_head, head_dim, d_state)).astype(np.float32)
    x = rng.standard_normal((n_s, n_t, n_head, head_dim)).astype(np.float32)
    dt = rng.standard_normal((n_s, n_t, n_head)).astype(np.float32)
    A = -np.exp(rng.standard_normal((n_head, d_state if mamba1 else 1))).astype(np.float32)
    Bm = rng.standard_normal((n_s, n_t, n_group, d_state)).astype(np.float32)
    Cm = rng.standard_normal((n_s, n_t, n_group, d_state)).astype(np.float32)
    ids = rng.permutation(n_slots)[:n_s].astype(np.int32)
    g = gg.Graph()
    try:
        S = g.new(F32, [d_state, head_dim, n_head, n_slots], s0)
        X = g.new(F32, [head_dim, n_head, n_t, n_s], x)
        DT = g.new(F32, [n_head, n_t, n_s], dt)
        At = g.new(F32, [A.shape[1], n_head], A)
        Bt = g.new(F32, [d_state, n_group, n_t, n_s], Bm)
        Ct = g.new(F32, [d_state, n_group, n_t, n_s], Cm)
        It = g.new(gg.T["I32"], [n_s], ids)
        Y = g.ssm_scan(S, X, DT, At, Bt, Ct, It, K)
        res = g.run(Y, nth)
        if res is None:
            return {"status": "n/a"}
        got = res[0].reshape(-1)
    finally:
        g.close()
    ny = x.size
    yref = np.zeros((n_s, n_t, n_head, head_dim))
    ybnd = np.zeros_like(yref)
    sref = np.zeros((K, n_s, n_head, head_dim, d_state))
    sbnd = np.zeros_like(sref)
    hpg = n_head // n_group
    for i3 in range(n_s):
        st = s0[ids[i3]].astype(np.float64)
        E = np.zeros_like(st)
        for t in range(n_t):
            for h in range(n_head):
                gi = h // hpg
                v = float(dt[i3, t, h])
                sp = math.log1p(math.exp(v)) if v <= 20 else v
                a = A[h].astype(np.float64)
                dA = np.exp(sp * a)
                rhoA = C_EXP + np.abs(sp * a) * (3 * U + C_EXP)
                xdt = x[i3, t, h].astype(np.float64) * sp
                bx = Bm[i3, t, gi].astype(np.float64)[None, :] * xdt[:, None]
                mag = np.abs(st[h]) * dA + np.abs(bx)
                E[h] = dA * E[h] + np.abs(st[h]) * dA * (rhoA + 2 * U) + np.abs(bx) * (C_EXP + 4 * U) + U * mag
                st[h] = st[h] * dA + bx
                c = Cm[i3, t, gi].astype(np.float64)
                yref[i3, t, h] = st[h] @ c
                ybnd[i3, t, h] = E[h] @ np.abs(c) + refq.gamma(d_state + 2) * (mag @ np.abs(c) + E[h] @ np.abs(c))
            slot = n_t - 1 - t
            if 0 < slot < K:
                sref[slot, i3] = st
                sbnd[slot, i3] = E
        sref[0, i3] = st
        sbnd[0, i3] = E
    ref = np.concatenate([yref.reshape(-1), sref.reshape(-1)])
    bnd = np.concatenate([ybnd.reshape(-1), sbnd.reshape(-1)]) * 1.01 + 1e-30
    if K > n_t:  # slots >= n_t are never written by the kernel: not part of the contract
        valid = np.ones_like(ref, bool)
        sv = valid[ny:].reshape(K, -1)
        sv[n_t:] = False
        return _result(got, ref, bnd, undefined=~valid)
    return _result(got, ref, bnd)
