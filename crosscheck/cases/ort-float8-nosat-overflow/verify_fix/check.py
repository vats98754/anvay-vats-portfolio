"""Compare the ORT float8 conversions (raw bytes on stdin) with ml_dtypes + ONNX saturate semantics."""
import sys, numpy as np, ml_dtypes
b = np.arange(0, 2**32, 61, dtype=np.uint64).astype(np.uint32); v = b.view(np.float32)
out = np.frombuffer(sys.stdin.buffer.read(), np.uint8).reshape(-1, 8)
total = 0
for i, f8 in enumerate([ml_dtypes.float8_e4m3fn, ml_dtypes.float8_e5m2, ml_dtypes.float8_e4m3fnuz, ml_dtypes.float8_e5m2fnuz]):
    mx = float(ml_dtypes.finfo(f8).max)
    for j, sat in enumerate((1, 0)):
        r = (np.where(np.isnan(v), v, np.clip(v, -mx, mx)) if sat else v).astype(f8).astype(np.float32)
        o = out[:, 2 * i + j].view(f8).astype(np.float32)
        bad = ~((o == r) | (np.isnan(o) & np.isnan(r)))
        total += int(bad.sum())
        print(f"{np.dtype(f8).name:>16} saturate={sat}: {int(bad.sum())} mismatches", (v[bad][:2].tolist(), o[bad][:2].tolist(), r[bad][:2].tolist()) if bad.any() else "")
print("TOTAL mismatches:", total)
