#include "kern.h"
// Matched instruction schedules for 128-bit targets. Never invoke SVE-I8MM at VL != 128.
#ifdef USE_SVE
#include <arm_sve.h>
typedef svint8_t V __attribute__((arm_sve_vector_bits(128)));
typedef svint32_t A __attribute__((arm_sve_vector_bits(128)));
#define LOAD(p) svld1_s8(svptrue_b8(), (p))
#define LO(v) svlsl_n_s8_x(svptrue_b8(), v, 4)
#define HI(v) svand_n_s8_x(svptrue_b8(), v, -16)
#define MUL svmmla_s32
#define STORE(p, v) svst1_s32(svptrue_b32(), p, v)
#define NAME sm_tile
#else
#include <arm_neon.h>
typedef int8x16_t V;
typedef int32x4_t A;
#define LOAD vld1q_s8
#define LO(v) vshlq_n_s8(v, 4)
#define HI(v) vandq_s8(v, vdupq_n_s8(-16))
#define MUL vmmlaq_s32
#define STORE vst1q_s32
#define NAME mm_tile
#endif
static inline __attribute__((always_inline)) void core(const int8_t *w, const int8_t *q, int32_t *r, int b) {
    A a[4][4] = {0};
    for (int j = 0; j < 16; j++) {
        V v[4];
        for (int c = 0; c < 4; c++)
            v[c] = LOAD(w + j * 64 + 16 * c);
        for (int s = 0; s < 2; s++) {
            V x[4];
            for (int t = 0; t < b / 2; t++)
                x[t] = LOAD(q + 8 * (b * (2 * j - (j & 1) + 2 * s) + 2 * t));
            for (int c = 0; c < 4; c++) {
                V z = s ? HI(v[c]) : LO(v[c]);
                for (int t = 0; t < b / 2; t++)
                    a[t][c] = MUL(a[t][c], x[t], z);
            }
        }
    }
    for (int t = 0; t < b / 2; t++)
        for (int c = 0; c < 4; c++) {
            int32_t f[4];
            STORE(f, a[t][c]);
            __builtin_memcpy(r + 16 * t + 2 * c, f, 8);
            __builtin_memcpy(r + 16 * t + 2 * c + 8, f + 2, 8);
        }
}
void NAME(const int8_t *w, const int8_t *q, int32_t *r, int b) {
    if (b == 8)
        core(w, q, r, 8);
    else if (b == 4)
        core(w, q, r, 4);
    else
        core(w, q, r, 2);
}
