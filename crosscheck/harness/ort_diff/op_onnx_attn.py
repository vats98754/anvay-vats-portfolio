"""ONNX Attention (opset 23/24) on ORT CPU vs the official onnx.reference implementation evaluated in float64.
Bound: same per-row attention bound as op_attn.attend (computed from the fp64 probabilities), plus the
reference's own fp64 error (negligible)."""
import numpy as np
from onnx import TensorProto, helper
from onnx.reference import ReferenceEvaluator
from core import U, gamma

u = U["fp32"]; u16 = U["fp16"]


def _model(et, shapes, attrs, opset, n_out=1, inputs=("Q", "K", "V"), mask_type=None):
    ins = []
    for nm in inputs:
        t = mask_type if nm == "attn_mask" else et
        ins.append(helper.make_tensor_value_info(nm, t, list(shapes[nm])) if nm else None)
    names = [nm for nm in inputs]
    outs = ["Y", "present_key", "present_value"][:n_out]
    node = helper.make_node("Attention", names, outs, **attrs)
    g = helper.make_graph([node], "g", [i for i in ins if i is not None], [helper.make_tensor_value_info(o, et, None) for o in outs])
    return helper.make_model(g, opset_imports=[helper.make_opsetid("", opset)], ir_version=10)


def make_case(rng, B=2, Hq=4, Hkv=2, S=5, L=7, P=0, D=16, causal=0, softcap=0.0, mask=None, scale=None,
              dtype=np.float32, layout4d=True, opset=23):
    Q = rng.standard_normal((B, Hq, S, D)); K = rng.standard_normal((B, Hkv, L, D)); V = rng.standard_normal((B, Hkv, L, D))
    feeds = {"Q": Q, "K": K, "V": V}
    inputs = ["Q", "K", "V"]
    T = L + P
    mt = None
    if mask is not None or P:
        inputs.append("attn_mask" if mask is not None else "")
        if mask == "bool":
            feeds["attn_mask"] = rng.random((S, T)) > 0.3; feeds["attn_mask"][:, 0] = True; mt = TensorProto.BOOL
        elif mask == "float":
            feeds["attn_mask"] = rng.standard_normal((B, 1, S, T)) * 2; mt = None
        elif mask == "bool4d":
            feeds["attn_mask"] = rng.random((B, Hq, S, T)) > 0.3; feeds["attn_mask"][..., 0] = True; mt = TensorProto.BOOL
    if P:
        inputs += ["past_key", "past_value"]
        feeds["past_key"] = rng.standard_normal((B, Hkv, P, D)); feeds["past_value"] = rng.standard_normal((B, Hkv, P, D))
    attrs = {}
    if causal:
        attrs["is_causal"] = 1
    if softcap:
        attrs["softcap"] = softcap
    if scale is not None:
        attrs["scale"] = scale
    if not layout4d:
        attrs.update(q_num_heads=Hq, kv_num_heads=Hkv)
        for nm, n in (("Q", Hq), ("K", Hkv), ("V", Hkv)):
            x = feeds[nm]; feeds[nm] = x.transpose(0, 2, 1, 3).reshape(x.shape[0], x.shape[2], n * D)
    n_out = 3 if P else 1
    shapes = {k: v.shape for k, v in feeds.items()}
    # fp64 reference
    m64 = _model(TensorProto.DOUBLE, shapes, attrs, opset, n_out, inputs, mt if mt is not None else TensorProto.DOUBLE)
    f64 = {k: (v if v.dtype == bool else v.astype(np.float64)) for k, v in feeds.items()}
    # quantise inputs to the test dtype first so both sides see identical values
    f64 = {k: (v if v.dtype == bool else v.astype(dtype).astype(np.float64)) for k, v in f64.items()}
    refs = ReferenceEvaluator(m64).run(None, f64)
    et = TensorProto.FLOAT if dtype == np.float32 else TensorProto.FLOAT16
    m = _model(et, shapes, attrs, opset, n_out, inputs, mt if mt is not None else et)
    fe = {k: (v if v.dtype == bool else v.astype(dtype)) for k, v in f64.items()}
    # bound: |do| <= (2 max ds + 16u + g_T) sum p|v| + g_T sum p|v|, ds <= scale g_{D+2} |q||k| (+softcap/mask terms)
    uu = u16 if dtype == np.float16 else u
    sc = scale if scale is not None else 1 / np.sqrt(D)
    Qa = np.abs(f64["Q"]); Ka = np.abs(f64["K"]); Va = np.abs(f64["V"])
    if not layout4d:
        Qa = Qa.reshape(B, S, Hq, D).transpose(0, 2, 1, 3); Ka = Ka.reshape(B, L, Hkv, D).transpose(0, 2, 1, 3)
        Va = Va.reshape(B, L, Hkv, D).transpose(0, 2, 1, 3)
    if P:
        Ka = np.concatenate([np.abs(f64["past_key"]), Ka], 2); Va = np.concatenate([np.abs(f64["past_value"]), Va], 2)
    rep = Hq // Hkv
    Ka = np.repeat(Ka, rep, 1); Va = np.repeat(Va, rep, 1)
    ds = sc * gamma(D + 2, uu) * (Qa @ Ka.transpose(0, 1, 3, 2))
    dsmax = ds.max(-1, keepdims=True) + 16 * uu * 30
    pv = Va.max(2, keepdims=True)  # sum_j p_j |v_j| <= max_j |v_j|
    det = (2 * dsmax + 16 * u + gamma(T + 2, uu) * 2) * pv
    det = np.broadcast_to(det, (B, Hq, S, D))
    if dtype == np.float16:
        det = det + 2 * u16 * np.abs(refs[0] if layout4d else refs[0].reshape(B, S, Hq, D).transpose(0, 2, 1, 3)) + 2.0 ** -25
    if not layout4d:
        det = det.transpose(0, 2, 1, 3).reshape(B, S, Hq * D)
    bounds = [(det, det / 4)] + [(np.zeros_like(r), np.zeros_like(r)) for r in refs[1:]]
    return m.SerializeToString(), fe, refs, bounds


def cases():
    for dt in (np.float32, np.float16):
        dn = np.dtype(dt).name
        for opset in (23, 24):
            g = [("plain", {}), ("causal", dict(causal=1)), ("causal-sq", dict(causal=1, S=6, L=6)),
                 ("softcap", dict(softcap=3.0)), ("mbool", dict(mask="bool")), ("mfloat", dict(mask="float")),
                 ("mbool4d", dict(mask="bool4d")), ("past", dict(P=5, L=1, S=1)), ("past-causal", dict(P=5, L=3, S=3, causal=1)),
                 ("3d", dict(layout4d=False)), ("3d-causal", dict(layout4d=False, causal=1, S=4, L=4)),
                 ("mha", dict(Hq=3, Hkv=3)), ("mqa", dict(Hq=4, Hkv=1)), ("scale", dict(scale=0.7)),
                 ("long", dict(S=40, L=500, D=64, B=1)), ("decode-long", dict(S=1, L=1, P=700, D=64, B=1, Hq=2, Hkv=1))]
            for nm, kw in g:
                yield f"oattn{opset}-{nm}-{dn}", dict(dtype=dt, opset=opset, **kw)
