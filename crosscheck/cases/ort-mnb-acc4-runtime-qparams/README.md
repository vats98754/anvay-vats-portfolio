# ONNX Runtime: MatMulNBits accuracy_level=4 returns zeros on x86-64 when scales (or zero points) are not initializers

Engine: onnxruntime 1.32.0 wheel, CPU EP, x86-64 AVX-512 VNNI (the x64 CompInt8 kernels). Source v1.32.0. On main
only the 2-bit case is fixed (`skip_prepack_` change at matmul_nbits.cc:362-364 on main). 4-bit and 8-bit are still affected.

Op: `com.microsoft.MatMulNBits`, accuracy_level=4, bits 2/4/8, B a constant initializer, and `scales`
and/or `zero_points` given at runtime (a graph input, or produced by another node, which is what happens with
ORT_DISABLE_ALL when the scales come out of a Cast/DequantizeLinear).

## Smallest failing model (`repro.py`)

M=1, N=1, K=32, block_size=32, bits=4, every weight 9 (default zp 8, so w=1), scale 1, A = ones(32). Expected 32.

| accuracy_level | scales | ORT |
|---|---|---|
| 0 | initializer | 32 |
| 0 | graph input | 32 |
| 4 | initializer | 32 |
| 4 | graph input | **0** |

With runtime zero points (scales constant), the output is wrong but not zero: the block sums keep the default zero point.

## Error vs bound

80 configurations (bits 2/4/8, block 16/32/128, runtime scales / runtime zp / both, fp32 and fp16), 3 seeds:
all FAULT under the two prepacking settings and correct with `session.disable_prepacking=1`. That
disagreement between settings is itself the lead. Error 5-32, error/bound 8x-74x. The bound already includes the
accuracy_level=4 int8 activation-quantization term sum_blocks (s_a/2)(1+2^-7) sum|w|.

## Root cause

`matmul_nbits.cc:656-760` (`PrePack`, input B): with CompInt8 it packs B and folds in scales/zero points only when
they are constant (`GetConstantQuantParam` returns null otherwise, `scale_ptr` stays null), leaving the packed scale
area zero-filled. `Compute` then takes `ComputeBPacked` (`:1859`), and MLAS
`core/mlas/lib/qnbitgemm.cpp:1605-1624` overwrites `QuantBScale`/`QuantBBlkSum` with the pointers inside the packed
buffer, so the runtime scales passed by `ComputeBPacked` are never read. ARM64 has
`RequiresDynamicQuantizationParameterPrepackFallback` (`:515-531`) for this, but only for 4-bit KleidiAI. The x64
tests for runtime scales (`DynamicScales_SymmetricCompInt8`, `DynamicZeroPoints_AsymmetricCompInt8`) are
`GTEST_SKIP`ped on x64.

## Fix (`fix-candidate.patch`)

In the constructor, do not prepack B for CompInt8 when scales or zero points are runtime inputs, which forces the
unpacked path that reads them. Adds `MatMulNBits.RuntimeQuantParams_CompInt8_AllPlatforms` (float and fp16, M=1
and M=37). Not compiled in a full build.

## Known? **Yes.**

Issue microsoft/onnxruntime#34216 (FP16 DequantizeLinear->MatMul model). Open PR #34516 "Fix MatMulNBits CompInt8
on x64 returning zeros with runtime scales or zero points" (replaces the closed #34224). It takes the same approach
and covers 4-bit and 8-bit. 2-bit is fixed on main by #34674. Nothing to file: at most, confirm #34516 against these repros.
