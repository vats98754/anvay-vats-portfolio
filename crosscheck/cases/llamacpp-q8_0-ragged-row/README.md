# llama.cpp: Q8_0 weight with a partial last block gives silent garbage (#35414)

Engine: llama.cpp master aa23e88 (2026-12-24), CPU backend, x86-64 AVX2.

| row length K | stored stride nb[1] | ggml_row_size | max abs error vs fp64 reference |
|---|---|---|---|
| 32 | 34 | 34 | 0.0020 (within bound) |
| 33 | 34 | 35 | 320,500 |
| 40 | 34 | 42 | 237,000 |
| 64 | 68 | 68 | 0.0035 (within bound) |
| 65 | 68 | 69 | 1,399 |

Cause: tensor creation gives each row `34*(K/32)` bytes (divide first) while the
CPU multiply packs the activations with `ggml_row_size` = `34*K/32` (multiply
first). For K=33 those are 34 and 35, so every row after the first is read at
the wrong offset and a quant byte is read as the fp16 scale.

Tolerance for the in-bound rows: activations are themselves quantized to Q8_0,
so |err| <= sum_k |a_k| * amax(b)/254 + gamma_K-type rounding; 0.0020 is under it.

Candidate fix (`fix-candidate.patch`): reject a row length that is not a
multiple of the block size at tensor creation. With it, K=33 aborts with a
clear message and K=32/64 are unchanged; test-quantize-fns still passes.
Where the check belongs (multiply, creation, or ggml_row_size) is a design
choice Anvay has to defend in review.

Build: `gcc -O2 repro.c -I$L/ggml/include -L$L/build/bin -lggml -lggml-base -lggml-cpu -lm`
