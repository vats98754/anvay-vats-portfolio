"""Cast float32 -> float8 with saturate=0 on the CPU EP.
ONNX Cast spec (saturate=0): |x| > max after rounding -> NaN for E4M3FN, +-Inf for E5M2.
ORT 1.32.0: E4M3FN maps [480, 496) to 448 (465..479 and >=496 correctly give NaN: the result is not even monotone);
E5M2 maps [61440, 65536) to NaN (>= 65536 correctly gives Inf)."""
import numpy as np, onnxruntime as ort, ml_dtypes
from onnx import helper, TensorProto

def run(to, x):
    nodes = [helper.make_node("Cast", ["x"], ["q"], to=to, saturate=0), helper.make_node("Cast", ["q"], ["y"], to=TensorProto.FLOAT)]
    g = helper.make_graph(nodes, "g", [helper.make_tensor_value_info("x", TensorProto.FLOAT, [len(x)])],
                          [helper.make_tensor_value_info("y", TensorProto.FLOAT, None)])
    m = helper.make_model(g, opset_imports=[helper.make_opsetid("", 21)])
    return ort.InferenceSession(m.SerializeToString(), providers=["CPUExecutionProvider"]).run(None, {"x": np.array(x, np.float32)})[0]

x = [464.0, 470.0, 480.0, 490.0, 500.0]
print("E4M3FN x   ", x, "\n  ort      ", run(TensorProto.FLOAT8E4M3FN, x).tolist(),
      "\n  expected ", np.array(x, np.float32).astype(ml_dtypes.float8_e4m3fn).astype(np.float32).tolist())
x = [57344.0, 61439.0, 61440.0, 65000.0, 65536.0]
print("E5M2   x   ", x, "\n  ort      ", run(TensorProto.FLOAT8E5M2, x).tolist(),
      "\n  expected ", np.array(x, np.float32).astype(ml_dtypes.float8_e5m2).astype(np.float32).tolist())
