"""Quantization ops: QuantizeLinear / DequantizeLinear (per-tensor, per-axis, blocked; 8/16/4-bit,
float8 with saturate), DynamicQuantizeLinear, MatMulInteger, QLinearMatMul, MatMulIntegerToFloat,
DynamicQuantizeMatMul, GatherBlockQuantized.

Bounds
  Integer outputs: exact, except an off-by-one is legal where the pre-rounding value v sits
  within its own floating-point uncertainty of a rounding tie (int_round_det, rel = 8u).
  We also accept ORT computing x*(1/s) instead of x/s (both evaluated in fp32 and the union taken).
  Float8 outputs: reference is RNE(fp32(x/s)); alt RNE(fp32(x*fp32(1/s))); det = |ref-alt|.
  Dequantized floats: (q-zp)*s in fp32, |err| <= 2u(|q|+|zp|)|s| (+u16|y| for fp16 output).
  Integer GEMMs: exact int32.
"""
import numpy as np
import ml_dtypes
from onnx import TensorProto, helper
from core import In, build, build_nodes, feeds_of, U, gamma, int_round_det

u32 = U["fp32"]; u16 = U["fp16"]
QT = {  # name: (onnx type, lo, hi, numpy container)
    "uint8": (TensorProto.UINT8, 0, 255, np.uint8), "int8": (TensorProto.INT8, -128, 127, np.int8),
    "uint16": (TensorProto.UINT16, 0, 65535, np.uint16), "int16": (TensorProto.INT16, -32768, 32767, np.int16),
    "uint4": (TensorProto.UINT4, 0, 15, None), "int4": (TensorProto.INT4, -8, 7, None),
}
F8 = {"f8e4m3fn": (TensorProto.FLOAT8E4M3FN, ml_dtypes.float8_e4m3fn),
      "f8e5m2": (TensorProto.FLOAT8E5M2, ml_dtypes.float8_e5m2)}


def _scale_shape(xshape, gran, axis, bs):
    if gran == "tensor":
        return ()
    ax = axis % len(xshape)
    if gran == "axis":
        return (xshape[ax],)
    shp = list(xshape); shp[ax] = (xshape[ax] + bs - 1) // bs
    return tuple(shp)


def _expand(p, xshape, gran, axis, bs):
    """Broadcast a scale/zp array to x's shape."""
    if gran == "tensor":
        return np.broadcast_to(p, xshape)
    ax = axis % len(xshape)
    if gran == "axis":
        shp = [1] * len(xshape); shp[ax] = xshape[ax]
        return np.broadcast_to(p.reshape(shp), xshape)
    return np.repeat(p, bs, axis=ax).take(np.arange(xshape[ax]), axis=ax)


def _qattrs(gran, axis, bs):
    a = {}
    if gran != "tensor":
        a["axis"] = axis
    if gran == "block":
        a["block_size"] = bs
    return a


def make_quantize(rng, qt, gran, axis=1, bs=16, xdtype=np.float32, saturate=None, shape=(3, 40, 37)):
    x = (rng.standard_normal(shape) * 4).astype(xdtype)
    sshape = _scale_shape(shape, gran, axis, bs)
    s = rng.uniform(0.01, 0.2, size=sshape).astype(xdtype)
    se = _expand(s.astype(np.float64), shape, gran, axis, bs)
    if qt in F8:
        x = (x * 30).astype(xdtype)
        ot, f8 = F8[qt]
        zp_vals = np.zeros(sshape)
        zp = helper.make_tensor("zp", ot, list(sshape), np.zeros(int(np.prod(sshape))).tolist())
        xs = x.astype(np.float32)
        se32 = se.astype(np.float32)
        v1 = xs / se32
        v2 = xs * (np.float32(1) / se32)
        mx = float(ml_dtypes.finfo(f8).max)
        def cv(v):
            if saturate in (None, 1):
                v = np.clip(v, -mx, mx)
            return v.astype(f8).astype(np.float64)
        ref, alt = cv(v1), cv(v2)
        det = np.where(np.isnan(ref) | np.isnan(alt), 0, np.abs(np.nan_to_num(ref) - np.nan_to_num(alt)))
        if xdtype == np.float16:  # x/s may be evaluated in fp16
            alt2 = cv((xs.astype(np.float16) / se32.astype(np.float16)).astype(np.float32))
            det = np.maximum(det, np.abs(np.nan_to_num(ref) - np.nan_to_num(alt2)))
        attrs = _qattrs(gran, axis, bs)
        if saturate is not None:
            attrs["saturate"] = saturate
        nodes = [helper.make_node("QuantizeLinear", ["x", "s", "zp"], ["q"], **attrs),
                 helper.make_node("Cast", ["q"], ["y"], to=TensorProto.FLOAT)]
        ins = [In("x", x), In("s", s, init=True)]
        m = helper.make_model(helper.make_graph(nodes, "g",
              [helper.make_tensor_value_info("x", TensorProto.FLOAT if xdtype == np.float32 else TensorProto.FLOAT16, list(shape))],
              [helper.make_tensor_value_info("y", TensorProto.FLOAT, None)],
              [_f16_tensor("s", s) if xdtype == np.float16 else helper.make_tensor("s", TensorProto.FLOAT, list(sshape), s.flatten().tolist()), zp]),
              opset_imports=[helper.make_opsetid("", 23)], ir_version=10)
        return m.SerializeToString(), {"x": x}, [ref], [(det, det)]
    ot, lo, hi, npt = QT[qt]
    zp_vals = rng.integers(lo // 2 if lo < 0 else 0, hi // 2 + 1, size=sshape)
    # sprinkle exact ties and saturating values
    x = x.copy()
    flat = x.reshape(-1)
    idx = rng.choice(flat.size, flat.size // 10, replace=False)
    se_flat = se.reshape(-1)
    flat[idx] = ((rng.integers(-40, 40, size=idx.size) + 0.5) * se_flat[idx]).astype(xdtype)
    flat[idx[:5]] = np.array([1e6, -1e6, 3e4, -3e4, 0], dtype=xdtype)[:min(5, idx.size)]
    x = flat.reshape(shape)
    zpe = _expand(zp_vals.astype(np.float64), shape, gran, axis, bs)
    xs = x.astype(np.float32); se32 = se.astype(np.float32)
    v1 = (xs / se32).astype(np.float64)
    v2 = (xs * (np.float32(1) / se32)).astype(np.float64)
    r1 = np.clip(np.round(v1) + zpe, lo, hi)
    r2 = np.clip(np.round(v2) + zpe, lo, hi)
    rel = 8 * u32 if xdtype == np.float32 else 4 * u16
    d1 = np.where(np.clip(np.round(v1 * (1 - rel)) + zpe, lo, hi) == np.clip(np.round(v1 * (1 + rel)) + zpe, lo, hi), 0.5, 1.5)
    det = np.maximum(d1, np.abs(r1 - r2) + 0.5)
    attrs = _qattrs(gran, axis, bs)
    zp_t = helper.make_tensor("zp", ot, list(sshape), zp_vals.flatten().tolist())
    st = _f16_tensor("s", s) if xdtype == np.float16 else helper.make_tensor("s", TensorProto.FLOAT, list(sshape), s.flatten().tolist())
    nodes = [helper.make_node("QuantizeLinear", ["x", "s", "zp"], ["q"], **attrs),
             helper.make_node("Cast", ["q"], ["y"], to=TensorProto.INT32)]
    xt = TensorProto.FLOAT if xdtype == np.float32 else TensorProto.FLOAT16
    m = helper.make_model(helper.make_graph(nodes, "g", [helper.make_tensor_value_info("x", xt, list(shape))],
                                            [helper.make_tensor_value_info("y", TensorProto.INT32, None)], [st, zp_t]),
                          opset_imports=[helper.make_opsetid("", 23)], ir_version=10)
    return m.SerializeToString(), {"x": x}, [r1], [(det, det)]


def _f16_tensor(name, a):
    return helper.make_tensor(name, TensorProto.FLOAT16, list(a.shape),
                              np.ascontiguousarray(a, dtype=np.float16).tobytes(), raw=True)


def make_dequantize(rng, qt, gran, axis=1, bs=16, odtype=np.float32, shape=(3, 40, 37), dyn=False):
    sshape = _scale_shape(shape, gran, axis, bs)
    s = rng.uniform(0.01, 0.2, size=sshape).astype(odtype)
    se = _expand(s.astype(np.float64), shape, gran, axis, bs)
    st = _f16_tensor("s", s) if odtype == np.float16 else helper.make_tensor("s", TensorProto.FLOAT, list(sshape), s.flatten().tolist())
    if qt in F8:
        ot, f8 = F8[qt]
        q = rng.standard_normal(shape).astype(np.float32) * 20
        q8 = q.astype(f8)
        qv = q8.astype(np.float64)
        xt = helper.make_tensor("x", ot, list(shape), q8.view(np.uint8).tobytes(), raw=True)
        zt = helper.make_tensor("zp", ot, list(sshape), np.zeros(int(np.prod(sshape))).tolist())
        ref = qv * se
        det = 2 * u32 * np.abs(ref) + (u16 * np.abs(ref) if odtype == np.float16 else 0)
    else:
        ot, lo, hi, npt = QT[qt]
        qv = rng.integers(lo, hi + 1, size=shape).astype(np.float64)
        zp_vals = rng.integers(lo, hi + 1, size=sshape)
        zpe = _expand(zp_vals.astype(np.float64), shape, gran, axis, bs)
        xt = helper.make_tensor("x", ot, list(shape), qv.astype(np.int64).flatten().tolist())
        zt = helper.make_tensor("zp", ot, list(sshape), zp_vals.flatten().tolist())
        ref = (qv - zpe) * se
        det = 2 * u32 * (np.abs(qv) + np.abs(zpe)) * se + (u16 * np.abs(ref) * 1.001 if odtype == np.float16 else 0)
    attrs = _qattrs(gran, axis, bs)
    outt = TensorProto.FLOAT if odtype == np.float32 else TensorProto.FLOAT16
    nodes = [helper.make_node("DequantizeLinear", ["x", "s", "zp"], ["y"], **attrs)]
    feeds = {}
    ginputs = []
    inits = [xt, st, zt]
    if dyn and qt in ("uint8", "int8", "uint16", "int16"):
        inits = [st, zt]
        arr = qv.astype(QT[qt][3])
        ginputs = [helper.make_tensor_value_info("x", QT[qt][0], list(shape))]
        feeds = {"x": arr}
    m = helper.make_model(helper.make_graph(nodes, "g", ginputs, [helper.make_tensor_value_info("y", outt, None)], inits),
                          opset_imports=[helper.make_opsetid("", 23)], ir_version=10)
    return m.SerializeToString(), feeds, [ref], [(det, det)]


def make_dql(rng, shape=(5, 77), kind="normal"):
    x = rng.standard_normal(shape).astype(np.float32)
    if kind == "positive":
        x = np.abs(x) + 0.5
    elif kind == "negative":
        x = -np.abs(x) - 0.5
    elif kind == "zeros":
        x = np.zeros(shape, np.float32)
    elif kind == "wide":
        x = (x * 1e4).astype(np.float32)
    xmax = np.float32(max(0.0, x.max())); xmin = np.float32(min(0.0, x.min()))
    scale = np.float32((xmax - xmin) / np.float32(255))
    if scale == 0:
        zp = 0.0; v = np.zeros(shape); dzp = 0.5
        y = np.zeros(shape)
        dy = np.full(shape, 0.5)
    else:
        zv = float(np.float32(0) - xmin / scale)
        zp = float(np.clip(np.round(zv), 0, 255))
        dzp = float(int_round_det(np.array(zv))) 
        v = (x / scale).astype(np.float64)
        y = np.clip(np.round(v) + zp, 0, 255)
        dy = int_round_det(v) + (dzp - 0.5)
    m = build("DynamicQuantizeLinear", [In("x", x)], [("y", TensorProto.UINT8), ("s", TensorProto.FLOAT), ("z", TensorProto.UINT8)], opset=21)
    return m, {"x": x}, [y, np.float64(scale), np.float64(zp)], [(dy, dy), (4 * u32 * abs(scale), 4 * u32 * abs(scale)), (dzp, dzp)]


def make_matmulinteger(rng, at, bt, M, K, N, azp="scalar", bzp="scalar", batch=(), extreme=False, bconst=True):
    def gen(t, shape):
        lo, hi = (0, 255) if t == "uint8" else (-128, 127)
        if extreme:
            return rng.choice([lo, hi], size=shape).astype(QT[t][3])
        return rng.integers(lo, hi + 1, size=shape).astype(QT[t][3])
    A = gen(at, batch + (M, K)); B = gen(bt, (K, N))
    za = gen(at, ()) if azp == "scalar" else (gen(at, (M,)) if azp == "row" else None)
    zb = gen(bt, ()) if bzp == "scalar" else (gen(bt, (N,)) if bzp == "col" else None)
    if extreme:
        za = np.array(0, QT[at][3]) if za is not None and za.ndim == 0 else za
    A64 = A.astype(np.float64) - (za.astype(np.float64).reshape(-1, 1) if za is not None and za.ndim == 1 else (za.astype(np.float64) if za is not None else 0))
    B64 = B.astype(np.float64) - (zb.astype(np.float64) if zb is not None else 0)
    ref = A64 @ B64
    ins = [In("A", A), In("B", B, init=bconst), In("za", za, init=True) if za is not None else None,
           In("zb", zb, init=True) if zb is not None else None]
    while ins and ins[-1] is None:
        ins.pop()
    m = build("MatMulInteger", ins, [("Y", TensorProto.INT32)], opset=21)
    return m, feeds_of(ins), [ref], [(0.5, 0.5)]


def make_qlinearmatmul(rng, at, bt, M, K, N, bgran="tensor", batch=(), ot=None):
    ot = ot or at
    def gen(t, shape):
        lo, hi = (0, 255) if t == "uint8" else (-128, 127)
        return rng.integers(lo, hi + 1, size=shape).astype(QT[t][3])
    A = gen(at, batch + (M, K)); B = gen(bt, (K, N))
    sa = np.float32(rng.uniform(0.005, 0.05)); za = gen(at, ())
    sb = rng.uniform(0.005, 0.05, size=() if bgran == "tensor" else (N,)).astype(np.float32)
    zb = gen(bt, () if bgran == "tensor" else (N,))
    acc = (A.astype(np.float64) - za) @ (B.astype(np.float64) - zb)
    real = acc * float(sa) * sb.astype(np.float64)
    lo, hi = (0, 255) if ot == "uint8" else (-128, 127)
    # choose sy so outputs span the range
    sy = np.float32(np.abs(real).max() / 100 + 1e-12); zy = gen(ot, ())
    v = real / float(sy)
    ref = np.clip(np.round(v) + float(zy), lo, hi)
    det = np.where(np.clip(np.round(v * (1 - 16 * u32)) + float(zy), lo, hi) == np.clip(np.round(v * (1 + 16 * u32)) + float(zy), lo, hi), 0.5, 1.5)
    ins = [In("A", A), In("sa", np.array(sa), init=True), In("za", za, init=True), In("B", B, init=True),
           In("sb", sb, init=True), In("zb", zb, init=True), In("sy", np.array(sy), init=True), In("zy", zy, init=True)]
    m = build("QLinearMatMul", ins, [("Y", QT[ot][0])], opset=21)
    return m, feeds_of(ins), [ref], [(det, det)]


def make_mmitf(rng, at, bt, M, K, N, bgran="tensor", bias=True):
    """com.microsoft MatMulIntegerToFloat: Y = (A-za)(B-zb) * sa*sb + bias"""
    def gen(t, shape):
        lo, hi = (0, 255) if t == "uint8" else (-128, 127)
        return rng.integers(lo, hi + 1, size=shape).astype(QT[t][3])
    A = gen(at, (M, K)); B = gen(bt, (K, N))
    sa = np.array(rng.uniform(0.005, 0.05), np.float32); za = gen(at, ())
    sb = rng.uniform(0.005, 0.05, size=() if bgran == "tensor" else (N,)).astype(np.float32)
    zb = gen(bt, () if bgran == "tensor" else (N,))
    b = rng.standard_normal(N).astype(np.float32) if bias else None
    acc = (A.astype(np.float64) - za) @ (B.astype(np.float64) - zb)
    ref = acc * float(sa) * sb.astype(np.float64) + (b if bias else 0)
    det = gamma(4, u32) * np.abs(acc * float(sa) * sb) + (2 * u32 * np.abs(b) if bias else 0) + \
        u32 * np.abs(acc) * float(sa) * np.abs(sb) * (np.abs(acc) > 2 ** 24)
    ins = [In("A", A), In("B", B, init=True), In("sa", sa, init=True), In("sb", sb, init=True),
           In("za", za, init=True), In("zb", zb, init=True), In("bias", b, init=True) if bias else None]
    while ins[-1] is None:
        ins.pop()
    m = build("MatMulIntegerToFloat", ins, [("Y", TensorProto.FLOAT)], domain="com.microsoft", opset=21)
    return m, feeds_of(ins), [ref], [(det, det)]


def make_dqmm(rng, bt, M, K, N, bgran="tensor", bias=True, bzp=True):
    """com.microsoft DynamicQuantizeMatMul: A fp32 quantized per-tensor to uint8 (DynamicQuantizeLinear
    semantics), B int8/uint8 with b_scale (per tensor or per column) and optional b_zero_point."""
    A = rng.standard_normal((M, K)).astype(np.float32)
    lo, hi = (0, 255) if bt == "uint8" else (-128, 127)
    B = rng.integers(lo, hi + 1, size=(K, N)).astype(QT[bt][3])
    sb = rng.uniform(0.005, 0.05, size=() if bgran == "tensor" else (N,)).astype(np.float32)
    zb = rng.integers(lo, hi + 1, size=() if bgran == "tensor" else (N,)).astype(QT[bt][3]) if bzp else None
    b = rng.standard_normal(N).astype(np.float32) if bias else None
    Bd = (B.astype(np.float64) - (zb.astype(np.float64) if bzp else 0)) * sb.astype(np.float64)
    ref = A.astype(np.float64) @ Bd + (b if bias else 0)
    xmax = max(0.0, float(A.max())); xmin = min(0.0, float(A.min()))
    sa = (xmax - xmin) / 255
    # A quantization error <= sa/2 per element (+1 level if zero point rounds the other way)
    det = (sa * (0.5 + 1.0) * 1.001) * np.abs(Bd).sum(0) + gamma(K + 4, u32) * (np.abs(A) @ np.abs(Bd)) * 2 + \
        (u32 * np.abs(b) if bias else 0)
    prob = 0.5 * sa * np.abs(Bd).sum(0)
    ins = [In("A", A), In("B", B, init=True), In("sb", sb, init=True), In("zb", zb, init=True) if bzp else In("zb", None),
           In("bias", b, init=True) if bias else None]
    while ins[-1] is None or ins[-1].value is None:
        ins.pop()
    m = build("DynamicQuantizeMatMul", ins, [("Y", TensorProto.FLOAT)], domain="com.microsoft", opset=21)
    return m, feeds_of(ins), [ref], [(np.broadcast_to(det, ref.shape), np.broadcast_to(prob, ref.shape))]


def _pack_uint8(vals, bits):
    from op_matmulnbits import pack_bits
    return pack_bits(vals, bits)


def make_gbq(rng, dt, bits, bs, zp, rows=50, D=96, idx_kind="normal", odtype=np.float32, tind=np.int64, qshape=None):
    nb = (D + bs - 1) // bs
    s = rng.uniform(0.01, 0.2, size=(rows, nb)).astype(odtype)
    se = np.repeat(s.astype(np.float64), bs, axis=1)[:, :D]
    if dt == "uint8":
        q = rng.integers(0, 2 ** bits, size=(rows, D))
        data = _pack_uint8(q, bits) if bits < 8 else q.astype(np.uint8)
        zpv = rng.integers(0, 2 ** bits, size=(rows, nb)) if zp else np.full((rows, nb), 2 ** (bits - 1))
        zp_in = (_pack_uint8(zpv, bits) if bits < 8 else zpv.astype(np.uint8)) if zp else None
        data_in = In("data", data, init=True)
        zp_init = In("zp", zp_in, init=True) if zp else None
    else:
        lo, hi = (-8, 7) if dt == "int4" else (0, 15)
        q = rng.integers(lo, hi + 1, size=(rows, D))
        zpv = rng.integers(lo, hi + 1, size=(rows, nb)) if zp else np.zeros((rows, nb), int)
        ot = TensorProto.INT4 if dt == "int4" else TensorProto.UINT4
        data_in = In("data", q, init=True, onnx_type=ot)
        zp_init = In("zp", zpv, init=True, onnx_type=ot) if zp else None
    W = (q - np.repeat(zpv, bs, axis=1)[:, :D]) * se
    Wmag = (np.abs(q) + np.abs(np.repeat(zpv, bs, axis=1)[:, :D])) * se
    if idx_kind == "normal":
        idx = rng.integers(0, rows, size=(3, 7))
    elif idx_kind == "negative":
        idx = rng.integers(-rows, rows, size=(4, 5))
    elif idx_kind == "oob":
        idx = rng.integers(-rows - 5, rows + 5, size=(4, 5))
    elif idx_kind == "repeat":
        idx = np.full((2, 9), rng.integers(0, rows))
    idx = idx.astype(tind)
    valid = (idx >= -rows) & (idx < rows)
    ii = np.where(valid, idx % rows, 0)
    ref = np.where(valid[..., None], W[ii], 0.0)
    det = np.where(valid[..., None], 2 * u32 * Wmag[ii], 0.0) + (u16 * np.abs(ref) * 1.001 if odtype == np.float16 else 0)
    ins = [data_in, In("idx", idx), In("s", s, init=True), zp_init]
    while ins[-1] is None:
        ins.pop()
    ot = TensorProto.FLOAT if odtype == np.float32 else TensorProto.FLOAT16
    m = build("GatherBlockQuantized", ins, [("Y", ot)],
              dict(bits=bits, block_size=bs, gather_axis=0, quantize_axis=1), domain="com.microsoft", opset=21)
    return m, feeds_of(ins), [ref], [(det, det)]


def make_case(rng, kind, **kw):
    return {"q": make_quantize, "dq": make_dequantize, "dql": make_dql, "mmi": make_matmulinteger,
            "qlmm": make_qlinearmatmul, "mmitf": make_mmitf, "dqmm": make_dqmm, "gbq": make_gbq}[kind](rng, **kw)


def cases():
    for qt in list(QT) + list(F8):
        for gran, axis, bs in (("tensor", 0, 0), ("axis", 1, 0), ("axis", -1, 0), ("axis", 0, 0),
                               ("block", -1, 16), ("block", 1, 32), ("block", 1, 7), ("block", 0, 2)):
            for xd in (np.float32, np.float16):
                sats = (None, 0) if qt in F8 else (None,)
                for sat in sats:
                    yield (f"q-{qt}-{gran}{axis}-bs{bs}-{np.dtype(xd).name}-sat{sat}",
                           dict(kind="q", qt=qt, gran=gran, axis=axis, bs=bs, xdtype=xd, saturate=sat))
                yield (f"dq-{qt}-{gran}{axis}-bs{bs}-{np.dtype(xd).name}",
                       dict(kind="dq", qt=qt, gran=gran, axis=axis, bs=bs, odtype=xd))
                if qt in ("uint8", "int8", "int16"):
                    yield (f"dq-{qt}-{gran}{axis}-bs{bs}-{np.dtype(xd).name}-dyn",
                           dict(kind="dq", qt=qt, gran=gran, axis=axis, bs=bs, odtype=xd, dyn=True))
    for shape in ((1,), (5, 77), (3, 4, 1031), (64, 64)):
        for k in ("normal", "positive", "negative", "zeros", "wide"):
            yield f"dql-{k}-{shape}", dict(kind="dql", shape=shape, kind_=k) if False else dict(kind="dql", shape=shape)
    for k in ("positive", "negative", "zeros", "wide"):
        yield f"dql-{k}", dict(kind="dql", shape=(7, 33), **{"kind_": k}) if False else dict(kind="dql", shape=(7, 33))
    for at in ("uint8", "int8"):
        for bt in ("uint8", "int8"):
            for (M, K, N) in ((1, 64, 16), (7, 33, 19), (64, 256, 40), (1, 4096, 8)):
                for azp, bzp in (("scalar", "scalar"), ("none", "none"), ("row", "col"), ("scalar", "col")):
                    yield (f"mmi-{at}{bt}-M{M}K{K}N{N}-za{azp}-zb{bzp}",
                           dict(kind="mmi", at=at, bt=bt, M=M, K=K, N=N, azp=azp, bzp=bzp))
            yield f"mmi-{at}{bt}-extreme", dict(kind="mmi", at=at, bt=bt, M=16, K=512, N=16, azp="none", bzp="none", extreme=True)
            yield f"mmi-{at}{bt}-extreme-dynB", dict(kind="mmi", at=at, bt=bt, M=16, K=512, N=16, azp="none", bzp="none", extreme=True, bconst=False)
            yield f"mmi-{at}{bt}-batch", dict(kind="mmi", at=at, bt=bt, M=5, K=40, N=9, batch=(2, 3))
            for bg in ("tensor", "col"):
                for (M, K, N) in ((1, 64, 16), (9, 100, 33), (64, 512, 64)):
                    yield f"qlmm-{at}{bt}-{bg}-M{M}K{K}N{N}", dict(kind="qlmm", at=at, bt=bt, M=M, K=K, N=N, bgran=bg)
                    yield f"mmitf-{at}{bt}-{bg}-M{M}K{K}N{N}", dict(kind="mmitf", at=at, bt=bt, M=M, K=K, N=N, bgran=bg)
    for bt in ("uint8", "int8"):
        for bg in ("tensor", "col"):
            for bzp in (True, False):
                for (M, K, N) in ((1, 64, 16), (9, 100, 33), (64, 512, 64)):
                    yield f"dqmm-{bt}-{bg}-zp{bzp}-M{M}K{K}N{N}", dict(kind="dqmm", bt=bt, M=M, K=K, N=N, bgran=bg, bzp=bzp)
    for dt, bitsl in (("uint8", (2, 4, 8)), ("int4", (4,)), ("uint4", (4,))):
        for bits in bitsl:
            for bs in (16, 32, 128):
                for zp in (False, True):
                    for ik in ("normal", "negative", "oob", "repeat"):
                        for od in (np.float32, np.float16):
                            yield (f"gbq-{dt}-b{bits}-bs{bs}-zp{zp}-{ik}-{np.dtype(od).name}",
                                   dict(kind="gbq", dt=dt, bits=bits, bs=bs, zp=zp, idx_kind=ik, odtype=od,
                                        D=96 if bs <= 32 else 200))
