"""Thin ctypes binding to a built ggml (CPU backend) for differential testing.

Every op is built through the public ggml C API exactly as an application would,
allocated through ggml-backend (optionally in the CPU "extra" buffer types:
CPU_REPACK / AMX), computed with ggml_backend_graph_compute on the CPU backend,
and read back as float64 for comparison against a NumPy reference.

LLAMA_DIR selects the tree (default /home/user/work/llama.cpp, libs in build/bin).
"""
import ctypes as C
import os
import numpy as np

LLAMA_DIR = os.environ.get("LLAMA_DIR", "/home/user/work/llama.cpp")
LIBDIR = os.environ.get("GGML_LIBDIR", os.path.join(LLAMA_DIR, "build", "bin"))

_base = C.CDLL(os.path.join(LIBDIR, "libggml-base.so"), mode=C.RTLD_GLOBAL)
_cpu = C.CDLL(os.path.join(LIBDIR, "libggml-cpu.so"), mode=C.RTLD_GLOBAL)
_gg = C.CDLL(os.path.join(LIBDIR, "libggml.so"), mode=C.RTLD_GLOBAL)

P, I, I64, F, SZ, B = C.c_void_p, C.c_int, C.c_int64, C.c_float, C.c_size_t, C.c_bool


class InitParams(C.Structure):
    _fields_ = [("mem_size", SZ), ("mem_buffer", P), ("no_alloc", B)]


class Tensor(C.Structure):  # prefix of struct ggml_tensor
    _fields_ = [("type", I), ("buffer", P), ("ne", I64 * 4), ("nb", SZ * 4), ("op", I),
                ("op_params", C.c_int32 * 16), ("flags", C.c_int32), ("src", P * 10),
                ("view_src", P), ("view_offs", SZ), ("data", P), ("name", C.c_char * 64),
                ("extra", P)]


class TypeTraits(C.Structure):
    _fields_ = [("type_name", C.c_char_p), ("blck_size", I64), ("blck_size_interleave", I64),
                ("type_size", SZ), ("is_quantized", B), ("to_float", P), ("from_float_ref", P)]


class TypeTraitsCpu(C.Structure):
    _fields_ = [("from_float", P), ("vec_dot", P), ("vec_dot_type", I), ("nrows", I64)]


def _fn(lib, name, res, *args):
    f = getattr(lib, name)
    f.restype = res
    f.argtypes = list(args)
    return f


def _find(name):
    for lib in (_base, _cpu, _gg):
        try:
            getattr(lib, name)
            return lib
        except AttributeError:
            pass
    raise AttributeError(name)


SIG = {
    # core
    "ggml_init": (P, InitParams), "ggml_free": (None, P),
    "ggml_new_tensor": (P, P, I, I, C.POINTER(I64)),
    "ggml_view_4d": (P, P, P, I64, I64, I64, I64, SZ, SZ, SZ, SZ),
    "ggml_permute": (P, P, P, I, I, I, I), "ggml_transpose": (P, P, P), "ggml_cont": (P, P, P),
    "ggml_new_graph_custom": (P, P, SZ, B), "ggml_build_forward_expand": (None, P, P),
    "ggml_row_size": (SZ, I, I64), "ggml_blck_size": (I64, I), "ggml_type_size": (SZ, I),
    "ggml_type_name": (C.c_char_p, I), "ggml_nbytes": (SZ, P),
    "ggml_get_type_traits": (C.POINTER(TypeTraits), I),
    "ggml_get_type_traits_cpu": (C.POINTER(TypeTraitsCpu), I),
    "ggml_quantize_chunk": (SZ, I, P, P, I64, I64, I64, P),
    "ggml_quantize_requires_imatrix": (B, I),
    "ggml_quantize_init": (None, I),
    "ggml_is_contiguous": (B, P), "ggml_needs_scale": (B, I),
    # ops
    "ggml_mul_mat": (P, P, P, P), "ggml_mul_mat_id": (P, P, P, P, P),
    "ggml_mul_mat_ext": (P, P, P, P, P, P),
    "ggml_soft_max_ext": (P, P, P, P, F, F), "ggml_soft_max_add_sinks": (None, P, P),
    "ggml_rms_norm": (P, P, P, F), "ggml_norm": (P, P, P, F), "ggml_l2_norm": (P, P, P, F),
    "ggml_group_norm": (P, P, P, I, F),
    "ggml_rope_ext": (P, P, P, P, P, I, I, I, F, F, F, F, F, F),
    "ggml_rope_multi": (P, P, P, P, P, I, C.POINTER(I), I, I, F, F, F, F, F, F),
    "ggml_flash_attn_ext": (P, P, P, P, P, P, F, F, F),
    "ggml_flash_attn_ext_set_prec": (None, P, I),
    "ggml_flash_attn_ext_rows": (P, P, P, P, P, P, P, F, F, F),
    "ggml_flash_attn_ext_set_bias": (None, P, P, P), "ggml_prec_set_acc": (B, P, I),
    "ggml_flash_attn_ext_set_sinks": (None, P, P),
    "ggml_rope_set_offset": (P, P, I),
    "ggml_set_type": (None, P, I), "ggml_mul_mat_set_hint": (None, P, I),
    "ggml_mul_mat_id_ext": (P, P, P, P, P, P, P),
    "ggml_get_rows": (P, P, P, P), "ggml_set_rows": (P, P, P, P, P), "ggml_cpy": (P, P, P, P),
    "ggml_ssm_conv": (P, P, P, P), "ggml_ssm_scan": (P, P, P, P, P, P, P, P, P, I64),
    "ggml_gelu": (P, P, P), "ggml_gelu_erf": (P, P, P), "ggml_gelu_quick": (P, P, P),
    "ggml_silu": (P, P, P), "ggml_swiglu": (P, P, P), "ggml_swiglu_split": (P, P, P, P),
    "ggml_geglu": (P, P, P),
    "ggml_argsort": (P, P, P, I), "ggml_top_k": (P, P, P, I), "ggml_cumsum": (P, P, P),
    "ggml_pad": (P, P, P, I, I, I, I), "ggml_concat": (P, P, P, P, I),
    "ggml_add": (P, P, P, P), "ggml_mul": (P, P, P, P), "ggml_scale": (P, P, P, F),
    "ggml_sum_rows": (P, P, P), "ggml_mean": (P, P, P), "ggml_exp": (P, P, P),
    "ggml_softplus": (P, P, P), "ggml_tanh": (P, P, P), "ggml_sigmoid": (P, P, P),
    # backend
    "ggml_backend_cpu_init": (P,), "ggml_backend_cpu_set_n_threads": (None, P, I),
    "ggml_backend_cpu_set_use_ref": (None, P, B),
    "ggml_backend_cpu_buffer_type": (P,), "ggml_backend_cpu_reg": (P,),
    "ggml_backend_reg_dev_get": (P, P, SZ), "ggml_backend_reg_get_proc_address": (P, P, C.c_char_p),
    "ggml_backend_alloc_ctx_tensors_from_buft": (P, P, P),
    "ggml_backend_buffer_free": (None, P), "ggml_backend_buft_name": (C.c_char_p, P),
    "ggml_backend_tensor_set": (None, P, P, SZ, SZ), "ggml_backend_tensor_get": (None, P, P, SZ, SZ),
    "ggml_backend_graph_compute": (I, P, P), "ggml_backend_dev_supports_op": (B, P, P),
    "ggml_backend_free": (None, P),
}


class _NS:
    pass


lib = _NS()
for _n, _s in SIG.items():
    try:
        setattr(lib, _n[5:], _fn(_find(_n), _n, _s[0], *_s[1:]))
    except AttributeError:
        pass

T = {n: i for i, n in enumerate([
    "F32", "F16", "Q4_0", "Q4_1", None, None, "Q5_0", "Q5_1", "Q8_0", "Q8_1", "Q2_K", "Q3_K", "Q4_K",
    "Q5_K", "Q6_K", "Q8_K", "IQ2_XXS", "IQ2_XS", "IQ3_XXS", "IQ1_S", "IQ4_NL", "IQ3_S", "IQ2_S",
    "IQ4_XS", "I8", "I16", "I32", "I64", "F64", "IQ1_M", "BF16"]) if n}
T.update({"TQ1_0": 34, "TQ2_0": 35, "MXFP4": 39, "NVFP4": 40, "Q1_0": 41, "Q2_0": 42,
          "F8_E4M3": 43, "PTQ1_0": 143})
TNAME = {v: k for k, v in T.items()}

NP = {T["F32"]: np.float32, T["F16"]: np.float16, T["I32"]: np.int32, T["I64"]: np.int64,
      T["I16"]: np.int16, T["I8"]: np.int8}

BACKEND = lib.backend_cpu_init()
_REG = lib.backend_cpu_reg()
DEV = lib.backend_reg_dev_get(_REG, 0)
CPU_BUFT = lib.backend_cpu_buffer_type()


def extra_bufts():
    fp = lib.backend_reg_get_proc_address(_REG, b"ggml_backend_dev_get_extra_bufts")
    if not fp:
        return {}
    f = C.CFUNCTYPE(C.POINTER(P), P)(fp)
    arr = f(DEV)
    out, i = {}, 0
    while arr[i]:
        out[lib.backend_buft_name(arr[i]).decode()] = arr[i]
        i += 1
    return out


EXTRA = extra_bufts()


def tinfo(p):
    return C.cast(p, C.POINTER(Tensor)).contents


def to_bf16(x):
    a = np.ascontiguousarray(x, dtype=np.float32).view(np.uint32)
    r = ((a + 0x7FFF + ((a >> 16) & 1)) >> 16).astype(np.uint16)  # RNE
    return r


def from_bf16(u16):
    return (u16.astype(np.uint32) << 16).view(np.float32)


def to_float_c(ttype, raw, n):
    """Dequantize with ggml's own C to_float (for cross-checking gguf-py)."""
    tr = lib.get_type_traits(ttype).contents
    out = np.empty(n, dtype=np.float32)
    f = C.CFUNCTYPE(None, P, P, I64)(tr.to_float)
    raw = np.ascontiguousarray(raw)
    f(raw.ctypes.data, out.ctypes.data, n)
    return out


def quantize_c(ttype, x2d, imatrix=None):
    """Quantize rows with ggml_quantize_chunk. x2d: (nrows, n_per_row) float32."""
    x = np.ascontiguousarray(x2d, dtype=np.float32)
    nrows, npr = x.shape
    nbytes = lib.row_size(ttype, npr) * nrows
    buf = np.zeros(nbytes, dtype=np.uint8)
    lib.quantize_init(ttype)
    im = None
    if imatrix is None and lib.quantize_requires_imatrix(ttype):
        imatrix = np.ones(npr, np.float32)
    if imatrix is not None:
        im = np.ascontiguousarray(imatrix, dtype=np.float32)
    lib.quantize_chunk(ttype, x.ctypes.data, buf.ctypes.data, 0, nrows, npr,
                       im.ctypes.data if im is not None else None)
    return buf


class Graph:
    """Build-then-run helper. Tensors created via .new() get host data via .set()."""

    def __init__(self, mem=64 << 20):
        self.ctx = lib.init(InitParams(mem, None, True))
        self.wctx = lib.init(InitParams(1 << 20, None, True))  # weights (maybe extra buft)
        self.data = {}
        self.bufs = []

    def new(self, ttype, ne, data=None, weight=False):
        ne = list(ne) + [1] * (4 - len(ne))
        arr = (I64 * 4)(*ne)
        nd = max(1, max(i + 1 for i in range(4) if ne[i] != 1) if any(n != 1 for n in ne) else 1)
        t = lib.new_tensor(self.wctx if weight else self.ctx, ttype, nd, arr)
        if data is not None:
            self.data[t] = data
        return t

    def __getattr__(self, name):  # g.mul_mat(a, b) -> ggml_mul_mat(ctx, a, b)
        f = getattr(lib, name)
        return lambda *a: f(self.ctx, *a)

    def run(self, outs, nthreads=1, weight_buft=None, use_ref=False, check_supported=True):
        outs = outs if isinstance(outs, (list, tuple)) else [outs]
        gr = lib.new_graph_custom(self.ctx, 4096, False)
        for o in outs:
            lib.build_forward_expand(gr, o)
        bw = lib.backend_alloc_ctx_tensors_from_buft(self.wctx, weight_buft or CPU_BUFT)
        if bw:
            self.bufs.append(bw)
        if check_supported:
            for o in outs:
                if not lib.backend_dev_supports_op(DEV, o):
                    return None
        b = lib.backend_alloc_ctx_tensors_from_buft(self.ctx, CPU_BUFT)
        self.bufs.append(b)
        for t, d in self.data.items():
            d = np.ascontiguousarray(d)
            n = lib.nbytes(t)
            assert d.nbytes == n, (d.nbytes, n, TNAME.get(tinfo(t).type))
            lib.backend_tensor_set(t, d.ctypes.data, 0, n)
        lib.backend_cpu_set_n_threads(BACKEND, nthreads)
        lib.backend_cpu_set_use_ref(BACKEND, use_ref)
        st = lib.backend_graph_compute(BACKEND, gr)
        assert st == 0, f"graph compute status {st}"
        res = []
        for o in outs:
            ti = tinfo(o)
            n = lib.nbytes(o)
            raw = np.empty(n, dtype=np.uint8)
            lib.backend_tensor_get(o, raw.ctypes.data, 0, n)
            if ti.type == T["F32"]:
                a = raw.view(np.float32).astype(np.float64)
            elif ti.type == T["F16"]:
                a = raw.view(np.float16).astype(np.float64)
            elif ti.type == T["BF16"]:
                a = from_bf16(raw.view(np.uint16)).astype(np.float64)
            elif ti.type in NP:
                a = raw.view(NP[ti.type])
            else:
                res.append(raw)
                continue
            ne = list(ti.ne)
            res.append(a.reshape(ne[3], ne[2], ne[1], ne[0]))
        return res

    def close(self):
        for b in self.bufs:
            lib.backend_buffer_free(b)
        lib.free(self.ctx)
        lib.free(self.wctx)
