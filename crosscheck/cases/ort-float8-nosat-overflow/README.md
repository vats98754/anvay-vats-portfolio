# ONNX Runtime: float8 conversion with saturate=0 clamps E4M3FN overflow to 448 and turns E5M2 overflow into NaN

Engine: onnxruntime 1.32.0 wheel, CPU EP. Source v1.32.0 and main: `include/onnxruntime/core/common/float8.h`
(identical). Affects Cast (opset 19+), QuantizeLinear (19+) with float8 outputs and `saturate=0`, and anything else
that calls `Float8E4M3FN(float, false)` / `Float8E5M2(float, false)` on the CPU.

## Smallest failing model (`repro.py`): one Cast node

| type | input | ORT | ONNX spec / onnx.reference / ml_dtypes |
|---|---|---|---|
| E4M3FN | 470 | NaN | NaN |
| E4M3FN | **480, 490** (all of [480, 496)) | **448** | NaN |
| E4M3FN | 500 | NaN | NaN |
| E5M2 | 61439 | 57344 | 57344 |
| E5M2 | **61440, 65000** (all of [61440, 65536)) | **NaN** | +Inf |
| E5M2 | 65536 | +Inf | +Inf |

So the E4M3FN result is not even monotone in x (470 -> NaN, 480 -> 448, 500 -> NaN).

## Error vs bound

The bound is 0: a float8 conversion has exactly one correct result (RNE, then the spec's saturate table). We also accept
x*(1/s) instead of x/s for QuantizeLinear (the union of both). Flagged in 4/4 Cast configurations and 16/16
QuantizeLinear E4M3FN saturate=0 configurations, on 3 seeds and all session settings. A sweep over every 61st float32
bit pattern finds 17,190 (E4M3FN) and 34,380 (E5M2) wrong conversions and none for the FNUZ types or saturate=1.

## Root cause (v1.32.0 line numbers)

* E4M3FN, `float8.h:100-102`: after packing exponent 15 and mantissa 7 (the NaN code 0x7F), the code always does
  `val &= 0xFE` (448), whatever `saturate` is. The rounding step below then sees 0x7E and only switches to NaN
  if the rounding bit is set, so [480, 496) ends up as 448.
* E5M2, `float8.h:430-431`: when rounding overflows the largest finite value (val = 0x7B) with saturate=0, the
  code does `val |= 0x7C`, and 0x7B | 0x7C = 0x7F is NaN, not Inf (0x7C).

## Fix (`fix-candidate.patch`)

Clamp only when saturating (E4M3FN); replace the magnitude bits instead of OR-ing them (E5M2). Adds
`Float8_Tests.OverflowNoSaturate`. `verify_fix/run.sh` compiles the original and patched header on its own
and compares all 4 float8 types x 2 modes over ~70M float32 inputs with ml_dtypes: 51,570 mismatches before,
**0 after** (that run was done here). The CUDA path uses `__nv_cvt_float_to_fp8` and is unaffected.

## Known? **Yes.**

Open PR microsoft/onnxruntime#33479 "[CPU] Fix non-saturating float8 overflow" gives the same two examples (480 and
61440) and the same fix location. No linked issue. Nothing to file; this case is an independent confirmation.
