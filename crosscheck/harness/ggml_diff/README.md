# ggml CPU differential tester (fp64 reference, hard error bounds)

Runs ggml ops on the CPU backend of llama.cpp and compares every output element with a
float64 NumPy reference. An element is a **FAULT** only if its error exceeds a bound that
no correct implementation can exceed; a FAULT must reproduce on several seeds.

Engine tested: llama.cpp master `aa23e88` (2026-12-24), CPU backend, Release, `GGML_NATIVE`
on an x86-64 Xeon with AVX-512 (VNNI, BF16, FP16) and AMX-INT8/BF16, OpenMP, 1-4 threads.
Paths reached: generic vec_dot, llamafile sgemm, the new "tiled" K-quant matmul
(`ggml-cpu/tiled`), CPU_REPACK and AMX extra buffer types, `use_ref`, RMS_NORM+MUL fusion,
the FWHT path of `GGML_HINT_SRC0_IS_HADAMARD`, flash-attention one-chunk / tiled / split-KV.

## Result

**0 faults** in 20,655 runs (14,898 compared, 5,757 not applicable: the extra buffer
type or op does not support that type/shape, checked with `ggml_backend_dev_supports_op`).
No crashes. Full table: `../../results/ggml_cpu_coverage.md`.

| check | result |
|---|---|
| runs (configs x seeds 0,1,2; Hadamard/large shapes x 2 seeds) | 20,655 |
| FAULT (hard bound exceeded) | 0 |
| mul_mat SUSPECT tier (exact activation simulation), max err/bound | 0.28 (all types and paths) |
| positive control: Q8_0 ragged row (#35414, known) | flagged, err/bound = 180 (K=40) and 3.6e7 (K=65) |
| false alarms with tolerance-violating inputs kept (`GGML_DIFF_STRICT=1`) | 57 / 4,764 = 1.2 % |
| false alarms with those inputs removed (default) | 0 / 20,655 |
| simulated correct implementation, max err/bound (16 types, 40 trials each) | 0.51 (< 1, as required) |

The 57 strict-mode alarms are all explained by inputs outside the tolerance model, not by
ggml: 54 soft_max rows with every logit masked and no sink (0/0; the CPU returns NaN, which
is the usual convention, while its flash-attention returns 0) and 3 silu outputs of
~7e-38 returned as -0.0 (fp32 underflow edge of the SIMD expf). The default mode marks a
fully masked row without a sink as undefined and adds a 1e-36 absolute floor to
exp-based activations.

## Tolerances (all in `refq.py`, `suite_*.py`)

u = 2^-24 (fp32), u16 = 2^-11, u_bf = 2^-8, gamma_n = n u / (1 - n u).

**mul_mat / mul_mat_id, quantized weight.** The reference uses the weight *as stored*
(dequantized by gguf-py, independently of ggml; it agrees bit-for-bit with ggml's C
`to_float` for all 27 types), so the weight's quantization error is never counted. The CPU
converts activations to the vec_dot type (Q8_0/Q8_1 32-blocks with an fp16 scale, or
Q8_K 256-blocks with an fp32 scale; repack/AMX/tiled paths may pick either), so per
element

  |x - x~| <= e_k = max( amax32(x)(1/254 + u16 + 4u), amax256(x)(1/254 + 4u) )

(round-to-nearest gives d/2 = amax/254; the fp16 scale adds at most 127|d - fp16(d)|
<= amax u16). Integer block sums are exact, so the computed value is
sum_k w_k x~_k plus fp32 rounding of the partial products actually formed:

  |C - sum w x| <= sum_k |w_k| e_k + (gamma_{K+8} + [min type] u16) sum_k m_k (|x_k| + e_k)

with m_k = |w_k| + 2 amax_block(|w|) for types with a subtracted minimum
(Q4_1, Q5_1, Q2_K, Q4_K, Q5_K: d*sum(qx) and m*sum(x) are formed separately) and
m_k = |w_k| otherwise; the extra u16 covers Q8_1's fp16 `s = d*sum(q)`. F16/BF16 weights:
e_k = |x_k| u16 (u_bf). `mul_mat_ext` scales and a BF16 result add one rounding each.
The SUSPECT tier replaces x by x~ computed with ggml's own `from_float` and keeps only
the gamma term; it is not a hard bound (another path may use another activation format),
so it is reported, not used for FAULT.

**soft_max_ext.** With rho_j = 3u|z_j| + 2u|z_j - max| + 16u (z = x*scale + slope*mask;
16u allows a 4-ulp expf), |y_i - y^_i| <= y_i (rho_i + max_j rho_j + 4u)*1.01.

**flash_attn_ext.** Score error ds_j = scale*(sum_d |k_jd| eq_d + gamma_{D+4} sum |q||k|)
+ 2u|s_j| (+ tanh and mask/bias roundings), with eq the Q conversion to K's vec_dot type
(F16: |q|u16; quantized K: the int8 bound above). Softmax perturbation then gives
|o - o^| <= sum_j p_j rho_j |v_j| + max_j rho_j sum_j p_j |v_j| + gamma_{3 n_kv + D + 16} sum_j p_j |v_j|.
ALiBi slopes, sinks, GQA, kv_rows and the indexed bias are in the reference.

**Norms.** rms/l2: |y|(gamma_{n+8}). norm/group_norm: mean error dmu = gamma_{n+2} mean|x|,
|y - y^| <= (dmu + 2u|x - mu| + u|x|)/sd + |y|(gamma_{n+8} + 2 dmu/sd + (dmu/sd)^2).

**rope.** theta_i is built by repeated multiplication by theta_scale = powf(base, -2/n),
whose relative error is eps_ts = 2u + ln(base)(2/n)u, so
|dtheta_i| <= |theta_i|((i+6)(eps_ts + u) + 8u) (+ YaRN ramp mixing 8u|theta_ext - theta_int|);
output error (|x0| + |x1|)|mscale|(dtheta + 4u) + 3u(|x0| + |x1|)|mscale|, + |y|u16 for F16.
YaRN correction dims are recomputed in fp32 and fp64; if floor/ceil disagree the case is
skipped (n/a), never guessed.

**Copies / set_rows into quantized types.** Closed-form worst-case quantization error:
Q8_0 amax(1/254 + u16), Q4_0 amax/8(1 + 8u16) (the clamp of +8 to 7 costs a whole step),
Q5_0 amax/16(1 + 16u16), Q4_1 (max-min)/30 + (max-min)u16 + |min|u16, Q5_1 likewise with 62,
F16 |x|u16, BF16 |x|u_bf. For K/IQ/other types only a gross bound is used
(2x the reference quantizer's error + 5 % of the row rms) that catches wrong rows/offsets,
not subtle rounding. get_rows from any type: 4u|w|.

**Others.** activations: 16u relative for exp/tanh-based ones; gelu (fp16 lookup table,
`GGML_GELU_FP16`): 1.13(|x|u16 + 2^-25) + |y|u16; cumsum/sum_rows/mean: gamma_{n+2} sum|x|;
ssm_conv: gamma_{d_conv+2} sum|sx||c|; ssm_scan: a running bound E_t = dA E_{t-1} + ... on the
state recursion; argsort/top_k/pad/concat: exact. Hadamard FWHT: (gamma_{log2 n + 3} + 2u) sum|x|/sqrt(n).

`validate_bounds.py` checks the mul_mat model itself: a simulated correct implementation
(exact activation quantization, fp32 sums in random order) never exceeds 0.51 of the bound
on 16 types, and injected bugs are flagged (hard tier / SUSPECT tier): one block with the
neighbour's scale 34 % / 85 %, one dominant element dropped 74 % / 100 %, activations scaled
by 1 + 2^-7 13 % / 81 %. So the hard tier catches gross errors, not 1 % drifts; the SUSPECT
tier is the one that sees small ones, and it found none (max 0.28).

## Files and usage

| file | role |
|---|---|
| `gg.py` | ctypes binding to libggml / libggml-cpu; builds graphs through the public C API, allocates through ggml-backend (CPU, CPU_REPACK or AMX buffer), computes with `ggml_backend_graph_compute` |
| `refq.py` | weight quantize/dequantize (C quantizer, gguf-py reference dequant and cross-check), activation-error model, mul_mat bound |
| `suite_mm.py` | mul_mat, mul_mat_ext, mul_mat_id(_ext), BF16 results, F16/BF16 src1, Hadamard hint, positive control |
| `suite_attn.py` | soft_max_ext, flash_attn_ext (+rows, bias, sinks) |
| `suite_misc.py` | norms (+fused mul), rope, get_rows/set_rows/cpy, activations, argsort/top_k, cumsum, sum/mean, pad, concat, ssm_conv, ssm_scan |
| `sweep_mm.py`, `sweep.py`, `cfg_*.py` | crash-isolated sweeps (one child process; resume after an abort) writing JSONL |
| `summarize.py` | coverage table + flagged list |
| `validate_bounds.py` | false-alarm and detection-power check of the tolerance model |

```
export LLAMA_DIR=/home/user/work/llama.cpp       # libs in $LLAMA_DIR/build/bin
python3 sweep_mm.py --out mm.jsonl --seeds 0,1,2
python3 sweep.py --suite cfg_extra --out extra.jsonl --seeds 0,1
python3 sweep.py --suite cfg_attn  --out attn.jsonl  --seeds 0,1,2
python3 sweep.py --suite cfg_misc  --out misc.jsonl  --seeds 0,1,2
python3 summarize.py coverage.md summary.json mm.jsonl extra.jsonl attn.jsonl misc.jsonl
GGML_DIFF_STRICT=1 python3 sweep.py --suite cfg_attn --out strict.jsonl --seeds 0,1,2   # false-alarm count
python3 validate_bounds.py 40
```
Wall time for everything: about 8 minutes on 4 cores.

The "small C program" of the brief is replaced by `gg.py`: Python calls the ggml C API
directly through ctypes, so there is no separate binary to keep in sync. Minimal repros for
any finding would be written in C (see `../../cases/llamacpp-q8_0-ragged-row/repro.c`).

## Not covered / limits

- Only this x86 AVX-512/AMX build. ARM NEON/SVE, RISC-V, KleidiAI, plain AVX2 and scalar
  kernels are not exercised (rebuild with other `GGML_*` flags to reach them).
- AMX was reached only for Q4_0/Q4_1/Q8_0/Q4_K/Q5_K/Q6_K/IQ4_XS/F16 with M a multiple of 32;
  CPU_REPACK only for Q4_0, Q2_K, Q4_K, IQ4_NL, MXFP4 (the types this build repacks).
- Not tested: conv/im2col, rwkv/gated-delta-net, lightning_indexer, out_prod, backward ops,
  soft_max_back, flash_attn_ext with `n_kv_max` (ignored by the CPU backend).
- set_rows/cpy into K-quant/IQ/MXFP4/NVFP4 targets use only the gross bound.
- Observed, not a fault: rope VISION reads `freq_factors[i0/2]` for i0 < ne0 = 2 n_dims, but
  the graph check only requires `ne[0] >= n_dims/2`; CUDA indexes the same way, so the
  contract (freq_factors needs n_dims entries in vision mode) is consistent across backends
  but under-checked.
