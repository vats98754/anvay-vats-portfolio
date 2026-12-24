"""Cast float32/float16 -> float8 (4 types, saturate 0/1) -> float32. Reference: ml_dtypes RNE conversion,
with ONNX saturate semantics (saturate=1: clip to +-max first; saturate=0: out-of-range after rounding ->
NaN (Inf for E5M2)). The result is exact: det = 0 (only bit-exact float8 values are acceptable)."""
import numpy as np
import ml_dtypes
from onnx import TensorProto, helper

F8 = {"e4m3fn": (TensorProto.FLOAT8E4M3FN, ml_dtypes.float8_e4m3fn),
      "e4m3fnuz": (TensorProto.FLOAT8E4M3FNUZ, ml_dtypes.float8_e4m3fnuz),
      "e5m2": (TensorProto.FLOAT8E5M2, ml_dtypes.float8_e5m2),
      "e5m2fnuz": (TensorProto.FLOAT8E5M2FNUZ, ml_dtypes.float8_e5m2fnuz)}


def values(rng, f8, n=20000):
    mx = float(ml_dtypes.finfo(f8).max)
    # all representable values, all midpoints, +-1 ulp(fp32) around midpoints, random, out of range
    allv = np.arange(256, dtype=np.uint8).view(f8).astype(np.float32)
    allv = np.unique(allv[np.isfinite(allv)])
    mids = ((allv[1:].astype(np.float64) + allv[:-1]) / 2).astype(np.float32)
    near = np.concatenate([np.nextafter(mids, np.float32(np.inf)), np.nextafter(mids, np.float32(-np.inf))])
    over = np.linspace(mx, 2.5 * mx, 400).astype(np.float32)
    rnd = (rng.standard_normal(n) * mx / 4).astype(np.float32)
    tiny = (rng.standard_normal(n) * float(ml_dtypes.finfo(f8).smallest_subnormal) * 4).astype(np.float32)
    v = np.concatenate([allv, mids, near, over, -over, rnd, tiny, [np.inf, -np.inf, np.nan, 0.0, -0.0]]).astype(np.float32)
    return v


def ref_cast(v, f8, saturate):
    mx = float(ml_dtypes.finfo(f8).max)
    v = v.astype(np.float32)
    if saturate:
        w = np.where(np.isnan(v), v, np.clip(v, -mx, mx))
        return w.astype(f8).astype(np.float64)
    return v.astype(f8).astype(np.float64)


def make_case(rng, f8name, saturate, src=np.float32):
    ot, f8 = F8[f8name]
    v = values(rng, f8).astype(src)
    ref = ref_cast(v.astype(np.float32), f8, saturate)
    st = TensorProto.FLOAT if src == np.float32 else TensorProto.FLOAT16
    nodes = [helper.make_node("Cast", ["x"], ["q"], to=ot, saturate=saturate),
             helper.make_node("Cast", ["q"], ["y"], to=TensorProto.FLOAT)]
    g = helper.make_graph(nodes, "g", [helper.make_tensor_value_info("x", st, [v.size])],
                          [helper.make_tensor_value_info("y", TensorProto.FLOAT, None)])
    m = helper.make_model(g, opset_imports=[helper.make_opsetid("", 21)], ir_version=10).SerializeToString()
    return m, {"x": v}, [ref], [(0.0, 0.0)]


def cases():
    for f in F8:
        for sat in (0, 1):
            for src in (np.float32, np.float16):
                yield f"cast-{f}-sat{sat}-{np.dtype(src).name}", dict(f8name=f, saturate=sat, src=src)
