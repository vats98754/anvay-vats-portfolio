"""Normalisation, softmax, activations, TopK, CumSum, fp16 reductions.

Bounds (fp32 unit roundoff u, fp16 u16; all inputs exactly representable in their type):
  LayerNorm-type: mean error dm <= g_H mean|x|; variance error (covering BOTH two-pass and the
    E[x^2]-mean^2 formula) dv <= g_{H+4}(E[x^2] + mean^2) + 2 dm (|mean|+mean|x|);
    rstd rel. error <= dv / (2(var+eps)) + 4u;  |dy| <= |g| rstd (u|x-m| + dm) + |g||x-m| rstd * rel + u|g(x-m)rstd| + u|b|.
    fp16 I/O adds: input-sum rounded to fp16 (Skip* ops expose it as an output) propagated through the
    same formula, plus u16|y| output rounding.
  Softmax: |dy_i| <= y_i (2 g_n + 16u) [exp is an approximation in MLAS; 16u covers a few-ulp exp]
  Transcendental activations (erf/tanh/sigmoid approximations): |dy| <= 64u(|x|+|y|) [engineering bound;
    the IEEE model does not bound a library approximation, so we only report gross violations].
  CumSum: g_n * cumsum|x|. Reductions in fp16: we allow fp16 accumulation g_n(u16) sum|x| (+u16|y|).
  TopK: exact values; indices exact with ONNX tie rule (lower index first).
"""
import numpy as np
from math import erf, sqrt, pi
from onnx import TensorProto
from core import In, build, feeds_of, U, gamma

u = U["fp32"]; u16 = U["fp16"]
FP16_SUB = 2.0 ** -25   # half the spacing of fp16 subnormals: no fp16 result can be closer than this
FP32_SUB = 2.0 ** -126  # below the smallest normal fp32, relative accuracy is not available
OT = {np.float32: TensorProto.FLOAT, np.float16: TensorProto.FLOAT16}


def ln_ref(x, g, b, eps, axis, simplified=False):
    x = x.astype(np.float64)
    axes = tuple(range(axis % x.ndim, x.ndim))
    H = int(np.prod([x.shape[a] for a in axes]))
    if simplified:
        m = np.zeros_like(x.mean(axis=axes, keepdims=True))
    else:
        m = x.mean(axis=axes, keepdims=True)
    d = x - m
    var = (d * d).mean(axis=axes, keepdims=True)
    rstd = 1 / np.sqrt(var + eps)
    gg = g.astype(np.float64) if g is not None else 1.0
    y = d * rstd * gg + (b.astype(np.float64) if b is not None else 0)
    # bound
    mabs = np.abs(x).mean(axis=axes, keepdims=True)
    dm = 0 if simplified else gamma(H + 2, u) * mabs
    ex2 = (x * x).mean(axis=axes, keepdims=True)
    dv = gamma(H + 4, u) * (ex2 + m * m) + 2 * dm * (np.abs(m) + mabs)
    rel = dv / (2 * (var + eps)) + 4 * u
    det = np.abs(gg) * rstd * (u * np.abs(d) + dm) + np.abs(gg) * np.abs(d) * rstd * rel + \
        2 * u * np.abs(d * rstd * gg) + (u * np.abs(b) if b is not None else 0)
    return y, det, d, rstd, H, axes


def perturb_ln(e, d, rstd, g, axes):
    """Output perturbation of (simplified) LayerNorm for an input perturbation |e| (first order, x1.5)."""
    gg = np.abs(g.astype(np.float64)) if g is not None else 1.0
    me = e.mean(axis=axes, keepdims=True)
    t = (np.abs(d) * (e + me)).mean(axis=axes, keepdims=True)
    return 1.5 * gg * (rstd * (e + me) + np.abs(d) * rstd ** 3 * t)


def make_layernorm(rng, shape, axis=-1, dtype=np.float32, eps=1e-5, bias=True, offset=0.0, op="LayerNormalization",
                   stash=False):
    x = (rng.standard_normal(shape) + offset).astype(dtype)
    nshape = shape[axis % len(shape):]
    g = rng.standard_normal(nshape).astype(dtype)
    b = rng.standard_normal(nshape).astype(dtype) if bias else None
    simplified = op in ("RMSNormalization", "SimplifiedLayerNormalization")
    y, det, d, rstd, H, axes = ln_ref(x, g, b if not simplified else None, eps, axis, simplified)
    if dtype == np.float16:  # fp16 intermediates: (x-m), *rstd, *g, +b each rounded to fp16, + half a subnormal step
        t = np.abs(d * rstd * (g.astype(np.float64)))
        det = det + u16 * (4 * t + 2 * (np.abs(b.astype(np.float64)) if (b is not None and not simplified) else 0) + np.abs(y)) + FP16_SUB
    ins = [In("x", x), In("g", g, init=True)] + ([In("b", b, init=True)] if (bias and not simplified) else [])
    attrs = dict(axis=axis, epsilon=eps)
    if op == "LayerNormalization" and stash:
        attrs["stash_type"] = 1
    opset = 23 if op == "RMSNormalization" else 17
    m = build(op, ins, [("y", OT[dtype])], attrs, opset=opset)
    return m, feeds_of(ins), [y], [(det, det / 4)]


def make_skipln(rng, B, S, H, dtype=np.float32, eps=1e-5, beta=True, bias=True, skip_bcast=False,
                simplified=False, outputs=4, offset=0.0):
    x = (rng.standard_normal((B, S, H)) + offset).astype(dtype)
    sk = rng.standard_normal((S, H) if skip_bcast else (B, S, H)).astype(dtype)
    g = rng.standard_normal(H).astype(dtype)
    bt = rng.standard_normal(H).astype(dtype) if (beta and not simplified) else None
    bi = rng.standard_normal(H).astype(dtype) if bias else None
    s64 = x.astype(np.float64) + sk.astype(np.float64) + (bi.astype(np.float64) if bias else 0)
    y, det, d, rstd, Hh, axes = ln_ref(s64, g, bt, eps, -1, simplified)
    # the sum itself is rounded (twice) in fp32, or to fp16 for fp16 I/O
    us = u16 if dtype == np.float16 else u
    e = 2 * us * (np.abs(x) + np.abs(sk) + (np.abs(bi) if bias else 0)).astype(np.float64)
    det = det + perturb_ln(e, d, rstd, g, axes)
    if dtype == np.float16:
        det = det + 3 * u16 * np.abs(y) + FP16_SUB
    det_sum = e + (u16 * np.abs(s64) if dtype == np.float16 else 0)
    ins = [In("x", x), In("skip", sk), In("g", g, init=True)]
    if not simplified:
        ins.append(In("beta", bt, init=True) if beta else None)
    ins.append(In("bias", bi, init=True) if bias else None)
    while ins[-1] is None:
        ins.pop()
    op = "SkipSimplifiedLayerNormalization" if simplified else "SkipLayerNormalization"
    outs = [("y", OT[dtype])]
    refs = [y]; bounds = [(det, det / 4)]
    if outputs == 4:
        outs += [("mean", TensorProto.FLOAT), ("istd", TensorProto.FLOAT), ("sum", OT[dtype])]
        refs += [None, None, s64]; bounds += [None, None, (det_sum, det_sum)]
    m = build(op, ins, outs, dict(epsilon=eps), domain="com.microsoft", opset=17)
    return m, feeds_of(ins), refs, bounds


def softmax_ref(x, axis):
    x = x.astype(np.float64)
    e = np.exp(x - x.max(axis=axis, keepdims=True))
    return e / e.sum(axis=axis, keepdims=True)


def make_softmax(rng, shape, axis, dtype=np.float32, op="Softmax", opset=13, scale=3.0, masked=False):
    x = (rng.standard_normal(shape) * scale).astype(dtype)
    if masked:
        x.reshape(-1)[rng.choice(x.size, x.size // 3, replace=False)] = -np.inf if dtype != np.float16 else np.float16(-65504)
    n = shape[axis]
    if opset < 13:  # coerced 2D semantics
        a = axis % len(shape)
        x2 = x.reshape(int(np.prod(shape[:a])), -1)
        y = softmax_ref(x2, 1).reshape(shape)
        n = x2.shape[1]
    else:
        y = softmax_ref(x, axis)
    if op == "LogSoftmax":
        with np.errstate(divide="ignore"):
            y = np.log(y)
        lse_mag = np.abs(x.astype(np.float64)).max(axis=axis if opset >= 13 else None, keepdims=True) if opset >= 13 else np.abs(x).max()
        det = 16 * u * (np.abs(y) + lse_mag) + gamma(n + 2, u) * 4
        y = np.where(np.isinf(y), y, y)
    else:
        det = y * (2 * gamma(n + 2, u) + 16 * u) + FP32_SUB
    if dtype == np.float16:
        det = det + u16 * np.abs(y) * 2 + (u16 * 4 * np.abs(np.abs(y)) if op == "LogSoftmax" else 0) + FP16_SUB
        if op == "LogSoftmax":
            det = det + u16 * np.abs(x.astype(np.float64)) * 2
    m = build(op, [In("x", x)], [("y", OT[dtype])], dict(axis=axis), opset=opset)
    return m, {"x": x}, [y], [(det, det / 4)]


_erf = np.vectorize(erf)


def gelu(x):
    return 0.5 * x * (1 + _erf(x / sqrt(2)))


def gelu_tanh(x):
    return 0.5 * x * (1 + np.tanh(sqrt(2 / pi) * (x + 0.044715 * x ** 3)))


def make_act(rng, op, shape=(4, 33, 129), dtype=np.float32, bias=False, scale=3.0):
    x = (rng.standard_normal(shape) * scale).astype(dtype)
    x.reshape(-1)[:6] = np.array([0, -0.0, 10, -10, 30, -30], dtype=dtype)
    b = rng.standard_normal(shape[-1]).astype(dtype) if bias else None
    xv = x.astype(np.float64) + (b.astype(np.float64) if bias else 0)
    attrs, domain, opset = {}, "com.microsoft", 17
    if op == "Gelu":
        y = gelu(xv)
    elif op == "GeluOnnx":
        y = gelu(xv); domain = ""; opset = 20
    elif op == "GeluOnnxTanh":
        y = gelu_tanh(xv); domain = ""; opset = 20; attrs = dict(approximate="tanh")
    elif op == "FastGelu":
        y = gelu_tanh(xv)
    elif op == "BiasGelu":
        y = gelu(xv)
    elif op == "QuickGelu":
        alpha = 1.702
        y = xv / (1 + np.exp(-alpha * xv)); attrs = dict(alpha=alpha)
    det = 64 * u * (np.abs(xv) + np.abs(y)) + (2 * u * np.abs(xv) if bias else 0)
    if dtype == np.float16:  # fp16 intermediates: each of the few ops may round to fp16
        det = det + 4 * u16 * (np.abs(y) + np.abs(xv)) + FP16_SUB
    ins = [In("x", x)] + ([In("b", b, init=True)] if bias else [])
    name = {"GeluOnnx": "Gelu", "GeluOnnxTanh": "Gelu"}.get(op, op)
    m = build(name, ins, [("y", OT[dtype])], attrs, domain=domain, opset=opset)
    return m, feeds_of(ins), [y], [(det, det / 4)]


def make_topk(rng, shape, axis, k, largest=1, sorted_=1, ties=False, dtype=np.float32):
    if ties:
        x = rng.integers(-3, 4, size=shape).astype(dtype)
    else:
        x = rng.standard_normal(shape).astype(dtype)
    xv = np.moveaxis(x.astype(np.float64), axis, -1)
    n = xv.shape[-1]
    idx = np.arange(n)
    key = -xv if largest else xv
    order = np.lexsort((np.broadcast_to(idx, xv.shape), key), axis=-1)[..., :k]
    vals = np.take_along_axis(xv, order, -1)
    refv = np.moveaxis(vals, -1, axis); refi = np.moveaxis(order, -1, axis).astype(np.float64)
    m = build("TopK", [In("x", x), In("k", np.array([k], np.int64), init=True)],
              [("v", OT[dtype]), ("i", TensorProto.INT64)], dict(axis=axis, largest=largest, sorted=sorted_), opset=11 if False else 13)
    if not sorted_:
        return m, {"x": x}, [None, None], [None, None]  # order unspecified; covered by cross-check only
    return m, {"x": x}, [refv, refi], [(0.0, 0.0), (0.0, 0.0)]


def make_cumsum(rng, shape, axis, exclusive=0, reverse=0, dtype=np.float32):
    x = rng.standard_normal(shape).astype(dtype)
    xv = x.astype(np.float64)
    if reverse:
        xv = np.flip(xv, axis)
    c = np.cumsum(xv, axis=axis)
    ca = np.cumsum(np.abs(xv), axis=axis)
    if exclusive:
        c = np.concatenate([np.zeros_like(np.take(c, [0], axis)), np.delete(c, -1, axis)], axis)
        ca = np.concatenate([np.zeros_like(np.take(ca, [0], axis)), np.delete(ca, -1, axis)], axis)
    if reverse:
        c = np.flip(c, axis); ca = np.flip(ca, axis)
    n = shape[axis]
    uu = u16 if dtype == np.float16 else u
    det = gamma(n + 1, uu) * ca + 1e-30
    m = build("CumSum", [In("x", x), In("ax", np.array(axis, np.int64), init=True)], [("y", OT[dtype])],
              dict(exclusive=exclusive, reverse=reverse), opset=14)
    return m, {"x": x}, [c], [(det, det / 4)]


def make_reduce(rng, op, shape, axes, keepdims=1, dtype=np.float16, offset=0.0):
    x = (rng.standard_normal(shape) + offset).astype(dtype)
    xv = x.astype(np.float64)
    ax = tuple(axes)
    n = int(np.prod([shape[a] for a in ax]))
    uu = u16 if dtype == np.float16 else u
    if op == "ReduceSum":
        y = xv.sum(ax, keepdims=bool(keepdims)); det = gamma(n + 1, uu) * np.abs(xv).sum(ax, keepdims=bool(keepdims))
    elif op == "ReduceMean":
        y = xv.mean(ax, keepdims=bool(keepdims)); det = gamma(n + 2, uu) * np.abs(xv).mean(ax, keepdims=bool(keepdims))
    elif op == "ReduceMax":
        y = xv.max(ax, keepdims=bool(keepdims)); det = 0 * y
    elif op == "ReduceMin":
        y = xv.min(ax, keepdims=bool(keepdims)); det = 0 * y
    elif op == "ReduceSumSquare":
        y = (xv * xv).sum(ax, keepdims=bool(keepdims)); det = gamma(n + 2, uu) * y
    elif op == "ReduceL2":
        y = np.sqrt((xv * xv).sum(ax, keepdims=bool(keepdims))); det = gamma(n + 4, uu) * y
    elif op == "ReduceLogSumExp":
        mx = xv.max(ax, keepdims=True)
        y = (np.log(np.exp(xv - mx).sum(ax, keepdims=True)) + mx)
        if not keepdims:
            y = np.squeeze(y, ax)
        det = (gamma(n + 4, uu) + 16 * uu) * (np.abs(y) + 1) * 2
    if dtype == np.float16:
        det = det + u16 * np.abs(y)
    big = np.abs(y) > 65504
    if dtype == np.float16:
        y = np.where(big, np.sign(y) * np.inf, y)
    m = build(op, [In("x", x), In("axes", np.array(axes, np.int64), init=True)], [("y", OT[dtype])],
              dict(keepdims=keepdims), opset=18)
    return m, {"x": x}, [y], [(det, det / 4)]


def make_case(rng, kind, **kw):
    f = {"ln": make_layernorm, "skipln": make_skipln, "softmax": make_softmax, "act": make_act, "topk": make_topk,
         "cumsum": make_cumsum, "reduce": make_reduce}[kind]
    return f(rng, **kw)


def cases():
    for dt in (np.float32, np.float16):
        dn = np.dtype(dt).name
        for op in ("LayerNormalization", "RMSNormalization", "SimplifiedLayerNormalization"):
            for shape, axis in (((2, 7, 64), -1), ((2, 7, 4096), -1), ((3, 5, 17), -1), ((2, 3, 8, 16), -2),
                                ((2, 3, 8, 16), 1), ((1, 1, 1), -1), ((4, 4000), 1)):
                for off in (0.0, 30.0):
                    yield f"ln-{op}-{shape}-ax{axis}-{dn}-off{off}", dict(kind="ln", op=op, shape=shape, axis=axis, dtype=dt, offset=off)
        for simp in (False, True):
            for (B, S, H) in ((1, 1, 64), (2, 7, 768), (3, 5, 33), (1, 3, 4096), (2, 1, 5120)):
                for bias in (False, True):
                    for bc in (False, True):
                        for outs in (1, 4):
                            nm = f"skipln-simp{int(simp)}-{B}x{S}x{H}-bias{int(bias)}-bc{int(bc)}-o{outs}-{dn}"
                            yield nm, dict(kind="skipln", B=B, S=S, H=H, dtype=dt, bias=bias, skip_bcast=bc,
                                           simplified=simp, outputs=outs)
            yield f"skipln-simp{int(simp)}-nobeta-{dn}", dict(kind="skipln", B=2, S=3, H=64, dtype=dt, beta=False, simplified=simp)
            yield f"skipln-simp{int(simp)}-offset-{dn}", dict(kind="skipln", B=2, S=3, H=256, dtype=dt, simplified=simp, offset=20.0)
        for op in ("Softmax", "LogSoftmax"):
            for shape, axis in (((2, 3, 17), -1), ((2, 3, 17), 1), ((2, 3, 17), 0), ((4, 4096), -1), ((1, 1), -1),
                                ((3, 2, 9, 1000), 2), ((5, 65), -1), ((8, 16, 128), -1)):
                for opset in (11, 13):
                    for masked in (False, True):
                        yield (f"sm-{op}-{shape}-ax{axis}-op{opset}-mask{int(masked)}-{dn}",
                               dict(kind="softmax", op=op, shape=shape, axis=axis, dtype=dt, opset=opset, masked=masked))
            yield f"sm-{op}-large-{dn}", dict(kind="softmax", op=op, shape=(4, 300), axis=-1, dtype=dt, scale=60.0)
        for op in ("Gelu", "GeluOnnx", "GeluOnnxTanh", "FastGelu", "BiasGelu", "QuickGelu"):
            for bias in ((False, True) if op in ("FastGelu", "BiasGelu") else (False,)):
                if op == "BiasGelu" and not bias:
                    continue
                for shape in ((4, 33, 129), (1, 7), (2, 1, 4096)):
                    yield f"act-{op}-b{int(bias)}-{shape}-{dn}", dict(kind="act", op=op, shape=shape, dtype=dt, bias=bias)
        for shape, axis in (((3, 50), 1), ((3, 50), 0), ((2, 1000, 3), 1), ((1, 70000), 1), ((4, 7, 9), 2)):
            for k in (1, 5, shape[axis]):
                for largest in (0, 1):
                    for ties in (False, True):
                        yield (f"topk-{shape}-ax{axis}-k{k}-L{largest}-ties{int(ties)}-{dn}",
                               dict(kind="topk", shape=shape, axis=axis, k=k, largest=largest, ties=ties, dtype=dt))
            yield f"topk-{shape}-ax{axis}-unsorted-{dn}", dict(kind="topk", shape=shape, axis=axis, k=3, sorted_=0, dtype=dt)
        for shape, axis in (((3, 50), 1), ((3, 50), 0), ((2, 1000, 3), 1), ((1, 70000), 1), ((7,), 0)):
            for ex in (0, 1):
                for rv in (0, 1):
                    yield f"cumsum-{shape}-ax{axis}-ex{ex}-rv{rv}-{dn}", dict(kind="cumsum", shape=shape, axis=axis, exclusive=ex, reverse=rv, dtype=dt)
        for op in ("ReduceSum", "ReduceMean", "ReduceMax", "ReduceMin", "ReduceSumSquare", "ReduceL2", "ReduceLogSumExp"):
            for shape, axes in (((4, 4096), (1,)), ((4, 4096), (0,)), ((2, 3, 5, 7), (1, 3)), ((2, 3, 5, 7), (0, 1, 2, 3)),
                                ((64, 64, 8), (0, 1)), ((1, 100000), (1,))):
                for kd in (0, 1):
                    yield f"red-{op}-{shape}-{axes}-kd{kd}-{dn}", dict(kind="reduce", op=op, shape=shape, axes=axes, keepdims=kd, dtype=dt)
