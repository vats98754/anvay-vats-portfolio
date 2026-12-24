"""Hadamard-hinted mul_mat (FWHT path) and large-K / large-N mul_mat shapes."""
import itertools


def CONFIGS():
    out = []
    for n, N, nth, s1, lay in itertools.product([1, 2, 4, 8, 16, 32, 64, 128, 256, 2048], [1, 5, 33], [1, 4],
                                                ["F32", "F16"], ["contig", "perm"]):
        out.append(("suite_mm.run_hadamard", dict(n=n, N=N, nth=nth, src1=s1, layout=lay, b23=(2, 1) if lay == "perm" else (1, 1))))
    for t in ["Q4_0", "Q8_0", "Q4_K", "Q5_K", "Q6_K", "Q2_K", "Q3_K", "IQ4_XS", "IQ2_XXS", "IQ3_S", "IQ1_M", "MXFP4", "F16", "BF16"]:
        bs = 256 if t not in ("Q4_0", "Q8_0", "MXFP4", "F16", "BF16") else 32
        out.append(("suite_mm.run_mm", dict(t=t, K=bs * 56 if bs == 256 else 14336, M=40, N=12, nth=4)))
        out.append(("suite_mm.run_mm", dict(t=t, K=bs * 17, M=130, N=200, nth=4)))
        out.append(("suite_mm.run_mm", dict(t=t, K=bs * 9, M=257, N=8, nth=3)))
    for t in ["F32", "F16", "BF16", "Q4_0", "Q8_0", "Q4_K", "Q6_K", "IQ4_NL", "IQ2_XS", "MXFP4", "TQ2_0"]:
        bs = 256 if t in ("Q4_K", "Q6_K", "IQ2_XS", "TQ2_0") else 32
        for xt, (M, N, nth) in itertools.product(["F16", "BF16"], [(7, 1, 1), (17, 9, 3), (33, 70, 4)]):
            out.append(("suite_mm.run_mm", dict(t=t, K=bs * 3, M=M, N=N, nth=nth, xtype=xt)))
    return out
