// Converts every 61st float32 bit pattern (~70M values) with the ORT float8 constructors, both saturate modes,
// and writes the 8 result bytes per value to stdout. Compiled against stub common headers (see run.sh).
#include <cstdio>
#include <cstdint>
#include <cstring>
#include "core/common/float8.h"
using namespace onnxruntime;
int main() {
  static uint8_t buf[8 * 4096]; size_t n = 0;
  for (uint64_t b = 0; b < 0x100000000ull; b += 61) {
    uint32_t u = (uint32_t)b; float v; memcpy(&v, &u, 4);
    uint8_t r[8] = {Float8E4M3FN(v, true).val, Float8E4M3FN(v, false).val, Float8E5M2(v, true).val, Float8E5M2(v, false).val,
                    Float8E4M3FNUZ(v, true).val, Float8E4M3FNUZ(v, false).val, Float8E5M2FNUZ(v, true).val, Float8E5M2FNUZ(v, false).val};
    memcpy(buf + n, r, 8); n += 8;
    if (n == sizeof(buf)) { fwrite(buf, 1, n, stdout); n = 0; }
  }
  fwrite(buf, 1, n, stdout);
}
