#pragma once
#include <stdint.h>
// One Flat8 payload: 8 output channels x 256 inputs, signed nibbles.
// 16 planes, each plane 8 rows x 8 bytes. Activation order [32][B][8].
// r[B][8] receives 16 * the integer inner products (no rounding).
typedef void (*tile_fn)(const int8_t *, const int8_t *, int32_t *, int);
typedef int (*key_fn)(const int8_t *, const int8_t *);
typedef void (*norm_fn)(const float *, float *, int);
typedef struct {
    const char *name;
    tile_fn tile;
    key_fn key;
    norm_fn norm;
} Kernel;
#define DECL(x)                                                                                              \
    void x##_tile(const int8_t *, const int8_t *, int32_t *, int);                                           \
    int x##_key(const int8_t *, const int8_t *);                                                             \
    void x##_norm(const float *, float *, int)
DECL(ref);
DECL(neon);
DECL(sve);
DECL(mm);
DECL(sm);
DECL(s128);
