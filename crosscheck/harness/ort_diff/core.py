"""Core of the ORT differential tester: build one-node ONNX graphs, run them under
several session settings, compare with a float64 reference and an honest bound.

Verdicts (per case, per setting):
  ok       error <= probabilistic bound
  suspect  probabilistic < error <= deterministic bound   (never reported)
  FAULT    error > deterministic bound (a correct implementation cannot exceed it)
  XSET     settings disagree with each other by more than 2x the deterministic bound
  ERROR    ORT raised (recorded, not a silent fault)
"""
import os, sys, json, traceback
import numpy as np
import onnx
from onnx import helper, TensorProto, numpy_helper
import onnxruntime as ort
ort.set_default_logger_severity(4)

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from tol import U, gamma  # noqa: E402

NP2ONNX = {
    np.dtype(np.float32): TensorProto.FLOAT, np.dtype(np.float16): TensorProto.FLOAT16,
    np.dtype(np.float64): TensorProto.DOUBLE, np.dtype(np.int8): TensorProto.INT8,
    np.dtype(np.uint8): TensorProto.UINT8, np.dtype(np.int32): TensorProto.INT32,
    np.dtype(np.int64): TensorProto.INT64, np.dtype(np.int16): TensorProto.INT16,
    np.dtype(np.uint16): TensorProto.UINT16, np.dtype(bool): TensorProto.BOOL,
}

# (name, graph_optimization_level, intra_op_threads, disable_prepacking)
SETTINGS = [
    ("all-4t", ort.GraphOptimizationLevel.ORT_ENABLE_ALL, 4, False),
    ("none-1t", ort.GraphOptimizationLevel.ORT_DISABLE_ALL, 1, False),
    ("all-1t-noprepack", ort.GraphOptimizationLevel.ORT_ENABLE_ALL, 1, True),
]


class In:
    """A node input. value=None means omitted optional input ('')."""
    def __init__(self, name, value, init=False, onnx_type=None, shape=None):
        self.name, self.value, self.init = name, value, init
        self.onnx_type, self.shape = onnx_type, shape


def tensor_proto(name, arr, onnx_type=None):
    if onnx_type is not None and onnx_type not in NP2ONNX.values():
        # raw packed types (int4/uint4/float8): arr is already the raw byte/element payload
        t = helper.make_tensor(name, onnx_type, list(arr.shape), arr.flatten().tolist())
        return t
    return numpy_helper.from_array(arr, name)


def build(op, inputs, outputs, attrs=None, domain="", opset=21, extra_nodes=None):
    """outputs: list of (name, onnx_elem_type)."""
    inits, ginputs, names = [], [], []
    for x in inputs:
        if x is None or x.value is None:
            names.append(""); continue
        names.append(x.name)
        if x.init:
            inits.append(tensor_proto(x.name, x.value, x.onnx_type))
        else:
            et = x.onnx_type if x.onnx_type is not None else NP2ONNX[x.value.dtype]
            shp = list(x.shape if x.shape is not None else x.value.shape)
            ginputs.append(helper.make_tensor_value_info(x.name, et, shp))
    node = helper.make_node(op, names, [o[0] for o in outputs], domain=domain or None, **(attrs or {}))
    gout = [helper.make_tensor_value_info(n, t, None) for n, t in outputs]
    g = helper.make_graph([node] + (extra_nodes or []), "g", ginputs, gout, inits)
    ops = [helper.make_opsetid("", opset)]
    if domain:
        ops.append(helper.make_opsetid(domain, 1))
    m = helper.make_model(g, opset_imports=ops, ir_version=10)
    return m.SerializeToString()


def feeds_of(inputs):
    return {x.name: x.value for x in inputs if x is not None and x.value is not None and not x.init}


def run(model_bytes, feeds, setting):
    _, lvl, nt, noprepack = setting
    so = ort.SessionOptions()
    so.graph_optimization_level = lvl
    so.intra_op_num_threads = nt
    so.inter_op_num_threads = 1
    so.log_severity_level = 3
    if noprepack:
        so.add_session_config_entry("session.disable_prepacking", "1")
    s = ort.InferenceSession(model_bytes, so, providers=["CPUExecutionProvider"])
    return s.run(None, feeds)


def assess(out, ref, det, prob):
    """out: ORT output, ref: fp64 reference, det/prob: elementwise bound arrays (broadcastable)."""
    out64 = np.asarray(out).astype(np.float64)
    ref = np.asarray(ref, dtype=np.float64)
    if out64.shape != ref.shape:
        return "FAULT", {"why": f"shape {out64.shape} vs ref {ref.shape}"}
    det = np.broadcast_to(np.asarray(det, dtype=np.float64), ref.shape)
    prob = np.broadcast_to(np.asarray(prob, dtype=np.float64), ref.shape)
    dontcare = np.isinf(det)  # unspecified elements (e.g. padding rows) are marked with det=inf
    nan_mismatch = (np.isnan(out64) != np.isnan(ref)) & ~dontcare
    err = np.abs(out64 - ref)
    err = np.where(dontcare, 0.0, err)
    err = np.where(np.isnan(out64) & np.isnan(ref), 0.0, err)
    err = np.where(np.isinf(out64) & np.isinf(ref) & (np.sign(out64) == np.sign(ref)), 0.0, err)
    ratio_det = err / np.maximum(det, 1e-300)
    worst = int(np.nanargmax(np.where(np.isnan(ratio_det), np.inf, ratio_det))) if err.size else 0
    info = {"max_err": float(np.nanmax(err)) if err.size else 0.0,
            "max_err_over_det": float(ratio_det.flat[worst]) if err.size else 0.0,
            "n_over_det": int(np.sum((err > det) | nan_mismatch)),
            "n": int(err.size),
            "worst_idx": [int(i) for i in np.unravel_index(worst, ref.shape)] if err.size else [],
            "worst_out": float(out64.flat[worst]) if err.size else 0.0,
            "worst_ref": float(ref.flat[worst]) if err.size else 0.0,
            "worst_det": float(det.flat[worst]) if err.size else 0.0}
    if np.any(err > det) or np.any(nan_mismatch):
        return "FAULT", info
    if np.any(err > prob):
        return "suspect", info
    return "ok", info


def check(case_id, model_bytes, feeds, refs, bounds, settings=SETTINGS, out_idx=None):
    """refs: list of fp64 arrays (one per checked output); bounds: list of (det, prob).
    Returns a result dict with per-setting verdicts and cross-setting check."""
    res = {"case": case_id, "settings": {}}
    outs_by_setting = {}
    for st in settings:
        try:
            outs = run(model_bytes, feeds, st)
        except Exception as e:  # noqa: BLE001
            res["settings"][st[0]] = {"verdict": "ERROR", "error": str(e).splitlines()[0][:300]}
            continue
        outs_by_setting[st[0]] = outs
        per = []
        for i, (r, bd) in enumerate(zip(refs, bounds)):
            if r is None:
                continue
            d, p = bd
            v, info = assess(outs[i], r, d, p)
            per.append({"out": i, "verdict": v, **info})
        order = {"ok": 0, "suspect": 1, "FAULT": 2}
        worstv = max((x["verdict"] for x in per), key=lambda v: order[v]) if per else "ok"
        res["settings"][st[0]] = {"verdict": worstv, "outputs": per}
    # cross-setting: identical results expected up to 2*det
    names = list(outs_by_setting)
    xs = []
    for a in names[1:]:
        for i, (r, bd) in enumerate(zip(refs, bounds)):
            if r is None:
                d = 0.0  # unchecked output: still compare across settings, exactly
            else:
                d = bd[0]
            o0 = np.asarray(outs_by_setting[names[0]][i], dtype=np.float64)
            o1 = np.asarray(outs_by_setting[a][i], dtype=np.float64)
            if o0.shape != o1.shape:
                xs.append({"vs": a, "out": i, "why": "shape"}); continue
            dd = np.abs(o0 - o1)
            dd = np.where(np.isnan(o0) & np.isnan(o1), 0, dd)
            lim = 2 * np.broadcast_to(d, dd.shape)
            dc = np.isinf(lim)
            dd = np.where(dc, 0, dd)
            if np.any(dd > lim) or np.any((np.isnan(o0) != np.isnan(o1)) & ~dc):
                xs.append({"vs": a, "out": i, "max_diff": float(np.nanmax(dd))})
    res["xset"] = xs
    vs = [s["verdict"] for s in res["settings"].values()]
    if "FAULT" in vs:
        res["verdict"] = "FAULT"
    elif xs:
        res["verdict"] = "XSET"
    elif vs and all(v == "ERROR" for v in vs):
        res["verdict"] = "ERROR"
    elif "ERROR" in vs:
        res["verdict"] = "PARTIAL_ERROR"
    elif "suspect" in vs:
        res["verdict"] = "suspect"
    else:
        res["verdict"] = "ok"
    return res


def dot_det(absprod, K, u=U["fp32"], extra=0.0):
    """Deterministic bound for a length-K dot product in precision u, plus final rounding."""
    return gamma(K + 1, u) * absprod + extra


def dot_prob(absprod, K, u=U["fp32"], lam=6.0, extra=0.0):
    return lam * np.sqrt(K + 1) * u * absprod + extra


def build_nodes(nodes, inputs, outputs, opset=21, ms=False):
    """General builder: nodes = list of NodeProto; inputs = list of In; outputs = [(name, type)]."""
    inits, ginputs = [], []
    for x in inputs:
        if x is None or x.value is None:
            continue
        if x.init:
            inits.append(tensor_proto(x.name, x.value, x.onnx_type))
        else:
            et = x.onnx_type if x.onnx_type is not None else NP2ONNX[x.value.dtype]
            ginputs.append(helper.make_tensor_value_info(x.name, et, list(x.value.shape)))
    gout = [helper.make_tensor_value_info(n, t, None) for n, t in outputs]
    g = helper.make_graph(nodes, "g", ginputs, gout, inits)
    ops = [helper.make_opsetid("", opset)]
    if ms:
        ops.append(helper.make_opsetid("com.microsoft", 1))
    return helper.make_model(g, opset_imports=ops, ir_version=10).SerializeToString()


def round_half_even(v):
    return np.round(v)  # numpy rounds half to even


def int_round_det(v, rel=8 * 2.0 ** -24, abs_=0.0):
    """Bound for an integer result round(v) when v itself is only known to relative error `rel`
    (fp32 scale division / multiplication by reciprocal etc.). 0.5 => must match exactly;
    1.5 => an off-by-one at a near-tie is legal."""
    lo = np.round(v - np.abs(v) * rel - abs_)
    hi = np.round(v + np.abs(v) * rel + abs_)
    return np.where(lo == hi, 0.5, 1.5)
