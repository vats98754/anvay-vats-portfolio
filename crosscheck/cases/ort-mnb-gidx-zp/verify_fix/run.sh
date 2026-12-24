#!/bin/sh
# Compile Dequantize4BitsKernelReOrder from an ORT git checkout, before and after fix-candidate.patch, in a
# standalone driver and compare with a NumPy reference (trivial and shuffled g_idx, K not a multiple of
# block_size). Needs only g++ and numpy. Usage: ORT_SRC=/path/to/onnxruntime (at v1.32.0) ./run.sh
set -e
here=$(cd "$(dirname "$0")" && pwd); work=$(mktemp -d)
f=onnxruntime/contrib_ops/cpu/quantization/matmul_nbits_impl.cc
extract() { sed -n '/^template <class T, class zeroT>/,/^template <typename inputT/p' "$1" | head -n -1; }
extract "$ORT_SRC/$f" > "$work/kernel_orig.inc"
(cd "$ORT_SRC" && git apply --include="$f" "$here/../fix-candidate.patch")
extract "$ORT_SRC/$f" > "$work/kernel_fixed.inc"
(cd "$ORT_SRC" && git checkout -- "$f")
for v in orig fixed; do g++ -O1 -std=c++17 -w -DKERNEL="\"kernel_$v.inc\"" -I"$work" "$here/kernel_main.cc" -o "$work/deq_$v"; done
python3 "$here/check.py" "$work"
