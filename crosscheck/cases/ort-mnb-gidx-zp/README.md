# ONNX Runtime: MatMulNBits with `g_idx` silently ignores uint8 zero points

Engine: onnxruntime 1.32.0 wheel (PyPI), CPU execution provider, x86-64 (AVX-512 VNNI). Source read at tag
v1.32.0 (fab30a4); the bug is unchanged on main (69adcbd, 2026-12-24).

Op: `com.microsoft.MatMulNBits`, bits=4, any block_size, any accuracy_level, with the optional `g_idx`
input (even the trivial `g_idx[k] = k // block_size`) **and** packed uint8 `zero_points`.

## Smallest failing model (`repro.py`)

M=1, N=1, K=16, block_size=16, every weight nibble 8, zero point 0, scale 1, A = ones(16).
Spec: W = (q - zp) * scale = 8, so Y = 16 * 8 = **128**.

| g_idx | ORT output | expected |
|---|---|---|
| absent | 128 | 128 |
| zeros(16) (trivial) | **0** | 128 |

## Error vs bound (differential tester)

12 configurations (block sizes 16/32/128, accuracy_level 0/4, trivial and shuffled act-order `g_idx`),
3 seeds each, all three session settings (ENABLE_ALL/4 threads, DISABLE_ALL/1 thread, prepacking off):
every run is a FAULT. 68-100 % of outputs exceed the bound, error 5-27 against outputs of size ~10,
error/bound between 8.8x and 2e4x (median 3e3x). The bound is
gamma_{K+3}(2^-24) * sum_k |a_k| * |s|(|q|+|zp|) + 2^-24|bias| (see harness/ort_diff/op_matmulnbits.py). No
correct fp32 implementation can exceed it, and on emulated correct fp32 implementations the tester raises 0
false alarms in 1260 runs (calibrate.py).

## Root cause

`onnxruntime/contrib_ops/cpu/quantization/matmul_nbits_impl.cc:57-73` (v1.32.0), `Dequantize4BitsKernelReOrder`,
the dequantization used whenever `g_idx` is present (`matmul_nbits.cc:1557` float, `:1719` fp16):

```cpp
float zp_f = 8;
if (zero_points) {
  if constexpr (std::is_same_v<zeroT, uint8_t>) {
    uint8_t zp = 8;
    zp = zero_points[n_idx * zero_point_shape_x + rid / 2];
    zp = (rid & 0x01) ? (zp >> 4) : (zp & 0x0f);     // computed ...
  } else {
    zp_f = *(zero_points + ...);                      // float zero points are used
  }
}
...
T zp_adjust = -scale * zp_f;                          // ... but the uint8 one never reaches zp_f
```

The uint8 zero point is unpacked into a local and dropped, so every block is dequantized with 8.
Float zero points work, which is why only the uint8 combination fails. ORT's own g_idx tests
(`test/contrib_ops/matmul_4bits_test.cc`, `has_g_idx`) all run without zero points.

## Why it is real

The result is wrong by whole quantization steps (8 * scale per weight here), not by rounding. Removing
`g_idx` (whose trivial value means the same thing) gives the correct answer, and the float-zero-point path
gives the correct answer. GPTQ act-order exports with asymmetric quantization use exactly this input combination.

## Fix (`fix-candidate.patch`, against v1.32.0)

One line: `zp_f = static_cast<float>(zp);` after unpacking. The patch adds `MatMulNBits.GIdxWithUint8ZeroPoints`
(OpTester, CPU EP, accuracy_level 0 and 4, hand-computed expected values 208 and -200).
`verify_fix/run.sh` compiles the original and patched `Dequantize4BitsKernelReOrder` on their own and compares
them with NumPy over 10 shapes (shuffled g_idx, K not a multiple of the block): max error 7.8 before and
9.5e-7 (fp32 rounding) after. A full ORT build with the unit test was **not** run (it would take hours on 4 CPUs).

## Known?

No issue found. The open PR microsoft/onnxruntime#34833 ("Bound MatMulNBits unpacked-path scratch memory...")
mentions this behaviour in its description as "not changed here", so a maintainer has seen it, but no fix or
issue was found (searched GitHub issues and PRs for g_idx / zero point / Dequantize4BitsKernelReOrder, 2026-12-24).
