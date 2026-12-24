"""Configs for soft_max_ext and flash_attn_ext."""
import itertools


def CONFIGS():
    out = []
    # soft_max_ext
    for ne0, ne1 in [(1, 1), (7, 3), (16, 4), (33, 5), (64, 2), (127, 3), (1000, 2)]:
        for mask, f16 in [(None, True), ("random", True), ("random", False), ("causal", True), ("allinf_rows", True)]:
            for mb, sk in [(0.0, False), (8.0, False), (0.0, True), (8.0, True)]:
                if mask is None and mb > 0:
                    continue  # ALiBi requires a mask (GGML_ASSERT)
                out.append(("suite_attn.run_softmax", dict(ne0=ne0, ne1=ne1, ne2=6, ne3=2, nth=1 + (ne0 + ne1) % 4,
                                                           scale=0.37, max_bias=mb, mask=mask, mask_f16=f16, sinks=sk)))
    out.append(("suite_attn.run_softmax", dict(ne0=50, ne1=4, ne2=6, ne3=2, mask="random", mask_bcast=(3, 2), max_bias=8.0)))
    out.append(("suite_attn.run_softmax", dict(ne0=50, ne1=4, ne2=5, ne3=1, mask="random", max_bias=4.0, sinks=True)))
    out.append(("suite_attn.run_softmax", dict(ne0=300, ne1=4, ne2=2, ne3=1, xscale=60.0)))
    # flash_attn_ext: paths = one_chunk (N < 64 or use_ref), tiled (N >= 64), split-KV (N == 1, nkv >= 512)
    shapes = [(64, 64), (128, 128), (40, 40), (80, 80), (96, 96), (256, 256), (192, 128), (576, 512), (72, 72), (112, 112)]
    for (DK, DV), (N, nkv) in itertools.product(shapes, [(1, 7), (3, 33), (1, 600), (66, 100), (64, 64), (130, 70)]):
        out.append(("suite_attn.run_fa", dict(DK=DK, DV=DV, N=N, nkv=nkv, nh=4, nh_kv=2, nth=1 + (DK + N) % 4)))
    kvt = [("F16", "F16"), ("F32", "F32"), ("BF16", "BF16"), ("Q8_0", "Q8_0"), ("Q4_0", "Q4_0"), ("Q4_1", "Q4_1"),
           ("Q5_0", "Q5_0"), ("Q5_1", "Q5_1"), ("IQ4_NL", "IQ4_NL"), ("Q8_0", "F16"), ("F16", "Q4_0"), ("F16", "F32")]
    for (kt, vt), (N, nkv), nth in itertools.product(kvt, [(1, 33), (5, 70), (70, 100), (1, 520)], (1, 4)):
        out.append(("suite_attn.run_fa", dict(DK=64, DV=64, N=N, nkv=nkv, nh=4, nh_kv=2, ktype=kt, vtype=vt, nth=nth)))
    feats = [dict(mask=None), dict(mask="random"), dict(mask="allinf_rows"), dict(max_bias=8.0, mask="random"),
             dict(softcap=20.0, qscale=8.0), dict(softcap=50.0, mask="causal"), dict(sinks=True),
             dict(sinks=True, mask="allinf_rows"), dict(sinks=True, max_bias=8.0, mask="random")]
    for f, (N, nkv), (nh, nhkv), nth in itertools.product(
            feats, [(1, 40), (7, 40), (65, 129), (1, 700), (64, 1)], [(8, 8), (8, 2), (6, 1), (5, 5)], (1, 3)):
        out.append(("suite_attn.run_fa", dict(DK=64, DV=64, N=N, nkv=nkv, nh=nh, nh_kv=nhkv, nth=nth, **f)))
    for N, nkv, e3 in [(3, 30, 2), (70, 90, 2), (1, 600, 3), (64, 64, 2)]:
        out.append(("suite_attn.run_fa", dict(DK=64, DV=64, N=N, nkv=nkv, nh=4, nh_kv=2, ne3=e3, nth=4)))
        out.append(("suite_attn.run_fa", dict(DK=64, DV=64, N=N, nkv=nkv, nh=4, nh_kv=2, ne3=e3, nth=2, kv_rows=True)))
        out.append(("suite_attn.run_fa", dict(DK=64, DV=64, N=N, nkv=nkv, nh=4, nh_kv=2, ne3=e3, nth=2, use_ref=True)))
    for N, nkv, e3, nth, extra in [(3, 30, 1, 1, {}), (3, 30, 2, 3, {}), (70, 90, 2, 4, {}), (64, 64, 1, 2, {}),
                                   (1, 600, 1, 4, {}), (5, 40, 2, 2, dict(max_bias=8.0)), (70, 80, 1, 3, dict(max_bias=8.0)),
                                   (5, 40, 2, 2, dict(kv_rows=True)), (66, 70, 2, 2, dict(kv_rows=True)),
                                   (5, 40, 1, 1, dict(sinks=True, softcap=30.0)), (66, 70, 1, 3, dict(use_ref=True))]:
        out.append(("suite_attn.run_fa", dict(DK=64, DV=64, N=N, nkv=nkv, nh=4, nh_kv=2, ne3=e3, nth=nth, mask="random",
                                              bias=True, **extra)))
    return out
