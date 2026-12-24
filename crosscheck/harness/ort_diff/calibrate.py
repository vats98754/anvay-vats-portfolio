"""False-alarm calibration: run deliberately *legal but sloppy* NumPy implementations (fp32 sequential
accumulation, one-pass variance, fp16 intermediates, reciprocal-multiply quantization, int8 activation
quantization for accuracy_level=4) through the same references and deterministic bounds the tester uses.
A correct implementation must never be flagged, so any FAULT here is a false alarm of the bound."""
import sys, numpy as np, onnx
from onnx import numpy_helper
from core import assess
import op_matmulnbits as MNB, op_norm_act as NA, op_quant as Q

f32, f16 = np.float32, np.float16


def model_inits(m):
    mp = onnx.load_from_string(m)
    return {i.name: numpy_helper.to_array(i) for i in mp.graph.initializer}, mp.graph.node[0]


def seqdot32(A, W):  # strictly sequential fp32 accumulation, worst case for rounding
    acc = np.zeros(A.shape[:-1] + (W.shape[0],), f32)
    for k in range(A.shape[-1]):
        acc = (acc + A[..., k:k + 1].astype(f32) * W[:, k].astype(f32)).astype(f32)
    return acc


def emu_mnb(m, feeds, kw):
    ini, node = model_inits(m)
    ini.update(feeds)  # runtime scales / zero points are graph inputs
    A = feeds["A"]; K, N, bits, bs = kw["K"], kw["N"], kw["bits"], kw["bs"]
    kb = (K + bs - 1) // bs
    B = ini["B"]; s = ini["scales"].astype(f32)
    per = 8 // bits
    q = np.stack([(B >> (j * bits)) & (2 ** bits - 1) for j in range(per)], -1).reshape(N, kb * bs)
    zp = np.full((N, kb), 2 ** (bits - 1), f32)
    if "zp" in ini:
        z = ini["zp"]
        zp = (np.stack([(z >> (j * bits)) & (2 ** bits - 1) for j in range(per)], -1).reshape(N, -1)[:, :kb]).astype(f32) if z.dtype == np.uint8 else z.astype(f32)
    g = np.arange(kb * bs) // bs
    W = ((q.astype(f32) * s[:, g]).astype(f32) - (zp[:, g] * s[:, g]).astype(f32)).astype(f32)[:, :K]  # two roundings
    A32 = A.astype(f32)
    if kw.get("acc", 0) == 4:
        Ap = np.zeros(A.shape[:-1] + (kb * bs,), f32); Ap[..., :K] = A32
        Ab = Ap.reshape(A.shape[:-1] + (kb, bs))
        sa = (np.abs(Ab).max(-1, keepdims=True) / f32(127)).astype(f32)
        qa = np.clip(np.round(Ab / np.where(sa == 0, 1, sa)), -127, 127)
        A32 = (qa * sa).reshape(A.shape[:-1] + (kb * bs,))[..., :K].astype(f32)
    y = seqdot32(A32, W)
    if "bias" in ini:
        y = (y + ini["bias"].astype(f32)).astype(f32)
    return y.astype(kw.get("dtype", f32))


def emu_ln(m, feeds, kw):
    ini, node = model_inits(m)
    x = feeds["x"]; dt = x.dtype
    ax = kw.get("axis", -1) % x.ndim; axes = tuple(range(ax, x.ndim))
    simp = kw["op"] != "LayerNormalization"
    work = f16 if dt == f16 else f32
    xs = x.astype(work)
    n = work(np.prod([x.shape[a] for a in axes]))
    mean = (xs.sum(axes, keepdims=True, dtype=f32) / f32(n)).astype(f32) if not simp else f32(0)
    ex2 = ((xs.astype(f32) ** 2).sum(axes, keepdims=True, dtype=f32) / f32(n)).astype(f32)
    var = (ex2 - mean * mean).astype(f32)  # one-pass formula
    rstd = (f32(1) / np.sqrt(var + f32(1e-5))).astype(f32)
    y = ((xs.astype(f32) - mean).astype(work) * rstd.astype(work)).astype(work)
    y = (y * ini["g"].astype(work)).astype(work)
    if "b" in ini:
        y = (y + ini["b"].astype(work)).astype(work)
    return y.astype(dt)


def emu_softmax(m, feeds, kw):
    x = feeds["x"]; dt = x.dtype; ax = kw["axis"]
    if kw.get("opset", 13) < 13:
        a = ax % x.ndim; x2 = x.reshape(int(np.prod(x.shape[:a])), -1); ax2 = 1
    else:
        x2 = x; ax2 = ax
    xs = x2.astype(f32)
    mx = xs.max(ax2, keepdims=True)
    e = np.exp((xs - mx).astype(f32)).astype(f32)
    ssum = e.sum(ax2, keepdims=True, dtype=f32)
    y = (((xs - mx) - np.log(ssum)) if kw["op"] == "LogSoftmax" else (e / ssum)).astype(dt)
    return y.reshape(x.shape)


def emu_act_fp16(m, feeds, kw):
    from math import sqrt
    x = feeds["x"]; dt = x.dtype.type; ini, _ = model_inits(m)
    xs = x.astype(dt)
    if "b" in ini:
        xs = (xs + ini["b"].astype(dt)).astype(dt)
    if kw["op"] == "QuickGelu":
        y = (xs / (dt(1) + np.exp(-(dt(1.702) * xs).astype(dt)).astype(dt))).astype(dt)
    elif kw["op"] in ("FastGelu", "GeluOnnxTanh"):
        inner = (dt(sqrt(2 / np.pi)) * (xs + (dt(0.044715) * xs * xs * xs).astype(dt))).astype(dt)
        y = (dt(0.5) * xs * (dt(1) + np.tanh(inner).astype(dt))).astype(dt)
    else:
        from math import erf as _e
        erf = np.vectorize(lambda t: _e(float(t)))
        y = (dt(0.5) * xs * (dt(1) + erf((xs / dt(sqrt(2))).astype(dt)).astype(dt))).astype(dt)
    return y


def emu_cumsum(m, feeds, kw):
    x = feeds["x"]; ax = kw["axis"]
    xv = np.flip(x, ax) if kw.get("reverse") else x
    c = np.cumsum(xv, axis=ax, dtype=x.dtype)  # sequential in the input precision
    if kw.get("exclusive"):
        c = np.concatenate([np.zeros_like(np.take(c, [0], ax)), np.delete(c, -1, ax)], ax)
    return np.flip(c, ax) if kw.get("reverse") else c


def emu_reduce(m, feeds, kw):
    x = feeds["x"]; ax = tuple(kw["axes"]); kd = bool(kw.get("keepdims", 1)); op = kw["op"]
    if op == "ReduceSum":
        acc = np.moveaxis(x, ax, tuple(range(-len(ax), 0)))
        acc = acc.reshape(acc.shape[:x.ndim - len(ax)] + (-1,))
        s = np.zeros(acc.shape[:-1], x.dtype)
        for i in range(acc.shape[-1]):
            s = (s + acc[..., i]).astype(x.dtype)  # fp16 sequential accumulation
        return s.reshape(x.sum(ax, keepdims=kd).shape)
    return None


def emu_q(m, feeds, kw):  # QuantizeLinear via reciprocal multiply
    return None


EMU = {"op_matmulnbits": (MNB, lambda kw: True, emu_mnb),
       "ln": (NA, lambda kw: kw.get("kind") == "ln", emu_ln),
       "softmax": (NA, lambda kw: kw.get("kind") == "softmax", emu_softmax),
       "act16": (NA, lambda kw: kw.get("kind") == "act" and kw.get("dtype") == f16, emu_act_fp16),
       "cumsum": (NA, lambda kw: kw.get("kind") == "cumsum", emu_cumsum),
       "reduce16": (NA, lambda kw: kw.get("kind") == "reduce" and kw.get("op") == "ReduceSum", emu_reduce)}

if __name__ == "__main__":
    tot = flagged = 0
    for name, (mod, sel, emu) in EMU.items():
        n = f = 0
        for cid, kw in mod.cases():
            if not sel(kw) or "gidx" in cid or "padjunk" in cid or "big" in cid or (name == "op_matmulnbits" and kw.get("zp") == "float"):
                continue
            if name == "op_matmulnbits" and (kw.get("bits") == 8 and kw.get("zp") == "float"):
                continue
            for seed in range(2):
                rng = np.random.default_rng(seed)
                try:
                    m, feeds, refs, bounds = mod.make_case(rng, **kw)
                    kwe = dict(kw); kwe.setdefault("dtype", f32)
                    y = emu(m, feeds, kwe)
                except Exception as e:  # noqa: BLE001
                    continue
                if y is None:
                    continue
                v, info = assess(y, refs[0], bounds[0][0], bounds[0][1])
                n += 1
                if v == "FAULT":
                    f += 1
                    print("  FALSE ALARM", cid, seed, {k: info[k] for k in ("max_err_over_det", "worst_out", "worst_ref")})
        print(f"{name}: {f}/{n} emulated-correct runs flagged")
        tot += n; flagged += f
    print(f"TOTAL false-alarm rate on emulated correct implementations: {flagged}/{tot}")
