#!/bin/sh
# Full differential run (about 3 minutes on 4 CPUs). Results: crosscheck/results/ort_diff/*.jsonl
cd "$(dirname "$0")"
for m in op_matmulnbits op_quant op_cast op_norm_act op_attn op_onnx_attn; do
  python run.py $m --seeds 3 2>/dev/null | tail -1
done
python calibrate.py 2>/dev/null | tail -1
python summarize.py
