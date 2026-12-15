#include "kern.h"
#include <arm_sve.h>
#include <math.h>
typedef svint32_t I __attribute__((arm_sve_vector_bits(128)));
void s128_tile(const int8_t *w, const int8_t *q, int32_t *r, int b) {
    svbool_t p = svptrue_b8();
    for (int t = 0; t < b; t++) {
        I a[4] = {0};
        for (int j = 0; j < 16; j++) {
            int at = 8 * (b * (j * 2 - (j & 1)) + t);
            svint8_t lo = svreinterpret_s8_s64(svdup_s64(*(const int64_t *)(q + at)));
            svint8_t hi = svreinterpret_s8_s64(svdup_s64(*(const int64_t *)(q + at + 16 * b)));
            for (int i = 0; i < 4; i++) {
                svint8_t v = svld1_s8(p, w + 64 * j + 16 * i);
                a[i] = svdot_s32(a[i], svlsl_n_s8_x(p, v, 4), lo);
                a[i] = svdot_s32(a[i], svand_n_s8_x(p, v, -16), hi);
            }
        }
        // SVE2 ADDP interleaves the two sources, unlike NEON ADDP.
        const uint32_t order[4] = {0, 2, 1, 3};
        svuint32_t perm = svld1_u32(p, order);
        svst1_s32(p, r + t * 8, svtbl_s32(svaddp_s32_x(p, a[0], a[1]), perm));
        svst1_s32(p, r + t * 8 + 4, svtbl_s32(svaddp_s32_x(p, a[2], a[3]), perm));
    }
}
int s128_key(const int8_t *p, const int8_t *q) {
    svbool_t pg = svptrue_b8();
    svint32_t a = svdup_s32(0), b = a;
    for (int j = 0; j < 128; j += 32) {
        a = svdot_s32(a, svld1_s8(pg, p + j), svld1_s8(pg, q + j));
        b = svdot_s32(b, svld1_s8(pg, p + j + 16), svld1_s8(pg, q + j + 16));
    }
    return svaddv_s32(pg, svadd_s32_x(pg, a, b));
}
void s128_norm(const float *x, float *y, int n) {
    svbool_t p = svptrue_b32();
    svfloat32_t a = svdup_f32(0);
    for (int j = 0; j < n; j += 4) {
        svfloat32_t z = svld1_f32(p, x + j);
        a = svmla_f32_x(p, a, z, z);
    }
    float d = 1.f / sqrtf(svaddv_f32(p, a) / n + 1.e-6f);
    for (int j = 0; j < n; j += 4)
        svst1_f32(p, y + j, svmul_n_f32_x(p, svld1_f32(p, x + j), d));
}
