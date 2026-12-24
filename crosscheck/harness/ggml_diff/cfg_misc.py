"""Configs for norms, rope, rows/copies, activations, sorting, scans, pad/concat, ssm_conv."""
import itertools
import refq


def CONFIGS():
    out = []
    S = "suite_misc."
    for kind, ne0, lay, nth in itertools.product(["rms_norm", "norm", "l2_norm"], [1, 7, 16, 33, 64, 257, 4096],
                                                 ["contig", "perm12", "rowpad"], [1, 3]):
        out.append((S + "run_norm", dict(kind=kind, ne0=ne0, layout=lay, nth=nth)))
    out.append((S + "run_norm", dict(kind="norm", ne0=512, offset=100.0)))
    out.append((S + "run_norm", dict(kind="rms_norm", ne0=512, offset=100.0, eps=0.0)))
    for ne0, gr, nth in itertools.product([8, 33], [1, 2, 3], [1, 4]):
        out.append((S + "run_norm", dict(kind="group_norm", ne0=ne0, ne1=5, ne2=6, ne3=2, groups=gr, nth=nth)))
    for fm, lay, nth in itertools.product(["row", "full", "bcast2"], ["contig", "perm12", "rowpad"], [1, 3]):
        out.append((S + "run_norm", dict(kind="rms_norm", ne0=64, ne1=5, ne2=3, ne3=2, fuse_mul=fm, layout=lay, nth=nth)))
    # rope
    base = dict(ne0=64, n_head=3, n_tok=5)
    for mode, nd, ff, ext, fs, nth, lay in itertools.product([0, 2], [64, 32], [False, True], [0.0, 1.0], [1.0, 0.25],
                                                             [1, 3], ["contig", "perm12"]):
        out.append((S + "run_rope", dict(base, mode=mode, n_dims=nd, ff=ff, ext_factor=ext, freq_scale=fs, nth=nth,
                                         layout=lay, attn_factor=0.9)))
    for mode, nth in itertools.product([0, 2], [1, 2]):
        out.append((S + "run_rope", dict(ne0=128, n_head=2, n_tok=3, mode=mode, n_dims=64, nth=nth, freq_base=1e6, pos_max=200000)))
        out.append((S + "run_rope", dict(ne0=80, n_head=2, n_tok=3, mode=mode, n_dims=40, n_offs=16, nth=nth)))
        out.append((S + "run_rope", dict(ne0=64, n_head=4, n_tok=6, mode=mode, dtype="F16", nth=nth)))
        out.append((S + "run_rope", dict(ne0=64, n_head=4, n_tok=6, ne3=2, mode=mode, nth=nth)))
    for mode, sec, nth in [(8, [8, 12, 12, 0], 1), (8, [16, 8, 8, 0], 3), (40, [8, 12, 12, 0], 1), (40, [11, 11, 10, 0], 2),
                           (24, [8, 8, 8, 8], 1), (24, [16, 16, 0, 0], 3)]:
        nd = 64 if mode != 24 else 32
        out.append((S + "run_rope", dict(ne0=64, n_head=3, n_tok=4, mode=mode, n_dims=nd, sections=sec, nth=nth)))
        out.append((S + "run_rope", dict(ne0=64, n_head=3, n_tok=4, mode=mode, n_dims=nd, sections=sec, nth=nth,
                                         ext_factor=1.0, freq_scale=0.5)))
    # get_rows / set_rows / cpy
    for t in refq.FTYPES + refq.QTYPES:
        bs = refq.blck(t)
        for mult, nb2, nth in [(1, 1, 1), (3, 2, 3)]:
            ne0 = bs * mult if bs > 1 else 40 * mult
            out.append((S + "run_get_rows", dict(t=t, ne0=ne0, nb2=nb2, nth=nth)))
            out.append((S + "run_set_rows", dict(t=t, ne0=ne0, nb2=nb2, nth=nth)))
            out.append((S + "run_cpy", dict(src_t="F32", dst_t=t, ne0=ne0, nth=nth)))
        out.append((S + "run_set_rows", dict(t=t, ne0=bs * 2 if bs > 1 else 64, nb2=2, nth=2, idx64=True)))
        out.append((S + "run_cpy", dict(src_t="F32", dst_t=t, ne0=bs * 2 if bs > 1 else 64, nth=2, layout="perm12")))
        out.append((S + "run_cpy", dict(src_t="F32", dst_t=t, ne0=bs * 2 if bs > 1 else 64, nth=2, layout="rowpad")))
    for dt, lay in itertools.product(["F32", "F16", "BF16"], ["contig", "perm12"]):
        out.append((S + "run_cpy", dict(src_t="F16", dst_t=dt, ne0=48, nth=2, layout=lay)))
    # activations
    for kind, ne0, nth in itertools.product(["silu", "gelu", "gelu_erf", "gelu_quick", "sigmoid", "tanh", "exp", "softplus",
                                             "swiglu", "geglu", "swiglu_split"], [1, 7, 16, 67, 1024], [1, 3]):
        out.append((S + "run_unary", dict(kind=kind, ne0=ne0, nth=nth)))
    for kind in ["silu", "gelu", "tanh", "exp"]:
        out.append((S + "run_unary", dict(kind=kind, ne0=40, layout="perm12", nth=2)))
        out.append((S + "run_unary", dict(kind=kind, ne0=40, layout="rowpad", nth=2)))
    out.append((S + "run_unary", dict(kind="silu", ne0=64, scale=40.0)))
    out.append((S + "run_unary", dict(kind="gelu", ne0=64, scale=15.0)))
    # sort / top_k / cumsum / reductions
    for ne0, nth in itertools.product([1, 2, 7, 16, 100, 1025, 5000], [1, 3]):
        out.append((S + "run_argsort", dict(ne0=ne0, order=0, nth=nth)))
        out.append((S + "run_argsort", dict(ne0=ne0, order=1, nth=nth)))
        for k in sorted({1, min(ne0, 4), min(ne0, 40), ne0}):
            out.append((S + "run_argsort", dict(ne0=ne0, k=k, nth=nth)))
        out.append((S + "run_cumsum", dict(ne0=ne0, nth=nth)))
        out.append((S + "run_cumsum", dict(ne0=ne0, nth=nth, layout="perm12")))
        out.append((S + "run_sum_rows", dict(kind="sum_rows", ne0=ne0, nth=nth)))
        out.append((S + "run_sum_rows", dict(kind="mean", ne0=ne0, nth=nth, layout="rowpad")))
    out.append((S + "run_argsort", dict(ne0=300, ties=True, k=30)))
    # pad / concat
    for ne0, lay, nth in itertools.product([1, 5, 32], ["contig", "perm12", "rowpad"], [1, 3]):
        out.append((S + "run_pad", dict(ne0=ne0, layout=lay, nth=nth)))
        for d in range(3):
            out.append((S + "run_concat", dict(ne0=ne0, dim=d, layout=lay, nth=nth)))
    # ssm_conv
    for dc, di, nt, ns, nth in [(4, 24, 5, 2, 1), (4, 64, 1, 1, 3), (3, 17, 9, 3, 2), (2, 8, 33, 1, 4)]:
        out.append((S + "run_ssm_conv", dict(d_conv=dc, d_inner=di, n_t=nt, n_s=ns, nth=nth)))
    for kw in [dict(), dict(mamba1=True), dict(mamba1=True, d_state=13, nth=3), dict(K=3, n_t=6, nth=2, n_group=2),
               dict(d_state=128, head_dim=16, n_head=8, n_group=2, K=4, n_t=7, nth=4), dict(d_state=37, n_t=1, n_s=3, nth=2),
               dict(d_state=64, head_dim=64, n_head=2, n_t=33, n_s=1, nth=1)]:
        out.append((S + "run_ssm_scan", kw))
    return out
