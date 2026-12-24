#!/bin/sh
# Exhaustive-ish check (every 61st float32) of include/onnxruntime/core/common/float8.h before and after
# fix-candidate.patch. Needs g++, numpy, ml_dtypes. Usage: ORT_SRC=/path/to/onnxruntime (v1.32.0) ./run.sh
set -e
here=$(cd "$(dirname "$0")" && pwd); work=$(mktemp -d)
h=include/onnxruntime/core/common/float8.h
stub() {  # minimal stand-ins for the headers float8.h includes
  mkdir -p "$1/core/common"
  printf '#pragma once\n#include <cstdint>\n#include <cstring>\n#include <cmath>\n#include <limits>\n#include <new>\n#define ORT_HOST_DEVICE\n' > "$1/core/common/common.h"
  printf '#pragma once\nnamespace onnxruntime{ template<class T,class U> constexpr T narrow(U u){return static_cast<T>(u);} }\n' > "$1/core/common/narrow.h"
  printf '#pragma once\nnamespace onnxruntime{ enum class endian{little=0,big=1,native=little}; }\n' > "$1/core/common/endian.h"
}
stub "$work/orig"; stub "$work/fixed"
cp "$ORT_SRC/$h" "$work/orig/core/common/float8.h"
(cd "$ORT_SRC" && git apply --include="$h" "$here/../fix-candidate.patch" && cp "$h" "$work/fixed/core/common/float8.h" && git checkout -- "$h")
for v in orig fixed; do
  g++ -O2 -std=c++17 -I"$work/$v" "$here/main.cc" -o "$work/f8_$v"
  echo "== $v"; "$work/f8_$v" | python3 "$here/check.py"
done
