#include <cstdint>
#include <cstring>
#include <cstdio>
#include <vector>
#include <algorithm>
#include <type_traits>
namespace onnxruntime { enum class endian{little, big, native=little}; struct MLFloat16 { float v; MLFloat16(float f=0):v(f){} operator float() const {return v;} MLFloat16 operator-() const {return MLFloat16(-v);} };
inline MLFloat16 operator*(MLFloat16 a, MLFloat16 b){return MLFloat16(a.v*b.v);} }
using namespace onnxruntime;
#include KERNEL
// args: N K bs ; stdin: q bytes (N*kb*bs/2), scales (N*kb floats), zp bytes (N*ceil(kb/2)), g_idx (kb*bs ints); stdout: N*K floats
int main(int argc, char** argv) {
  int N = atoi(argv[1]), K = atoi(argv[2]), bs = atoi(argv[3]); int kb = (K + bs - 1) / bs;
  std::vector<uint8_t> q(N * kb * bs / 2 + 4); std::vector<float> s(N * kb); std::vector<uint8_t> zp(N * ((kb + 1) / 2)); std::vector<int32_t> g(kb * bs);
  fread(q.data(), 1, N * kb * bs / 2, stdin); fread(s.data(), 4, s.size(), stdin); fread(zp.data(), 1, zp.size(), stdin); fread(g.data(), 4, g.size(), stdin);
  std::vector<float> out(N * K, -999.f);
  int groups_per_threadblock = 256 * 8 / bs; int total_groups = N * kb; int blocks = (total_groups + groups_per_threadblock - 1) / groups_per_threadblock;
  for (int b = 0; b < blocks; b++) for (int j = 0; j < 256; j++)
    Dequantize4BitsKernelReOrder<float, uint8_t>(out.data(), q.data(), s.data(), zp.data(), g.data(), bs, groups_per_threadblock, total_groups, N, K, b, j);
  fwrite(out.data(), 4, out.size(), stdout);
}
