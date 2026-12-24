// Minimal repro: CPU mul_mat with a Q8_0 weight whose row length K is not a
// multiple of the block size (32). Expectation: either an error, or the
// product of the values that are actually stored. Prints max |error|.
#include "ggml.h"
#include "ggml-cpu.h"
#include <math.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <stdint.h>

static double run(int K, int M, int N) {
    struct ggml_init_params ip = { 64*1024*1024, NULL, false };
    struct ggml_context * ctx = ggml_init(ip);
    struct ggml_tensor * A = ggml_new_tensor_2d(ctx, GGML_TYPE_Q8_0, K, M);
    struct ggml_tensor * B = ggml_new_tensor_2d(ctx, GGML_TYPE_F32,  K, N);
    // Fill every stored Q8_0 block: scale d=1/64, quants q in [-8,8].
    const int nblk = K / 32;              // blocks the tensor's own stride holds
    srand(1);
    double * Aval = calloc((size_t)K*M, sizeof(double));
    for (int r = 0; r < M; r++) {
        uint8_t * row = (uint8_t *)A->data + r*A->nb[1];
        for (int b = 0; b < nblk; b++) {
            uint8_t * blk = row + b*34;
            ggml_fp16_t d = ggml_fp32_to_fp16(1.0f/64);
            memcpy(blk, &d, 2);
            for (int j = 0; j < 32; j++) {
                int8_t q = (int8_t)(rand()%17 - 8);
                blk[2+j] = (uint8_t)q;
                Aval[(size_t)r*K + b*32 + j] = q/64.0;
            }
        }
    }
    float * Bd = (float *)B->data;
    for (int i = 0; i < K*N; i++) Bd[i] = (float)((rand()%2001)-1000)/1000.0f;
    struct ggml_tensor * C = ggml_mul_mat(ctx, A, B);
    struct ggml_cgraph * g = ggml_new_graph(ctx);
    ggml_build_forward_expand(g, C);
    ggml_graph_compute_with_ctx(ctx, g, 1);
    double maxerr = 0;
    for (int n = 0; n < N; n++) for (int m = 0; m < M; m++) {
        double ref = 0;  // reference over the values actually stored
        for (int k = 0; k < nblk*32; k++) ref += Aval[(size_t)m*K+k]*Bd[n*K+k];
        double got = ((float *)C->data)[n*M + m];
        double e = fabs(got - ref); if (e > maxerr) maxerr = e;
    }
    printf("K=%3d  nb[1]=%zu  row_size=%zu  max|err|=%.4g\n", K, A->nb[1],
           ggml_row_size(GGML_TYPE_Q8_0, K), maxerr);
    free(Aval); ggml_free(ctx);
    return maxerr;
}
int main(void) {
    int Ks[] = {32, 33, 40, 63, 64, 65};
    for (unsigned i = 0; i < sizeof Ks/sizeof *Ks; i++) run(Ks[i], 8, 4);
    return 0;
}
