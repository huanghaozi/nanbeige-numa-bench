#include "kern.h"
#include <math.h>
#ifdef USE_SVE
#include <arm_sve.h>
void sve_tile(const int8_t *w, const int8_t *q, int32_t *r, int b) {
    for (int o = 0; o < 64; o += svcntb()) {
        svbool_t p = svwhilelt_b8_s32(o, 64);
        for (int t = 0; t < b; t++) {
            svint32_t a = svdup_s32(0);
            for (int j = 0; j < 16; j++) {
                svint8_t x = svld1_s8(p, w + 64 * j + o);
                int at = 8 * (b * (j * 2 - (j & 1)) + t);
                svint8_t lo = svreinterpret_s8_s64(svdup_s64(*(const int64_t *)(q + at)));
                svint8_t hi = svreinterpret_s8_s64(svdup_s64(*(const int64_t *)(q + at + 16 * b)));
                a = svdot_s32(a, svlsl_n_s8_x(p, x, 4), lo);
                a = svdot_s32(a, svand_n_s8_x(p, x, -16), hi);
            }
            int32_t tmp[64];
            svst1_s32(svwhilelt_b32_s32(o / 4, 16), tmp, a);
            for (int u = 0; u < (int)svcntb() && u + o < 64; u += 8)
                r[8 * t + (o + u) / 8] = tmp[u / 4] + tmp[u / 4 + 1];
        }
    }
}
int sve_key(const int8_t *p, const int8_t *q) {
    svint32_t a = svdup_s32(0);
    for (int j = 0; j < 128; j += svcntb()) {
        svbool_t mask = svwhilelt_b8_s32(j, 128);
        a = svdot_s32(a, svld1_s8(mask, p + j), svld1_s8(mask, q + j));
    }
    return svaddv_s32(svptrue_b32(), a);
}
void sve_norm(const float *x, float *y, int n) {
    svfloat32_t a = svdup_f32(0.f);
    for (int i = 0; i < n; i += svcntw()) {
        svbool_t p = svwhilelt_b32_s32(i, n);
        svfloat32_t v = svld1_f32(p, x + i);
        a = svmla_f32_m(p, a, v, v);
    }
    float d = 1.f / sqrtf(svaddv_f32(svptrue_b32(), a) / n + 1.e-6f);
    for (int i = 0; i < n; i += svcntw()) {
        svbool_t p = svwhilelt_b32_s32(i, n);
        svst1_f32(p, y + i, svmul_n_f32_x(p, svld1_f32(p, x + i), d));
    }
}
#else
#include <arm_neon.h>
void neon_tile(const int8_t *w, const int8_t *q, int32_t *r, int b) {
    for (int t = 0; t < b; t++) {
        int32x4_t a[4] = {0};
        for (int j = 0; j < 16; j++) {
            int at = 8 * (b * (j * 2 - (j & 1)) + t);
            int8x16_t lo = vcombine_s8(vld1_s8(q + at), vld1_s8(q + at));
            int8x16_t hi = vcombine_s8(vld1_s8(q + at + 16 * b), vld1_s8(q + at + 16 * b));
            for (int i = 0; i < 4; i++) {
                int8x16_t v = vld1q_s8(w + 64 * j + 16 * i);
                a[i] = vdotq_s32(a[i], vshlq_n_s8(v, 4), lo);
                a[i] = vdotq_s32(a[i], vandq_s8(v, vdupq_n_s8(-16)), hi);
            }
        }
        vst1q_s32(r + t * 8, vpaddq_s32(a[0], a[1]));
        vst1q_s32(r + t * 8 + 4, vpaddq_s32(a[2], a[3]));
    }
}
int neon_key(const int8_t *p, const int8_t *q) {
    int32x4_t a = vdupq_n_s32(0), b = a;
    for (int j = 0; j < 128; j += 32) {
        a = vdotq_s32(a, vld1q_s8(p + j), vld1q_s8(q + j));
        b = vdotq_s32(b, vld1q_s8(p + j + 16), vld1q_s8(q + j + 16));
    }
    return vaddvq_s32(vaddq_s32(a, b));
}
void neon_norm(const float *x, float *y, int n) {
    float32x4_t a = vdupq_n_f32(0);
    for (int i = 0; i < n; i += 4) {
        float32x4_t v = vld1q_f32(x + i);
        a = vfmaq_f32(a, v, v);
    }
    float d = 1.f / sqrtf(vaddvq_f32(a) / n + 1.e-6f);
    for (int i = 0; i < n; i += 4)
        vst1q_f32(y + i, vmulq_n_f32(vld1q_f32(x + i), d));
}
#endif
