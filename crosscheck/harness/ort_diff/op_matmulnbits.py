"""MatMulNBits (com.microsoft) generator, fp64 reference and bound.

Reference (docs/ContribOperators.md): W[n,k] = (q[n,k] - zp[n, g(k)]) * s[n, g(k)],
g(k) = k // block_size (or g_idx[k]); Y = A @ W^T + bias.

Bound. Let w~_k = s*(|q|+|zp|) (worst-case magnitude of any way of forming the
dequantized weight: (q-zp)*s exact-int-then-round, or q*s - zp*s with two roundings).
  fp32 path:  |err| <= gamma_{K+3}(u32) * sum_k |a_k| w~_k + u32|bias|
              (K-term dot product, +1 dequant rounding, +1 bias add, +1 final)
  accuracy_level=4 (A quantized to int8 per block of block_size, symmetric,
  sa = amax_blk/127, |a - sa*round(a/sa)| <= sa/2):
              + sum_blk (sa_blk/2)(1+2^-7) * sum_{k in blk} |w_k|
              (the 2^-7 slack covers sa being stored rounded / reciprocal-multiplied)
  fp16 T1:    inputs are exactly representable fp16; ORT converts to fp32 on x86.
              We add the fp16 output rounding u16*|y| and an fp16 dequantized-weight
              rounding u16*sum|a||w| (in case W is materialised in fp16), and when
              accuracy_level=4 the same A-quantization term.
"""
import numpy as np
from onnx import TensorProto
from core import In, build, feeds_of, check, U, gamma


def pack_bits(vals, bits):
    """vals: (..., L) ints in [0, 2^bits). Pack along last axis, LSB first."""
    per = 8 // bits
    L = vals.shape[-1]
    nbytes = (L * bits + 7) // 8
    padded = np.zeros(vals.shape[:-1] + (nbytes * per,), dtype=np.uint32)
    padded[..., :L] = vals
    padded = padded.reshape(vals.shape[:-1] + (nbytes, per))
    out = np.zeros(vals.shape[:-1] + (nbytes,), dtype=np.uint32)
    for j in range(per):
        out |= padded[..., j] << (j * bits)
    return out.astype(np.uint8)


def make_case(rng, M, N, K, bits, bs, zp="none", g_idx=None, bias=False, acc=0, dtype=np.float32,
              const=True, pad="zero", batch=()):
    kb = (K + bs - 1) // bs
    Kp = kb * bs
    q = rng.integers(0, 2 ** bits, size=(N, Kp))
    if pad == "zero":
        q[:, K:] = 0
    s = (rng.uniform(0.5, 2.0, size=(N, kb)) * rng.choice([-1, 1], size=(N, kb)) / 2 ** bits).astype(dtype)
    zpv = None
    if zp == "uint8":
        zpv = rng.integers(0, 2 ** bits, size=(N, kb))
        zp_in = pack_bits(zpv, bits)
    elif zp == "float":
        zpv = rng.uniform(0, 2 ** bits - 1, size=(N, kb)).astype(dtype).astype(np.float64)
        zp_in = zpv.astype(dtype)
    else:
        zp_in = None
    zfull = zpv if zpv is not None else np.full((N, kb), 2 ** (bits - 1))
    if g_idx is None:
        gk = np.arange(Kp) // bs
    elif g_idx == "trivial":
        gk = np.arange(Kp) // bs
    elif g_idx == "shuffled":  # act-order GPTQ: each group still has bs members, order permuted
        gk = rng.permutation(np.arange(Kp) // bs)
    gk = gk.astype(np.int32)
    s64 = s.astype(np.float64)
    W = (q - zfull[:, gk]) * s64[:, gk]  # (N, Kp)
    Wmag = (np.abs(q) + np.abs(zfull[:, gk])) * np.abs(s64[:, gk])
    W, Wmag = W[:, :K], Wmag[:, :K]
    A = rng.standard_normal(batch + (M, K)).astype(dtype)
    A64 = A.astype(np.float64)
    b = rng.standard_normal(N).astype(dtype) if bias else None
    ref = A64 @ W.T + (b.astype(np.float64) if bias else 0)
    absp = np.abs(A64) @ Wmag.T
    absw = np.abs(A64) @ np.abs(W).T
    u = U["fp32"]
    det = gamma(K + 3, u) * absp + (u * np.abs(b.astype(np.float64)) if bias else 0)
    prob = 6 * np.sqrt(K + 3) * u * absp
    if acc == 4:
        # per-block A quantization term
        Ab = np.zeros(batch + (M, Kp)); Ab[..., :K] = np.abs(A64)
        sa = Ab.reshape(batch + (M, kb, bs)).max(-1) / 127.0  # (.., M, kb)
        Wb = np.zeros((N, Kp)); Wb[:, :K] = np.abs(W)
        wsum = Wb.reshape(N, kb, bs).sum(-1)  # (N, kb)
        qterm = (sa / 2 * (1 + 2 ** -7)) @ wsum.T
        det = det + qterm + gamma(K + 3, u) * qterm
        prob = prob + qterm
    if dtype == np.float16:
        uh = U["fp16"]
        det = det + uh * np.abs(ref) * 1.001 + uh * absw
        prob = prob + uh * np.abs(ref) + uh * absw
    B = q.reshape(N, kb, bs)
    Bp = pack_bits(B, bits)  # (N, kb, bs*bits/8)
    attrs = dict(K=K, N=N, bits=bits, block_size=bs)
    if acc:
        attrs["accuracy_level"] = acc
    cB = cS = cZ = cO = bool(const)
    if const == "dyn_scales":
        cS = False
    elif const == "dyn_zp":
        cZ = False
    elif const == "dyn_scales_zp":
        cS = cZ = False
    inputs = [In("A", A), In("B", Bp, init=cB), In("scales", s, init=cS),
              In("zp", zp_in, init=cZ) if zp_in is not None else None,
              In("g_idx", gk, init=cO) if g_idx else None,
              In("bias", b, init=cO) if bias else None]
    while inputs and inputs[-1] is None:
        inputs.pop()
    ot = TensorProto.FLOAT if dtype == np.float32 else TensorProto.FLOAT16
    model = build("MatMulNBits", inputs, [("Y", ot)], attrs, domain="com.microsoft")
    return model, feeds_of(inputs), [ref], [(det, prob)]


def cases():
    """Yield (case_id, kwargs) over the axes we care about."""
    for bits in (2, 4, 8):
        for bs in (16, 32, 64, 128, 256):
            for zp in ("none", "uint8", "float"):
                for acc in (0, 1, 4):
                    for (M, N, K) in ((1, 16, 4 * bs), (7, 33, 4 * bs + bs // 2 + 3), (65, 40, 2 * bs)):
                        yield f"mnb-b{bits}-bs{bs}-zp{zp}-acc{acc}-M{M}N{N}K{K}", dict(
                            M=M, N=N, K=K, bits=bits, bs=bs, zp=zp, acc=acc)
    # extra axes on a smaller grid
    for bits in (2, 4, 8):
        for bs in (16, 32, 128):
            for zp in ("none", "uint8", "float"):
                for acc in (0, 4):
                    base = dict(M=5, N=24, K=3 * bs + 5, bits=bits, bs=bs, zp=zp, acc=acc)
                    yield f"mnb-b{bits}-bs{bs}-zp{zp}-acc{acc}-bias", dict(base, bias=True)
                    yield f"mnb-b{bits}-bs{bs}-zp{zp}-acc{acc}-dyn", dict(base, const=False)
                    for c in ("dyn_scales", "dyn_zp", "dyn_scales_zp"):
                        for dt in (np.float32, np.float16):
                            yield f"mnb-b{bits}-bs{bs}-zp{zp}-acc{acc}-{c}-{np.dtype(dt).name}", dict(base, const=c, dtype=dt)
                    yield f"mnb-b{bits}-bs{bs}-zp{zp}-acc{acc}-gidx", dict(base, g_idx="trivial")
                    yield f"mnb-b{bits}-bs{bs}-zp{zp}-acc{acc}-gidxshuf", dict(base, K=3 * bs, g_idx="shuffled")
                    yield f"mnb-b{bits}-bs{bs}-zp{zp}-acc{acc}-fp16", dict(base, dtype=np.float16)
                    yield f"mnb-b{bits}-bs{bs}-zp{zp}-acc{acc}-padjunk", dict(base, pad="junk")
                    yield f"mnb-b{bits}-bs{bs}-zp{zp}-acc{acc}-batch", dict(base, batch=(2, 3))
    # LLM-sized shapes: decode (M=1) and prefill (M=128), K=4096-ish, N not a multiple of tiles
    for bits in (2, 4, 8):
        for bs in (32, 128):
            for zp in ("none", "uint8"):
                for acc in (0, 4):
                    for M in (1, 128):
                        for dt in (np.float32, np.float16):
                            yield (f"mnb-big-b{bits}-bs{bs}-zp{zp}-acc{acc}-M{M}-{np.dtype(dt).name}",
                                   dict(M=M, N=136, K=4096 + bs // 2, bits=bits, bs=bs, zp=zp, acc=acc, dtype=dt))
