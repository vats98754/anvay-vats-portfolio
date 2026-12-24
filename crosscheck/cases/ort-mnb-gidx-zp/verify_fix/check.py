import sys, subprocess, numpy as np
import os; sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", "..", "harness", "ort_diff")); W = sys.argv[1]
from op_matmulnbits import pack_bits
rng = np.random.default_rng(0)
for tag in ("orig", "fixed"):
    worst = 0
    for (N, K, bs) in ((3, 93, 16), (5, 128, 32), (2, 300, 64), (7, 256, 128), (1, 16, 16)):
        kb = (K + bs - 1) // bs
        for shuffled in (False, True):
            q = rng.integers(0, 16, (N, kb * bs)); s = rng.uniform(0.1, 1, (N, kb)).astype(np.float32)
            z = rng.integers(0, 16, (N, kb)); g = np.arange(kb * bs) // bs
            if shuffled: g = rng.permutation(g)
            g = g.astype(np.int32)
            data = pack_bits(q.reshape(N, kb, bs), 4).tobytes() + s.tobytes() + pack_bits(z, 4).tobytes() + g.tobytes()
            out = np.frombuffer(subprocess.run([f"{W}/deq_{tag}", str(N), str(K), str(bs)], input=data, capture_output=True).stdout, np.float32).reshape(N, K)
            ref = ((q - z[:, g]) * s[:, g])[:, :K]
            worst = max(worst, float(np.abs(out - ref).max()))
    print(tag, "max |dequant - reference| over 10 configs:", worst)
