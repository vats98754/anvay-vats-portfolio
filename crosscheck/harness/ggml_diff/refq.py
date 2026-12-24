"""Quantized-weight reference and the activation-quantization error model.

The reference product uses the weights *as stored* (dequantized from the bytes
ggml produced), so the weight's own quantization error is never counted. The
dequantization is done independently by gguf-py's NumPy code and compared with
ggml's C to_float; a disagreement between the two is reported separately.
"""
import os
import sys
import numpy as np
import gg

sys.path.insert(0, os.path.join(gg.LLAMA_DIR, "gguf-py"))
from gguf import quants as gq  # noqa: E402
from gguf.constants import GGMLQuantizationType as GQT  # noqa: E402

U32 = 2.0 ** -24
U16 = 2.0 ** -11
UBF = 2.0 ** -8

# types whose dequant is w = d*q - m (a subtracted min): the kernel evaluates
# d*sum(q x) and m*sum(x) separately, so rounding scales with |d q| + |m|.
HAS_MIN = {"Q4_1", "Q5_1", "Q2_K", "Q4_K", "Q5_K"}

QTYPES = ["Q4_0", "Q4_1", "Q5_0", "Q5_1", "Q8_0", "Q2_K", "Q3_K", "Q4_K", "Q5_K", "Q6_K",
          "IQ2_XXS", "IQ2_XS", "IQ2_S", "IQ3_XXS", "IQ3_S", "IQ1_S", "IQ1_M", "IQ4_NL", "IQ4_XS",
          "TQ1_0", "TQ2_0", "MXFP4", "NVFP4", "Q1_0", "Q2_0", "PTQ1_0", "F8_E4M3"]
FTYPES = ["F32", "F16", "BF16"]


def blck(t):
    return int(gg.lib.blck_size(gg.T[t]))


def vec_dot_type(t):
    return gg.TNAME.get(gg.lib.get_type_traits_cpu(gg.T[t]).contents.vec_dot_type, "?")


def make_weight(t, M, K, rng, dist="normal"):
    """Return (raw_bytes(M, rowbytes), w_ref float64 (M,K), info dict)."""
    tid = gg.T[t]
    if dist == "normal":
        x = rng.standard_normal((M, K)).astype(np.float32) * np.exp(rng.uniform(-2, 1, (M, 1))).astype(np.float32)
    elif dist == "ternary":
        x = rng.integers(-1, 2, (M, K)).astype(np.float32) * 0.37
    elif dist == "outlier":
        x = rng.standard_normal((M, K)).astype(np.float32)
        x[rng.random((M, K)) < 0.01] *= 40
    else:
        raise ValueError(dist)
    if t == "F32":
        return x.view(np.uint8).reshape(M, -1), x.astype(np.float64), {"dq_cross": 0.0}
    if t == "F16":
        h = x.astype(np.float16)
        return h.view(np.uint8).reshape(M, -1), h.astype(np.float64), {"dq_cross": 0.0}
    if t == "BF16":
        b = gg.to_bf16(x)
        return b.view(np.uint8).reshape(M, -1), gg.from_bf16(b).astype(np.float64).reshape(M, K), {"dq_cross": 0.0}
    imat = rng.uniform(0.5, 2.0, K).astype(np.float32)
    need_im = bool(gg.lib.quantize_requires_imatrix(tid))
    raw = gg.quantize_c(tid, x, imat if need_im else None).reshape(M, -1)
    wc = gg.to_float_c(tid, raw, M * K).reshape(M, K).astype(np.float64)
    try:
        wp = gq.dequantize(raw, GQT[t]).astype(np.float64).reshape(M, K)
        cross = float(np.max(np.abs(wp - wc) / (np.abs(wc) + 1e-30))) if wc.size else 0.0
        cross_abs = float(np.max(np.abs(wp - wc)))
    except NotImplementedError:
        wp, cross, cross_abs = None, None, None
    info = {"dq_cross": cross, "dq_cross_abs": cross_abs, "ref": "gguf-py" if wp is not None else "C"}
    # The reference uses gguf-py's dequant (independent of the code under test);
    # if they disagree beyond 1 ulp the case is flagged as a dequant finding.
    wref = wp if (wp is not None and cross_abs is not None and cross_abs <= 4 * U32 * (np.abs(wc).max() + 1e-30)) else wc
    return raw, wref, info


def wmag(t, w):
    """Per-element magnitude of the terms the kernel actually adds (see HAS_MIN)."""
    a = np.abs(w)
    if t in HAS_MIN:
        bs = blck(t)
        M, K = w.shape
        am = a.reshape(M, K // bs, bs).max(axis=2, keepdims=True)
        a = a + np.broadcast_to(2 * am, (M, K // bs, bs)).reshape(M, K)
    return a


def act_err(x, vdt):
    """Elementwise hard bound on |x - x_tilde| when the CPU converts activations
    (last axis = K) to the vec_dot type. For any int8 path we take the max of the
    Q8_0 (32-block, fp16 scale) and Q8_K (256-block, fp32 scale) bounds, since
    repack/AMX/tiled/llamafile paths may pick either."""
    ax = np.abs(x)
    K = x.shape[-1]
    if vdt == "F32":
        return np.zeros_like(ax)
    if vdt == "F16":
        return ax * U16 + 2.0 ** -25
    if vdt == "BF16":
        return ax * UBF + 2.0 ** -134
    sh = x.shape[:-1]
    e = np.zeros_like(ax)
    if K % 32 == 0:
        a32 = ax.reshape(*sh, K // 32, 32).max(-1, keepdims=True)
        e = np.maximum(e, np.broadcast_to(a32 * (1 / 254 + U16 + 4 * U32), (*sh, K // 32, 32)).reshape(x.shape))
    if K % 256 == 0:
        a256 = ax.reshape(*sh, K // 256, 256).max(-1, keepdims=True)
        e = np.maximum(e, np.broadcast_to(a256 * (1 / 254 + 4 * U32), (*sh, K // 256, 256)).reshape(x.shape))
    if K % 32 != 0:
        e = np.maximum(e, ax.max(-1, keepdims=True) * (1 / 254 + U16 + 4 * U32))
    return e


def gamma(n, u=U32):
    return n * u / (1 - n * u)


def mm_bound(t, w, x, wm=None):
    """Hard bound for C[n,m] = sum_k w[m,k] x[n,k] (x has shape (..., N, K))."""
    vdt = vec_dot_type(t)
    if vdt not in ("F32", "F16", "BF16"):
        vdt = "Q8"
    wm = wmag(t, w) if wm is None else wm
    ex = act_err(x, vdt)
    K = w.shape[-1]
    # computed = sum_k w_k x~_k (exact integer block sums) + fp32 rounding, so
    # the activation term uses |w|; the rounding term uses the magnitudes of the
    # partial products actually formed (|d q| and |m| separately for min types).
    t1 = ex @ np.abs(w).T
    g = gamma(K + 8) + (U16 if t in HAS_MIN else 0.0)  # Q8_1 stores s=d*sum(q) in fp16
    t2 = g * ((np.abs(x) + ex) @ wm.T)
    return t1 + t2 + 1e-30


def sim_act(x, t):
    """Activations as the CPU sees them: x converted to t's vec_dot_type with ggml's own
    from_float, then expanded back with to_float. Used only for the tighter SUSPECT tier."""
    vdt = vec_dot_type(t)
    if vdt == "F32":
        return x.astype(np.float64)
    if vdt == "F16":
        return x.astype(np.float16).astype(np.float64)
    if vdt == "BF16":
        return gg.from_bf16(gg.to_bf16(x)).astype(np.float64).reshape(x.shape)
    if vdt == "Q8_1":
        vdt = "Q8_0"  # same q and d; Q8_1 only adds s
    tid = gg.T[vdt]
    import ctypes as C
    ff = C.CFUNCTYPE(None, C.c_void_p, C.c_void_p, C.c_int64)(gg.lib.get_type_traits_cpu(tid).contents.from_float)
    K = x.shape[-1]
    rows = np.ascontiguousarray(x.reshape(-1, K), dtype=np.float32)
    rb = gg.lib.row_size(tid, K)
    out = np.empty(rows.shape, np.float64)
    buf = np.zeros(rb, np.uint8)
    for i in range(rows.shape[0]):
        ff(rows[i].ctypes.data, buf.ctypes.data, K)
        if vdt == "Q8_K":  # block: float d; int8 qs[256]; int16 bsums[16]  (no to_float in ggml)
            blk = buf.reshape(K // 256, 292)
            d = blk[:, :4].copy().view(np.float32).astype(np.float64)
            q = blk[:, 4:260].view(np.int8).astype(np.float64)
            out[i] = (q * d).reshape(-1)
        else:
            out[i] = gg.to_float_c(tid, buf, K)
    return out.reshape(x.shape)
