"""MatMulNBits bits=2 with g_idx: the CPU EP dequantizes B with the 4-bit reorder kernel.
Smallest case: M=1, N=1, K=16, block_size=16, every 2-bit weight = 3 (bytes 0xFF), no zero points
(default 2), scale 1, A = ones. W = (3 - 2) = 1 for all k, so Y = 16. ORT 1.32.0 returns a value built
from 4-bit nibbles and the 4-bit default zero point 8, and reads 8 bytes of a 4-byte blob (out of bounds)."""
import numpy as np, onnxruntime as ort
from onnx import helper, TensorProto, numpy_helper

K, N, BS = 16, 1, 16
def model(with_gidx):
    inits = [numpy_helper.from_array(np.full((N, 1, BS // 4), 0xFF, np.uint8), "B"),
             numpy_helper.from_array(np.ones((N, 1), np.float32), "scales")]
    ins = ["A", "B", "scales"]
    if with_gidx:
        inits.append(numpy_helper.from_array(np.zeros(K, np.int32), "g_idx"))
        ins += ["", "g_idx"]
    node = helper.make_node("MatMulNBits", ins, ["Y"], domain="com.microsoft", K=K, N=N, bits=2, block_size=BS)
    g = helper.make_graph([node], "g", [helper.make_tensor_value_info("A", TensorProto.FLOAT, [1, K])],
                          [helper.make_tensor_value_info("Y", TensorProto.FLOAT, None)], inits)
    return helper.make_model(g, opset_imports=[helper.make_opsetid("", 21), helper.make_opsetid("com.microsoft", 1)]).SerializeToString()

A = np.ones((1, K), np.float32)
for gi in (False, True):
    y = ort.InferenceSession(model(gi), providers=["CPUExecutionProvider"]).run(None, {"A": A})[0]
    print(f"ort {ort.__version__}  g_idx={gi}:  Y={y.item():g}  expected 16")
