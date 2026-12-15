#include "kern.h"
#include <math.h>
void ref_tile(const int8_t *w, const int8_t *q, int32_t *r, int b) {
    for (int t = 0; t < b; t++)
        for (int u = 0; u < 8; u++) {
            int a = 0;
            for (int k = 0; k < 256; k++) {
                unsigned char byte = w[((k / 32) * 2 + ((k / 8) & 1)) * 64 + u * 8 + (k % 8)];
                int v = (byte >> ((k & 16) ? 4 : 0)) & 15;
                a += ((v ^ 8) - 8) * q[((k / 8) * b + t) * 8 + (k % 8)];
            }
            r[8 * t + u] = a * 16;
        }
}
int ref_key(const int8_t *p, const int8_t *q) {
    int a = 0;
    for (int j = 0; j < 128; j++)
        a += p[j] * q[j];
    return a;
}
void ref_norm(const float *x, float *y, int n) {
    double s = 0;
    for (int j = 0; j < n; j++)
        s += (double)x[j] * x[j];
    float d = 1 / sqrt(s / n + 1.e-6);
    for (int j = 0; j < n; j++)
        y[j] = x[j] * d;
}
