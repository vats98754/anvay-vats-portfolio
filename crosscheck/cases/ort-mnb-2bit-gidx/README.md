# ONNX Runtime: 2-bit MatMulNBits with `g_idx` is dequantized as 4-bit (wrong values and an out-of-bounds read)

Engine: onnxruntime 1.32.0 wheel, CPU EP, x86-64. Source: v1.32.0 (fab30a4); unchanged on main (69adcbd).

Op: `com.microsoft.MatMulNBits`, **bits=2**, with the optional `g_idx` input (uint8 or no zero points),
any block_size and accuracy_level.

## Smallest failing model (`repro.py`)

M=1, N=1, K=16, block_size=16, B = 4 bytes of 0xFF (every 2-bit weight is 3), no zero points (default 2),
scale 1, A = ones(16). Spec: W = 3 - 2 = 1, Y = **16**.

| g_idx | ORT output | expected |
|---|---|---|
| absent | 16 | 16 |
| zeros(16) | **-8** | 16 |

-8 = 8*(15-8) + 8*(0-8): the kernel reads 8 bytes from a 4-byte blob as 4-bit nibbles with the 4-bit default
zero point 8. The last 4 bytes come from beyond the blob, which is past the end of B for the last row,
so the output depends on unrelated memory.

## Error vs bound

24 configurations (block 16/32/128, no zp / uint8 zp, accuracy_level 0/4, trivial and shuffled g_idx),
3 seeds x 3 session settings: all FAULT; 93-100 % of outputs wrong; error 31-163; error/bound 49x to 1e5x.

## Root cause

`matmul_nbits.cc:1523-1567` (float; fp16 copy at `:1685-1729`), `ComputeBUnpacked`: the `g_idx` branch only
checks `nbits_ == 2 || nbits_ == 4` and calls

```cpp
DequantizeBlockwise<float, uint8_t>(...)   // third template argument qbits defaults to 4
```

`matmul_nbits_impl.h:9` declares `template <typename inputT, typename zeroT, int qbits = 4>`, and the
implementation (`matmul_nbits_impl.cc:77-104`) ignores `qbits` anyway: it always runs
`Dequantize4BitsKernelReOrder` (4-bit offsets `element_offset / 2`, `& 0xF`, zero-point stride `(k_blocks+1)/2`,
default zero point 8). The CUDA EP rejects this case (`MatMul2BitsCuda.RejectsGroupIndex`), the CPU EP does not.

## Why it is real

Whole values are wrong (sign flips), it reads memory outside the input tensor, and the same model without
the equivalent trivial `g_idx` is correct.

## Fix (`fix-candidate.patch`)

Reject `g_idx` for anything but 4-bit in the CPU kernel constructor (same behaviour as CUDA), next to the
existing check for 8-bit with float zero points. Adds `MatMul2Bits.CpuRejectsGroupIndex` (expects the error).
A real 2-bit reorder kernel would be the alternative; `g_idx` is deprecated, so rejecting it seemed the
smaller change. That design choice is something Anvay should be ready to defend. Not compiled in a full build.

## Known?

Not found in microsoft/onnxruntime issues or PRs (searched "g_idx 2-bit", "reorder_idx",
"Dequantize4BitsKernelReOrder", 2026-12-24).
