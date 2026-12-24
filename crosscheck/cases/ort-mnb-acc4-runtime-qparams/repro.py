"""MatMulNBits accuracy_level=4 on x86-64 with constant B but runtime (non-initializer) scales returns zeros.
Smallest case: M=1, N=1, K=32, block_size=32, bits=4, all weights 9 (default zp 8 -> w=1), scale 1 fed as a
graph input, A = ones. Expected 32. ORT 1.32.0 (AVX2/AVX512 CompInt8 kernels) returns 0.
The same happens for bits=8, and with runtime zero_points (then the result is wrong but non-zero)."""
import numpy as np, onnxruntime as ort
from onnx import helper, TensorProto, numpy_helper

K, N, BS = 32, 1, 32
def model(acc, scales_const):
    inits = [numpy_helper.from_array(np.full((N, 1, BS // 2), 0x99, np.uint8), "B")]
    gin = [helper.make_tensor_value_info("A", TensorProto.FLOAT, [1, K])]
    if scales_const:
        inits.append(numpy_helper.from_array(np.ones((N, 1), np.float32), "scales"))
    else:
        gin.append(helper.make_tensor_value_info("scales", TensorProto.FLOAT, [N, 1]))
    node = helper.make_node("MatMulNBits", ["A", "B", "scales"], ["Y"], domain="com.microsoft",
                            K=K, N=N, bits=4, block_size=BS, accuracy_level=acc)
    g = helper.make_graph([node], "g", gin, [helper.make_tensor_value_info("Y", TensorProto.FLOAT, None)], inits)
    return helper.make_model(g, opset_imports=[helper.make_opsetid("", 21), helper.make_opsetid("com.microsoft", 1)]).SerializeToString()

A = np.ones((1, K), np.float32)
for acc in (0, 4):
    for const in (True, False):
        feeds = {"A": A} if const else {"A": A, "scales": np.ones((N, 1), np.float32)}
        y = ort.InferenceSession(model(acc, const), providers=["CPUExecutionProvider"]).run(None, feeds)[0]
        print(f"ort {ort.__version__}  accuracy_level={acc} scales={'initializer' if const else 'graph input'}:  Y={y.item():g}  expected 32")
