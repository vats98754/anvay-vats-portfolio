"""MatMulNBits (4-bit) with g_idx + uint8 zero_points: the zero points are silently replaced by 8.
Smallest case: M=1, N=1, K=16, block_size=16, every weight nibble = 8, zero point = 0, scale = 1, A = ones.
W = (8 - 0) * 1 = 8 for all k, so Y = 16 * 8 = 128. ORT 1.32.0 CPU returns 0 (it uses zp = 8)."""
import numpy as np, onnxruntime as ort
from onnx import helper, TensorProto, numpy_helper

K, N, BS = 16, 1, 16
def model(with_gidx):
    inits = [numpy_helper.from_array(np.full((N, 1, BS // 2), 0x88, np.uint8), "B"),
             numpy_helper.from_array(np.ones((N, 1), np.float32), "scales"),
             numpy_helper.from_array(np.zeros((N, 1), np.uint8), "zp")]       # packed 4-bit zp = 0
    ins = ["A", "B", "scales", "zp"]
    if with_gidx:
        inits.append(numpy_helper.from_array(np.zeros(K, np.int32), "g_idx"))  # trivial g_idx: k // 16
        ins.append("g_idx")
    node = helper.make_node("MatMulNBits", ins, ["Y"], domain="com.microsoft", K=K, N=N, bits=4, block_size=BS)
    g = helper.make_graph([node], "g", [helper.make_tensor_value_info("A", TensorProto.FLOAT, [1, K])],
                          [helper.make_tensor_value_info("Y", TensorProto.FLOAT, None)], inits)
    return helper.make_model(g, opset_imports=[helper.make_opsetid("", 21), helper.make_opsetid("com.microsoft", 1)]).SerializeToString()

A = np.ones((1, K), np.float32)
for gi in (False, True):
    y = ort.InferenceSession(model(gi), providers=["CPUExecutionProvider"]).run(None, {"A": A})[0]
    print(f"ort {ort.__version__}  g_idx={gi}:  Y={y.item():g}  expected 128")
