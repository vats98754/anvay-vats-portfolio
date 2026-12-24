"""Attention family: com.microsoft GroupQueryAttention, MultiHeadAttention, RotaryEmbedding, and ONNX
RotaryEmbedding-23 / Attention-23.

Reference: straightforward float64 implementation of the contrib-op docs (and, for ONNX Attention-23,
onnx.reference run in float64).

Bound per output row (b, h, s):
  logit error   ds_j <= scale * c * sum_d |q_d||k_jd|, c = g_{D+2}(u) (+4u for rotary) ; fp16: c uses u16
                 (+ softcap: 64u|s| for the tanh approximation)
  softmax       |dp_j| <= p_j (2 max_j ds_j + 16u + g_L)
  output        |do| <= sum_j |dp_j||v_j| + g_{L+1} sum_j p_j |v_j|   (+ u16|o| and fp16 p rounding for fp16)
  present K/V   copies (rotated keys: 4u(|k1|+|k2|) per element)
"""
import numpy as np
from onnx import TensorProto, helper
from core import In, build, feeds_of, U, gamma

u = U["fp32"]; u16 = U["fp16"]
OT = {np.float32: TensorProto.FLOAT, np.float16: TensorProto.FLOAT16}
FP16_SUB = 2.0 ** -25


def rope(x, pos, cos, sin, interleaved, rot=None):
    """x: (..., S, D) float64; pos: broadcastable (..., S) int; cos/sin: (maxS, rot/2). Returns (y, |y| magnitude)."""
    D = x.shape[-1]
    rot = rot or 2 * cos.shape[1]
    c = cos[pos][..., : rot // 2]; s_ = sin[pos][..., : rot // 2]
    y = x.copy(); mag = np.abs(x).copy()
    if interleaved:
        x1 = x[..., 0:rot:2]; x2 = x[..., 1:rot:2]
        y[..., 0:rot:2] = x1 * c - x2 * s_
        y[..., 1:rot:2] = x2 * c + x1 * s_
        mag[..., 0:rot:2] = np.abs(x1 * c) + np.abs(x2 * s_)
        mag[..., 1:rot:2] = np.abs(x2 * c) + np.abs(x1 * s_)
    else:
        h = rot // 2
        x1 = x[..., :h]; x2 = x[..., h:rot]
        y[..., :h] = x1 * c - x2 * s_
        y[..., h:rot] = x2 * c + x1 * s_
        mag[..., :h] = np.abs(x1 * c) + np.abs(x2 * s_)
        mag[..., h:rot] = np.abs(x2 * c) + np.abs(x1 * s_)
    return y, mag


def cos_sin(maxS, rot, dtype, base=10000.0):
    inv = 1.0 / base ** (np.arange(0, rot, 2) / rot)
    ang = np.arange(maxS)[:, None] * inv[None]
    return np.cos(ang).astype(dtype), np.sin(ang).astype(dtype)


def attend(q, k, v, qmag, kmag, allowed, scale, softcap=0.0, bias=None, sink=None, fp16=False):
    """q: (S,D), k,v: (T,D), allowed: (S,T) bool, bias: (S,T) or None, sink: None | float (smooth softmax logit).
    Returns (out (S,D), det (S,D))."""
    uu = u16 if fp16 else u
    D = q.shape[-1]; T = k.shape[0]
    s = scale * (q @ k.T)
    ds = scale * (gamma(D + 2, uu) + 4 * uu) * (qmag @ kmag.T)
    if softcap > 0:
        t = np.tanh(s / softcap)
        ds = ds * (1 - t * t) + 64 * u * np.abs(softcap * t) + 2 * uu * np.abs(softcap * t)
        s = softcap * t
    if bias is not None:
        s = s + bias
        ds = ds + uu * np.abs(s) + (u16 * np.abs(bias) if fp16 else 0)
    s = np.where(allowed, s, -np.inf)
    m = np.max(s, axis=1, keepdims=True)
    if sink is not None:
        m = np.maximum(m, sink)
    m = np.where(np.isfinite(m), m, 0.0)
    e = np.where(allowed, np.exp(s - m), 0.0)
    den = e.sum(1, keepdims=True) + (np.exp(sink - m) if sink is not None else 0.0)
    p = e / np.where(den == 0, 1, den)
    dsmax = np.max(np.where(allowed, ds, 0), axis=1, keepdims=True)
    dp = p * (2 * dsmax + 16 * u + gamma(T + 2, u) + (2 * u16 if fp16 else 0))
    o = p @ v
    det = dp @ np.abs(v) + gamma(T + 2, uu) * (p @ np.abs(v))
    if fp16:
        det = det + 2 * u16 * np.abs(o) + FP16_SUB
    return o, det


# ---------------------------------------------------------------- GroupQueryAttention
def make_gqa(rng, B=1, S=4, P=0, Hq=4, Hkv=2, D=64, dtype=np.float32, rotary=False, interleaved=False, rot=None,
             window=-1, softcap=0.0, smooth=False, sink=False, packed=False, bias=None, buffer_extra=0,
             pad_lens=None, scale=None, causal=1, qk_output=0, posids=False):
    fp16 = dtype == np.float16
    T = P + S
    Lbuf = (P + buffer_extra) if buffer_extra else P  # past buffer length (shared-buffer mode if extra>0)
    q = rng.standard_normal((B, S, Hq * D)).astype(dtype)
    k = rng.standard_normal((B, S, Hkv * D)).astype(dtype)
    v = rng.standard_normal((B, S, Hkv * D)).astype(dtype)
    pk = rng.standard_normal((B, Hkv, Lbuf, D)).astype(dtype)
    pv = rng.standard_normal((B, Hkv, Lbuf, D)).astype(dtype)
    # per-batch total lengths: prompt with right padding uses pad_lens (valid tokens) when P==0
    if pad_lens is not None:
        tot = np.array(pad_lens, np.int64)
    else:
        tot = np.full(B, T, np.int64)
    seqlens_k = (tot - 1).astype(np.int32)
    total_len = np.array(T + 0, np.int32)
    maxS = T + buffer_extra + 8
    rd = rot or D
    cosc, sinc = cos_sin(maxS, rd, dtype)
    sc = scale if scale is not None else 1 / np.sqrt(D)
    q64 = q.astype(np.float64).reshape(B, S, Hq, D).transpose(0, 2, 1, 3)
    k64 = k.astype(np.float64).reshape(B, S, Hkv, D).transpose(0, 2, 1, 3)
    v64 = v.astype(np.float64).reshape(B, S, Hkv, D).transpose(0, 2, 1, 3)
    out = np.zeros((B, Hq, S, D)); det = np.zeros((B, Hq, S, D))
    presk_ref = np.zeros((B, Hkv, Lbuf if buffer_extra else T, D)); presv_ref = np.zeros_like(presk_ref)
    presk_det = np.zeros_like(presk_ref)
    present_valid = np.zeros(presk_ref.shape, bool)
    bias_arr = None
    if bias is not None:
        bshape = {"full": (B, Hq, S, T), "b1": (1, Hq, S, T), "h1": (B, 1, S, T), "11": (1, 1, S, T)}[bias]
        bias_arr = (rng.standard_normal(bshape) * 2).astype(dtype)
    sink_arr = (rng.standard_normal(Hq)).astype(dtype) if sink else None
    for b in range(B):
        Tb = int(tot[b]); Pb = Tb - S if P > 0 else 0
        Sb = S if P > 0 else Tb  # valid query rows
        pos = np.arange(Pb, Pb + S)
        qb, kb = q64[b], k64[b]
        if rotary:
            qb, qmag = rope(qb, pos, cosc.astype(np.float64), sinc.astype(np.float64), interleaved, rd)
            kb, kmag = rope(kb, pos, cosc.astype(np.float64), sinc.astype(np.float64), interleaved, rd)
        else:
            qmag, kmag = np.abs(qb), np.abs(kb)
        Kall = np.concatenate([pk[b, :, :Pb].astype(np.float64), kb], axis=1)[:, :Tb]
        Vall = np.concatenate([pv[b, :, :Pb].astype(np.float64), v64[b]], axis=1)[:, :Tb]
        Kmag = np.concatenate([np.abs(pk[b, :, :Pb].astype(np.float64)), kmag], axis=1)[:, :Tb]
        presk_ref[b, :, :Tb] = Kall; presv_ref[b, :, :Tb] = Vall
        presk_det[b, :, Pb:Tb] = (4 * (u16 if fp16 else u)) * kmag[:, :Tb - Pb] + (u16 * np.abs(kb[:, :Tb - Pb]) if fp16 else 0)
        present_valid[b, :, :Tb] = True
        qpos = np.arange(Pb, Pb + S)[:, None]; kpos = np.arange(Tb)[None, :]
        allowed = np.ones((S, Tb), bool)
        if causal:
            allowed &= kpos <= qpos
        if window >= 0:
            allowed &= kpos > qpos - window
        for h in range(Hq):
            g = h // (Hq // Hkv)
            bb = None
            if bias_arr is not None:
                bb = bias_arr[b if bias_arr.shape[0] > 1 else 0, h if bias_arr.shape[1] > 1 else 0][:, :Tb].astype(np.float64)
            o, d = attend(qb[h], Kall[g], Vall[g], qmag[h], Kmag[g], allowed, sc, softcap, bb,
                          (float(sink_arr[h]) if sink else (0.0 if smooth else None)), fp16)
            out[b, h] = o; det[b, h] = d
        if Sb < S:  # padded query rows: output unspecified
            out[b, :, Sb:] = np.nan; det[b, :, Sb:] = np.inf
    out = out.transpose(0, 2, 1, 3).reshape(B, S, Hq * D)
    det = det.transpose(0, 2, 1, 3).reshape(B, S, Hq * D)
    attrs = dict(num_heads=Hq, kv_num_heads=Hkv)
    if rotary:
        attrs.update(do_rotary=1, rotary_interleaved=int(interleaved))
    if window >= 0:
        attrs["local_window_size"] = window
    if softcap:
        attrs["softcap"] = softcap
    if smooth:
        attrs["smooth_softmax"] = 1
    if scale is not None:
        attrs["scale"] = scale
    if not causal:
        attrs["causal"] = 0
    if packed:
        qkv = np.concatenate([q, k, v], axis=-1)
        ins = [In("query", qkv), None, None]
    else:
        ins = [In("query", q), In("key", k), In("value", v)]
    ins += [In("past_key", pk), In("past_value", pv), In("seqlens_k", seqlens_k), In("total_sequence_length", total_len),
            In("cos_cache", cosc, init=True) if rotary else None, In("sin_cache", sinc, init=True) if rotary else None,
            None, In("attention_bias", bias_arr) if bias_arr is not None else None,
            In("head_sink", sink_arr, init=True) if sink else None]
    while ins[-1] is None:
        ins.pop()
    ins = [x if x is not None else In("", None) for x in ins]
    outs = [("output", OT[dtype]), ("present_key", OT[dtype]), ("present_value", OT[dtype])]
    m = build("GroupQueryAttention", ins, outs, attrs, domain="com.microsoft", opset=21)
    pk_ref = np.where(present_valid, presk_ref, np.nan); pv_ref = np.where(present_valid, presv_ref, np.nan)
    pdet = np.where(present_valid, presk_det, np.inf)
    return m, feeds_of(ins), [out, pk_ref, pv_ref], [(det, det / 4), (pdet, pdet), (np.where(present_valid, 0.0, np.inf),) * 2]


# ---------------------------------------------------------------- MultiHeadAttention
def make_mha(rng, B=2, S=5, L=7, P=0, H=4, D=32, dtype=np.float32, bias=False, attn_bias=None, kpm=None,
             unidir=0, scale=None):
    fp16 = dtype == np.float16
    q = rng.standard_normal((B, S, H * D)).astype(dtype)
    k = rng.standard_normal((B, L, H * D)).astype(dtype)
    v = rng.standard_normal((B, L, H * D)).astype(dtype)
    bi = rng.standard_normal(3 * H * D).astype(dtype) if bias else None
    pk = rng.standard_normal((B, H, P, D)).astype(dtype) if P else None
    pv = rng.standard_normal((B, H, P, D)).astype(dtype) if P else None
    T = P + L
    ab = None
    if attn_bias:
        bshape = {"full": (B, H, S, T), "b1": (1, H, S, T), "h1": (B, 1, S, T), "11": (1, 1, S, T)}[attn_bias]
        ab = (rng.standard_normal(bshape) * 2).astype(dtype)
    mask = None
    if kpm == "2d":
        mask = (rng.random((B, T)) > 0.3).astype(np.int32); mask[:, 0] = 1
    elif kpm == "1d":  # key lengths
        mask = rng.integers(1, T + 1, size=B).astype(np.int32)
    sc = scale if scale is not None else 1 / np.sqrt(D)
    q64 = q.astype(np.float64); k64 = k.astype(np.float64); v64 = v.astype(np.float64)
    qmag = np.abs(q64); kmag = np.abs(k64)
    if bias:
        b64 = bi.astype(np.float64)
        q64 = q64 + b64[:H * D]; k64 = k64 + b64[H * D:2 * H * D]; v64 = v64 + b64[2 * H * D:]
        qmag = np.abs(q64) + u * 2 * qmag; kmag = np.abs(k64) + 2 * u * kmag
    def heads(x, n):
        return x.reshape(B, n, H, D).transpose(0, 2, 1, 3)
    Q, K, V, QM, KM = heads(q64, S), heads(k64, L), heads(v64, L), heads(qmag, S), heads(kmag, L)
    if P:
        K = np.concatenate([pk.astype(np.float64), K], 2); V = np.concatenate([pv.astype(np.float64), V], 2)
        KM = np.concatenate([np.abs(pk.astype(np.float64)), KM], 2)
    out = np.zeros((B, H, S, D)); det = np.zeros_like(out)
    for b in range(B):
        allowed = np.ones((S, T), bool)
        if unidir:
            allowed &= np.arange(T)[None] <= (np.arange(S)[:, None] + P)
        if kpm == "2d":
            allowed &= mask[b][None].astype(bool)
        elif kpm == "1d":
            allowed &= np.arange(T)[None] < mask[b]
        for h in range(H):
            bb = None
            if ab is not None:
                bb = ab[b if ab.shape[0] > 1 else 0, h if ab.shape[1] > 1 else 0].astype(np.float64)
            o, d = attend(Q[b, h], K[b, h], V[b, h], QM[b, h], KM[b, h], allowed, sc, 0.0, bb, None, fp16)
            out[b, h] = o; det[b, h] = d + (gamma(4, u) * np.abs(o) if bias else 0)
    out = out.transpose(0, 2, 1, 3).reshape(B, S, H * D); det = det.transpose(0, 2, 1, 3).reshape(B, S, H * D)
    attrs = dict(num_heads=H, unidirectional=unidir)
    if scale is not None:
        attrs["scale"] = scale
    ins = [In("query", q), In("key", k), In("value", v), In("bias", bi, init=True) if bias else None,
           In("key_padding_mask", mask) if mask is not None else None, In("attention_bias", ab) if ab is not None else None,
           In("past_key", pk) if P else None, In("past_value", pv) if P else None]
    while ins[-1] is None:
        ins.pop()
    ins = [x if x is not None else In("", None) for x in ins]
    outs = [("output", OT[dtype])]
    refs = [out]; bnds = [(det, det / 4)]
    if P:
        outs += [("present_key", OT[dtype]), ("present_value", OT[dtype])]
        refs += [K, V]; bnds += [(np.full(K.shape, 0.0) + (gamma(2, u) * np.abs(K) if bias else 0),) * 2,
                                 (np.full(V.shape, 0.0) + (gamma(2, u) * np.abs(V) if bias else 0),) * 2]
    m = build("MultiHeadAttention", ins, outs, attrs, domain="com.microsoft", opset=21)
    return m, feeds_of(ins), refs, bnds


# ---------------------------------------------------------------- RotaryEmbedding
def make_rope(rng, B=2, S=5, N=4, D=64, rot=None, interleaved=False, layout="bsh", pos="2d", dtype=np.float32,
              onnx23=False):
    rd = rot or D
    maxS = 64
    cosc, sinc = cos_sin(maxS, rd, dtype)
    x = rng.standard_normal((B, S, N, D)).astype(dtype)
    if pos == "2d":
        pid = rng.integers(0, maxS, size=(B, S)).astype(np.int64)
        P = pid
    else:
        off = int(rng.integers(0, maxS - S))
        pid = np.array([off], np.int64)
        P = np.broadcast_to(off + np.arange(S), (B, S))
    xb = x.astype(np.float64).transpose(0, 2, 1, 3)  # B N S D
    y, mag = rope(xb, P[:, None, :], cosc.astype(np.float64), sinc.astype(np.float64), interleaved, rd)
    det = 4 * (u16 if dtype == np.float16 else u) * mag + (u16 * np.abs(y) if dtype == np.float16 else 0)
    if layout == "bsh":
        xin = x.reshape(B, S, N * D); y = y.transpose(0, 2, 1, 3).reshape(B, S, N * D)
        det = det.transpose(0, 2, 1, 3).reshape(B, S, N * D)
    elif layout == "bnsh":
        xin = np.ascontiguousarray(x.transpose(0, 2, 1, 3))
    elif layout == "bsnh":  # onnx-23 only
        xin = x; y = y.transpose(0, 2, 1, 3); det = det.transpose(0, 2, 1, 3)
    attrs = dict(interleaved=int(interleaved))
    if rot is not None or layout == "bsh":
        attrs.update(num_heads=N, rotary_embedding_dim=rd if rot is not None else 0)
        if rot is None:
            attrs.pop("rotary_embedding_dim")
    if onnx23:
        if layout != "bsh":
            attrs.pop("num_heads", None)
        if pos == "2d":
            ins = [In("X", xin), In("cos", cosc, init=True), In("sin", sinc, init=True), In("pid", pid)]
        else:  # onnx-23: no position_ids -> cos/sin are (B,S,rot/2)
            cc = np.broadcast_to(cosc[P], (B, S, rd // 2)).astype(dtype); ss = np.broadcast_to(sinc[P], (B, S, rd // 2)).astype(dtype)
            ins = [In("X", xin), In("cos", np.ascontiguousarray(cc)), In("sin", np.ascontiguousarray(ss))]
        m = build("RotaryEmbedding", ins, [("Y", OT[dtype])], attrs, opset=23)
    else:
        ins = [In("X", xin), In("pid", pid), In("cos", cosc, init=True), In("sin", sinc, init=True)]
        m = build("RotaryEmbedding", ins, [("Y", OT[dtype])], attrs, domain="com.microsoft", opset=21)
    return m, feeds_of(ins), [y], [(det, det / 4)]


def make_case(rng, kind, **kw):
    return {"gqa": make_gqa, "mha": make_mha, "rope": make_rope}[kind](rng, **kw)


def cases():
    for dt in (np.float32, np.float16):
        dn = np.dtype(dt).name
        base = dict(kind="gqa", dtype=dt)
        grid = [
            ("prompt", dict(B=2, S=6, P=0)),
            ("prompt-long", dict(B=1, S=67, P=0, D=128, Hq=8, Hkv=2)),
            ("decode", dict(B=3, S=1, P=9)),
            ("decode-long", dict(B=1, S=1, P=300, D=128, Hq=8, Hkv=1)),
            ("chunk", dict(B=1, S=5, P=7)),
            ("mqa", dict(B=2, S=3, P=0, Hq=6, Hkv=1)),
            ("mha-eq", dict(B=1, S=3, P=4, Hq=3, Hkv=3)),
            ("d80", dict(B=1, S=5, P=3, D=80)),
            ("d96", dict(B=1, S=5, P=0, D=96)),
            ("rot", dict(B=2, S=4, P=0, rotary=True)),
            ("rot-decode", dict(B=2, S=1, P=6, rotary=True)),
            ("rot-int", dict(B=2, S=4, P=0, rotary=True, interleaved=True)),
            ("rot-int-decode", dict(B=1, S=1, P=6, rotary=True, interleaved=True)),
            ("rot-partial", dict(B=1, S=4, P=0, rotary=True, rot=32)),
            ("rot-partial-int", dict(B=1, S=3, P=5, rotary=True, rot=32, interleaved=True)),
            ("rot-chunk", dict(B=1, S=4, P=5, rotary=True)),
            ("window", dict(B=1, S=12, P=0, window=4)),
            ("window-decode", dict(B=2, S=1, P=20, window=5)),
            ("window-chunk", dict(B=1, S=6, P=10, window=3)),
            ("softcap", dict(B=1, S=7, P=0, softcap=5.0)),
            ("softcap-decode", dict(B=1, S=1, P=7, softcap=2.0)),
            ("smooth", dict(B=1, S=5, P=0, smooth=True)),
            ("smooth-decode", dict(B=2, S=1, P=4, smooth=True)),
            ("sink", dict(B=1, S=5, P=0, sink=True)),
            ("sink-decode", dict(B=1, S=1, P=5, sink=True)),
            ("packed", dict(B=2, S=4, P=0, packed=True)),
            ("packed-decode", dict(B=2, S=1, P=3, packed=True)),
            ("bias-full", dict(B=2, S=3, P=0, bias="full")),
            ("bias-11", dict(B=2, S=3, P=0, bias="11")),
            ("bias-decode", dict(B=2, S=1, P=5, bias="b1")),
            ("bias-chunk", dict(B=1, S=3, P=4, bias="h1")),
            ("sharedbuf-decode", dict(B=2, S=1, P=5, buffer_extra=6)),
            ("pad-prompt", dict(B=3, S=6, P=0, pad_lens=[6, 3, 1])),
            ("scale", dict(B=1, S=4, P=0, scale=0.3)),
            ("noncausal", dict(B=1, S=4, P=0, causal=0)),
            ("window-rot-softcap", dict(B=1, S=9, P=0, window=3, rotary=True, softcap=4.0)),
            ("all-decode", dict(B=2, S=1, P=12, window=6, rotary=True, interleaved=True, softcap=3.0, sink=True)),
        ]
        for nm, kw in grid:
            yield f"gqa-{nm}-{dn}", dict(base, **kw)
        mbase = dict(kind="mha", dtype=dt)
        mgrid = [("plain", {}), ("bias", dict(bias=True)), ("unidir", dict(unidir=1, S=5, L=5)),
                 ("past", dict(P=4, L=1, S=1)), ("past-unidir", dict(P=4, L=3, S=3, unidir=1)),
                 ("ab-full", dict(attn_bias="full")), ("ab-11", dict(attn_bias="11")), ("ab-h1", dict(attn_bias="h1")),
                 ("kpm2d", dict(kpm="2d")), ("kpm1d", dict(kpm="1d")), ("scale", dict(scale=0.2)),
                 ("d128", dict(D=128, H=2)), ("long", dict(S=70, L=300, H=2, D=64)), ("s1", dict(S=1, L=1))]
        for nm, kw in mgrid:
            yield f"mha-{nm}-{dn}", dict(mbase, **kw)
        for onnx23 in (False, True):
            for lay in ("bsh", "bnsh"):
                for inter in (False, True):
                    for rot in (None, 32):
                        for pos in ("2d", "off"):
                            if onnx23 and rot is not None and lay != "bsh":
                                pass
                            yield (f"rope-{'onnx' if onnx23 else 'ms'}-{lay}-int{int(inter)}-rot{rot}-{pos}-{dn}",
                                   dict(kind="rope", layout=lay, interleaved=inter, rot=rot, pos=pos, dtype=dt, onnx23=onnx23))


# ---------------------------------------------------------------- GQA with quantized KV cache (CPU int8 / int4)
def _q_kv(x, scale, bits, xerr=0.0):
    """xerr: bound on the error of x as ORT may have computed it (e.g. rotated in fp16)."""
    lo, hi = (-128, 127) if bits == 8 else (-8, 7)
    v = x / scale
    q = np.clip(np.round(v), lo, hi)
    tie = np.abs(np.abs(v - np.trunc(v)) - 0.5) < 1e-5 * (1 + np.abs(v)) + xerr / scale
    return q, tie


def _pack4(q):
    q = q.astype(np.int64) + 8
    if q.shape[-1] % 2:
        q = np.concatenate([q, np.full(q.shape[:-1] + (1,), 8)], -1)
    return ((q[..., 0::2] & 15) | ((q[..., 1::2] & 15) << 4)).astype(np.uint8)


def make_gqa_quant(rng, B=1, S=1, P=8, Hq=4, Hkv=2, D=64, bits=8, per_channel=False, dtype=np.float32,
                   rotary=False, window=-1, bias=None, sink=False, softcap=0.0, buffer_extra=0):
    fp16 = dtype == np.float16
    T = P + S
    Lbuf = P + buffer_extra
    q = rng.standard_normal((B, S, Hq * D)).astype(dtype)
    k = rng.standard_normal((B, S, Hkv * D)).astype(dtype)
    v = rng.standard_normal((B, S, Hkv * D)).astype(dtype)
    qmax = 127 if bits == 8 else 7
    sshape = (1, Hkv, 1, D) if per_channel else (1,)
    ks = (rng.uniform(3.0, 4.0, size=sshape) / qmax).astype(np.float32)  # |k| < 3 mostly -> little clamping
    vs = (rng.uniform(3.0, 4.0, size=sshape) / qmax).astype(np.float32)
    lo, hi = (-128, 127) if bits == 8 else (-8, 7)
    pkq = rng.integers(lo, hi + 1, size=(B, Hkv, Lbuf, D)); pvq = rng.integers(lo, hi + 1, size=(B, Hkv, Lbuf, D))
    ksb = ks.reshape((1, Hkv, 1, D) if per_channel else (1, 1, 1, 1)).astype(np.float64)
    vsb = vs.reshape((1, Hkv, 1, D) if per_channel else (1, 1, 1, 1)).astype(np.float64)
    maxS = T + 8
    cosc, sinc = cos_sin(maxS, D, dtype)
    sc = 1 / np.sqrt(D)
    q64 = q.astype(np.float64).reshape(B, S, Hq, D).transpose(0, 2, 1, 3)
    k64 = k.astype(np.float64).reshape(B, S, Hkv, D).transpose(0, 2, 1, 3)
    v64 = v.astype(np.float64).reshape(B, S, Hkv, D).transpose(0, 2, 1, 3)
    out = np.zeros((B, Hq, S, D)); det = np.zeros_like(out)
    Lp = Lbuf if buffer_extra else T
    pres_k = np.zeros((B, Hkv, Lp, D)); pres_v = np.zeros_like(pres_k); pres_dc = np.ones((B, Hkv, Lp, D), bool)
    pres_tie_k = np.zeros_like(pres_dc); pres_tie_v = np.zeros_like(pres_dc)
    bias_arr = (rng.standard_normal((B, Hq, S, T)) * 2).astype(dtype) if bias else None
    sink_arr = rng.standard_normal(Hq).astype(dtype) if sink else None
    for b in range(B):
        pos = np.arange(P, P + S)
        qb, kb = q64[b], k64[b]
        if rotary:
            qb, qmag = rope(qb, pos, cosc.astype(np.float64), sinc.astype(np.float64), False, D)
            kb, kmag = rope(kb, pos, cosc.astype(np.float64), sinc.astype(np.float64), False, D)
        else:
            qmag, kmag = np.abs(qb), np.abs(kb)
        uu = u16 if fp16 else u
        knq, ktie = _q_kv(kb, ksb[0], bits, 4 * uu * kmag); vnq, vtie = _q_kv(v64[b], vsb[0], bits)
        Kq = np.concatenate([pkq[b, :, :P], knq], 1); Vq = np.concatenate([pvq[b, :, :P], vnq], 1)
        Kd = Kq * ksb[0]; Vd = Vq * vsb[0]
        pres_k[b, :, :T] = Kq; pres_v[b, :, :T] = Vq; pres_dc[b, :, :T] = False
        pres_tie_k[b, :, P:T] = ktie; pres_tie_v[b, :, P:T] = vtie
        # perturbation allowance for new K/V (attention may read unquantized new K/V): s/2 per element
        Kmag = np.abs(Kd).copy(); Kmag[:, P:] += ksb[0] / 2 + kmag * 0
        Vabs_extra = np.zeros_like(Vd); Vabs_extra[:, P:] = vsb[0] / 2 + np.abs(v64[b]) * 8 * u
        qpos = pos[:, None]; kpos = np.arange(T)[None]
        allowed = kpos <= qpos
        if window >= 0:
            allowed &= kpos > qpos - window
        for h in range(Hq):
            g = h // (Hq // Hkv)
            bb = bias_arr[b, h].astype(np.float64) if bias else None
            # add the K-perturbation to the logit bound by inflating |k| (exact since bound is linear)
            o, d = attend(qb[h], Kd[g], Vd[g], qmag[h], Kmag[g], allowed, sc, softcap, bb,
                          (float(sink_arr[h]) if sink else None), fp16)
            Kpert = np.zeros_like(Kd[g]); Kpert[P:] = ksb[0, 0] / 2 if not per_channel else ksb[0, g] / 2
            ds_extra = sc * (np.abs(qb[h]) @ np.broadcast_to(Kpert, Kd[g].shape).T)
            # recompute p for the bound terms
            s = sc * qb[h] @ Kd[g].T
            if softcap:
                s = softcap * np.tanh(s / softcap)
            if bb is not None:
                s = s + bb
            s = np.where(allowed, s, -np.inf); mm = s.max(1, keepdims=True)
            if sink:
                mm = np.maximum(mm, float(sink_arr[h]))
            e = np.where(allowed, np.exp(s - mm), 0); den = e.sum(1, keepdims=True) + (np.exp(float(sink_arr[h]) - mm) if sink else 0)
            p = e / den
            dmax = np.max(np.where(allowed, ds_extra, 0), 1, keepdims=True)
            d = d + (2 * dmax * p) @ (np.abs(Vd[g]) + Vabs_extra[g]) + p @ Vabs_extra[g]
            out[b, h] = o; det[b, h] = d
    out = out.transpose(0, 2, 1, 3).reshape(B, S, Hq * D); det = det.transpose(0, 2, 1, 3).reshape(B, S, Hq * D)
    qt = "PER_CHANNEL" if per_channel else "PER_TENSOR"
    attrs = dict(num_heads=Hq, kv_num_heads=Hkv, k_quant_type=qt, v_quant_type=qt, kv_cache_bit_width=bits)
    if rotary:
        attrs["do_rotary"] = 1
    if window >= 0:
        attrs["local_window_size"] = window
    if softcap:
        attrs["softcap"] = softcap
    if bits == 8:
        pk_in, pv_in = pkq.astype(np.int8), pvq.astype(np.int8)
        ctype = TensorProto.INT8
        rk, rv = np.where(pres_dc, np.nan, pres_k), np.where(pres_dc, np.nan, pres_v)
        dk = np.where(pres_dc, np.inf, np.where(pres_tie_k, 1.5, 0.5)); dv = np.where(pres_dc, np.inf, np.where(pres_tie_v, 1.5, 0.5))
    else:
        pk_in, pv_in = _pack4(pkq), _pack4(pvq)
        ctype = TensorProto.UINT8
        rk = _pack4(np.where(pres_dc, 0, pres_k)).astype(np.float64); rv = _pack4(np.where(pres_dc, 0, pres_v)).astype(np.float64)
        def pairs(a):
            if a.shape[-1] % 2:
                a = np.concatenate([a, np.zeros(a.shape[:-1] + (1,), bool)], -1)
            return a[..., 0::2] | a[..., 1::2]
        dck = pairs(pres_dc); tk = pairs(pres_tie_k); tv = pairs(pres_tie_v)
        dk = np.where(dck | tk, np.inf, 0.5); dv = np.where(dck | tv, np.inf, 0.5)
    ins = [In("query", q), In("key", k), In("value", v), In("past_key", pk_in), In("past_value", pv_in),
           In("seqlens_k", np.full(B, T - 1, np.int32)), In("total_sequence_length", np.array(T, np.int32)),
           In("cos_cache", cosc, init=True) if rotary else None, In("sin_cache", sinc, init=True) if rotary else None,
           None, In("attention_bias", bias_arr) if bias else None, In("head_sink", sink_arr, init=True) if sink else None,
           In("k_scale", ks, init=True), In("v_scale", vs, init=True)]
    ins = [x if x is not None else In("", None) for x in ins]
    outs = [("output", OT[dtype]), ("present_key", ctype), ("present_value", ctype)]
    m = build("GroupQueryAttention", ins, outs, attrs, domain="com.microsoft", opset=21)
    return m, feeds_of(ins), [out, rk, rv], [(det, det / 4), (dk, dk), (dv, dv)]


_old_make_case = make_case


def make_case(rng, kind, **kw):  # noqa: F811
    if kind == "gqaq":
        return make_gqa_quant(rng, **kw)
    return _old_make_case(rng, kind, **kw)


_old_cases = cases


def cases():  # noqa: F811
    yield from _old_cases()
    # long decode: exercises flash-decoding KV split (batch*heads < threads, KV > block)
    for dt in (np.float32, np.float16):
        dn = np.dtype(dt).name
        yield f"gqa-flashdecode-{dn}", dict(kind="gqa", dtype=dt, B=1, S=1, P=3000, Hq=2, Hkv=1, D=64)
        yield f"gqa-flashdecode-window-{dn}", dict(kind="gqa", dtype=dt, B=1, S=1, P=3000, Hq=2, Hkv=1, D=64, window=700)
        yield f"gqa-longprompt-{dn}", dict(kind="gqa", dtype=dt, B=1, S=600, P=0, Hq=2, Hkv=1, D=64)
        yield f"gqa-longprompt-window-{dn}", dict(kind="gqa", dtype=dt, B=1, S=600, P=0, Hq=2, Hkv=1, D=64, window=100)
        for bits in (8, 4):
            for pc in (False, True):
                base = dict(kind="gqaq", dtype=dt, bits=bits, per_channel=pc)
                tag = f"gqaq-b{bits}-{'pc' if pc else 'pt'}"
                yield f"{tag}-decode-{dn}", dict(base, B=2, S=1, P=9)
                yield f"{tag}-prompt-{dn}", dict(base, B=2, S=6, P=0)
                yield f"{tag}-chunk-{dn}", dict(base, B=1, S=4, P=5)
                yield f"{tag}-rot-{dn}", dict(base, B=1, S=1, P=7, rotary=True)
                yield f"{tag}-window-{dn}", dict(base, B=1, S=1, P=20, window=6)
                yield f"{tag}-softcap-{dn}", dict(base, B=1, S=1, P=7, softcap=3.0)
                yield f"{tag}-sink-{dn}", dict(base, B=1, S=1, P=7, sink=True)
                yield f"{tag}-bias-{dn}", dict(base, B=1, S=3, P=4, bias=True)
                yield f"{tag}-d80-{dn}", dict(base, B=1, S=1, P=7, D=80)
                yield f"{tag}-d33-{dn}", dict(base, B=1, S=1, P=7, D=33) if bits == 4 else dict(base, B=1, S=1, P=7, D=40)
                yield f"{tag}-sharedbuf-{dn}", dict(base, B=1, S=1, P=7, buffer_extra=5)
                yield f"{tag}-longdecode-{dn}", dict(base, B=1, S=1, P=3000, Hq=2, Hkv=1)
                yield f"{tag}-longprompt-{dn}", dict(base, B=1, S=300, P=0, Hq=2, Hkv=1)
