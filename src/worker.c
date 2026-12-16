#define _GNU_SOURCE
#include "kern.h"
#include <errno.h>
#include <inttypes.h>
#include <math.h>
#include <pthread.h>
#include <sched.h>
#include <signal.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/auxv.h>
#include <sys/mman.h>
#include <sys/prctl.h>
#include <sys/resource.h>
#include <time.h>
#include <unistd.h>
#ifdef __aarch64__
#include <asm/hwcap.h>
#endif
#define LIMIT 2
#define BUFFER_LIMIT (8u * 1024u * 1024u)
#define NEED(ok)                                                                                             \
    do {                                                                                                     \
        if (!(ok)) {                                                                                         \
            fprintf(stderr, "probe: %s at %d (errno %d)\n", #ok, __LINE__, errno);                           \
            exit(2);                                                                                         \
        }                                                                                                    \
    } while (0)
static uint64_t ns(void) {
    struct timespec t;
    clock_gettime(CLOCK_MONOTONIC_RAW, &t);
    return t.tv_sec * 1000000000ull + t.tv_nsec;
}
static unsigned hash32(unsigned x) {
    x ^= x >> 16;
    x *= 0x7feb352d;
    x ^= x >> 15;
    x *= 0x846ca68b;
    return x ^ (x >> 16);
}
static uint64_t digest(const void *p, size_t bytes) {
    const uint8_t *s = p;
    uint64_t z = 1469598103934665603ULL;
    for (size_t i = 0; i < bytes; i++)
        z = (z ^ s[i]) * 1099511628211ULL;
    return z;
}
static Kernel opts[6] = {{"ref", ref_tile, ref_key, ref_norm}};
static Kernel impl;
static int nopts = 1, vl = 0;
static void discover(void) {
#ifdef __aarch64__
    unsigned long a = getauxval(AT_HWCAP), b = getauxval(AT_HWCAP2);
    if (a & HWCAP_SVE) {
        int n = prctl(PR_SVE_GET_VL);
        if (n > 0)
            vl = (n & 65535) * 8;
    }
    if (a & HWCAP_ASIMDDP)
        opts[nopts++] = (Kernel){"neon", neon_tile, neon_key, neon_norm};
    if (vl && (b & HWCAP2_SVE2))
        opts[nopts++] = (Kernel){"sve2", sve_tile, sve_key, sve_norm};
    if (vl == 128 && (b & HWCAP2_SVE2))
        opts[nopts++] = (Kernel){"s128", s128_tile, s128_key, s128_norm};
    if (b & HWCAP2_I8MM)
        opts[nopts++] = (Kernel){"i8mm", mm_tile, NULL, NULL};
    if (vl == 128 && (b & HWCAP2_SVE2) && (b & HWCAP2_SVEI8MM))
        opts[nopts++] = (Kernel){"svmm", sm_tile, NULL, NULL};
#endif
}
static int check(void) {
    _Alignas(64) int8_t w[1024], q[2048];
    int32_t ref[64], got[64];
    float x[3072], u[3072], v[3072], worst = 0;
    int count = 0;
    for (int j = 0; j < 48; j++) {
        for (int i = 0; i < 1024; i++)
            w[i] = j == 0 ? -120 : j == 1 ? 119 : (int8_t)hash32(i + 3019 * j);
        for (int i = 0; i < 2048; i++)
            q[i] = j < 2 ? -128 : (int8_t)hash32(i + 1913 * j);
        for (int b = impl.key ? 1 : 2; b <= 8; b *= 2) {
            ref_tile(w, q, ref, b);
            impl.tile(w, q, got, b);
            NEED(!memcmp(ref, got, 32 * b));
            count += 8 * b;
        }
        if (impl.key) {
            NEED(impl.key(w, q) == ref_key(w, q));
            for (int i = 0; i < 3072; i++)
                x[i] = j ? (int8_t)hash32(i + 13 * j) / 17.f : 0;
            impl.norm(x, u, 3072);
            ref_norm(x, v, 3072);
            for (int i = 0; i < 3072; i++) {
                float e = fabsf(v[i] - u[i]);
                NEED(e < .0001f);
                if (e > worst)
                    worst = e;
            }
        }
    }
    printf("{\"ok\":true,\"integer\":%d,\"norm_max_abs\":%.9g}\n", count, worst);
    return 0;
}
static void pin(int c) {
    cpu_set_t s, a;
    CPU_ZERO(&s);
    CPU_SET(c, &s);
    NEED(!sched_setaffinity(0, sizeof s, &s));
    CPU_ZERO(&a);
    NEED(!sched_getaffinity(0, sizeof a, &a) && CPU_EQUAL(&a, &s));
}
// No application-level spin loops. Yield the idle pipeline stage to the OS.
typedef struct {
    pthread_barrier_t barrier;
    int n;
} Gate;
static void init_gate(Gate *g, int n) {
    g->n = n;
    if (n > 1)
        NEED(pthread_barrier_init(&g->barrier, NULL, n) == 0);
}
static inline void waitall(Gate *g) {
    if (g->n == 1)
        return;
    int r = pthread_barrier_wait(&g->barrier);
    NEED(!r || r == PTHREAD_BARRIER_SERIAL_THREAD);
}
typedef struct {
    void *addr;
    size_t bytes;
    int home;
} Region;
static Region reg[32];
static int nreg, cpus[LIMIT], home[2], nt, groups, parts, B, D, H, repeat, budget;
static size_t pagesz, bytes, allocated;
static int striped, stages, simult;
static Gate world, local[2];
static void *region(size_t len, int h, int record) {
    len = (len + pagesz - 1) / pagesz * pagesz;
    NEED(len > 0 && len <= BUFFER_LIMIT - allocated);
    allocated += len;
    char *p = mmap(NULL, len + pagesz * 2, PROT_NONE, MAP_PRIVATE | MAP_ANONYMOUS, -1, 0);
    NEED(p != MAP_FAILED);
    p += pagesz;
    NEED(!mprotect(p, len, PROT_READ | PROT_WRITE));
    madvise(p, len, MADV_NOHUGEPAGE);
    int inter = striped && record;
    for (int s = 0; s <= inter; s++) {
        pin(home[inter ? s : h]);
        for (size_t j = s * pagesz; j < len; j += pagesz * (inter + 1))
            *(volatile char *)(p + j) = 0;
    }
    if (record) {
        NEED(nreg < 32);
        reg[nreg++] = (Region){p, len, inter ? -1 : h};
    }
    return p;
}
static void placement(void) {
    FILE *f = fopen("/proc/self/numa_maps", "r");
    printf("[");
    for (int k = 0; k < nreg; k++) {
        Region r = reg[k];
        printf("%s{\"home\":%d,\"pages\":%zu,\"nodes\":{", k ? "," : "", r.home, r.bytes / pagesz);
        if (f) {
            rewind(f);
            char line[16384];
            while (fgets(line, sizeof line, f)) {
                char *e;
                uintptr_t addr = strtoull(line, &e, 16);
                if (addr != (uintptr_t)r.addr)
                    continue;
                char *q;
                int first = 1;
                while ((q = strstr(e, " N"))) {
                    int id;
                    long n;
                    e = q + 2;
                    if (sscanf(e, "%d=%ld", &id, &n) == 2) {
                        printf("%s\"%d\":%ld", first ? "" : ",", id, n);
                        first = 0;
                    }
                }
                break;
            }
        }
        printf("}}");
    }
    if (f)
        fclose(f);
    printf("]");
}
enum Op { MAT, READ, CHASE, PING, BARRIER, KQ, RMS, FFN };
static enum Op op;
static const char *names[] = {"mat", "read", "chase", "ping", "barrier", "kq", "rms", "ffn"};
typedef struct {
    int vec, rows;
    int8_t *w[2];
    _Float16 *sc[2];
} Weight;
static Weight mat[2][3];
static float *out[2], *ff[2], *up[2], *f32;
static int8_t *in[2], *hidden[2], *keys[2], *query[2];
static uint8_t *mem[2];
static uint64_t *chain;
typedef struct {
    _Alignas(128) volatile uint64_t value;
} Sink;
static Sink sink[LIMIT];
static void fill(uint8_t *p, size_t start, size_t n, unsigned seed) {
    for (size_t i = 0; i < n / 4; i++) {
        unsigned x = hash32(seed + (unsigned)((start >> 2) + i));
        memcpy(p + i * 4, &x, 4);
    }
}
static void weights(Weight *a, int n, int m, int stage, unsigned seed) {
    a->vec = n;
    a->rows = m;
    size_t count = (n / 256) * (m / 8) / parts;
    for (int g = 0; g < parts; g++) {
        int8_t *p = region(count * 1040, stages ? stage : g, 1);
        a->w[g] = p;
        a->sc[g] = (_Float16 *)(p + count * 1024);
        fill((uint8_t *)p, g * count * 1024, count * 1024, seed);
        for (size_t j = 0; j < count * 8; j++)
            a->sc[g][j] = (_Float16)(.001f * (1 + (hash32(g * count * 8 + j + seed) & 7)));
        bytes += count * 1040;
    }
}
static void setup(void) {
    switch (op) {
    case FFN:
    case MAT:
        for (int s = 0; s < (op == FFN ? 2 : 1); s++) {
            int h = stages ? s : 0;
            weights(&mat[s][0], D, H, s, 84731 + s);
            in[s] = region(D * B, h, 0);
            fill((uint8_t *)in[s], 0, D * B, 19 + s);
            out[s] = region(4 * B * (op == FFN ? D : H), h, 0);
            if (op == FFN) {
                weights(&mat[s][1], D, H, s, 3857 + s);
                weights(&mat[s][2], H, D, s, 343617 + s);
                ff[s] = region(H * B * 4, h, 0);
                up[s] = region(H * B * 4, h, 0);
                hidden[s] = region(H * B, h, 0);
            }
        }
        break;
    case READ:
        bytes = (size_t)D * 1024 * 1024;
        for (int g = 0; g < groups; g++) {
            mem[g] = region(bytes / groups, g, 1);
            fill(mem[g], g * bytes / groups, bytes / groups, 631);
        }
        break;
    case CHASE: {
        size_t n = (size_t)D * 1024 * 1024 / 64;
        bytes = n * 64;
        chain = region(bytes, 0, 1);
        for (size_t i = 1; i < n; i++) {
            size_t j = hash32((unsigned)i) % i;
            chain[8 * i] = chain[8 * j];
            chain[8 * j] = 8 * i;
        }
        break;
    }
    case PING:
        for (int g = 0; g < 2; g++) {
            if (D) {
                mem[g] = region(D, g, 1);
                fill(mem[g], 0, D, 333 + g);
            }
        }
        bytes = 2 * D;
        break;
    case KQ:
        bytes = (size_t)D * 8 * 128;
        for (int g = 0; g < groups; g++) {
            keys[g] = region(bytes / groups, g, 1);
            fill((uint8_t *)keys[g], g * bytes / groups, bytes / groups, 8111);
            query[g] = region(48 * B * 128, g, 0);
            fill((uint8_t *)query[g], 0, 48 * B * 128, 481);
        }
        out[0] = region(48 * B * D * 4, 0, 0);
        break;
    case RMS:
        bytes = D * B * 4;
        f32 = region(bytes, 0, 1);
        out[0] = region(bytes, 0, 0);
        for (int i = 0; i < D * B; i++)
            f32[i] = (int8_t)hash32(i) / 16.f;
        break;
    case BARRIER:
        break;
    }
}

static void gemm(const Weight *a, const int8_t *x, float *y, int id, int nth) {
    int ntiles = a->vec / 256, lanes = a->rows / (8 * parts);
    int g = id / (nth / parts), r = id % (nth / parts), n = nth / parts;
    for (int i = lanes * r / n; i < lanes * (r + 1) / n; i++) {
        float f[64] = {0};
        int32_t z[64];
        for (int j = 0; j < ntiles; j++) {
            int idx = i * ntiles + j;
            impl.tile(a->w[g] + 1024 * idx, x + 256 * B * j, z, B);
            const _Float16 *scale = a->sc[g] + 8 * idx;
            for (int u = 0; u < 8; u++) {
                float d = (float)scale[u] * (1.f / (16 * 64));
                for (int t = 0; t < B; t++)
                    f[t * 8 + u] += d * z[t * 8 + u];
            }
        }
        memcpy(y + (g * lanes + i) * B * 8, f, B * 8 * 4);
    }
}
static float *linkbuf[2][2];
static inline int8_t cv(float f) { return f > 127 ? 127 : f < -127 ? -127 : (int8_t)lrintf(f); }
static void block(int s, int slot, int id, Gate *gate) {
    int nth = gate->n;
    int l = D * B * id / nth, r = D * B * (id + 1) / nth;
    const float *src = linkbuf[1 - s][slot];
    float *dst = linkbuf[s][slot];
    for (int j = l; j < r; j++)
        in[s][j] = cv(src[j] * 32.f);
    waitall(gate);
    gemm(&mat[s][0], in[s], ff[s], id, nth);
    gemm(&mat[s][1], in[s], up[s], id, nth);
    waitall(gate);
    for (int j = H * B * id / nth; j < H * B * (id + 1) / nth; j++) {
        float x = ff[s][j];
        hidden[s][j] = cv(48.f * x * up[s][j] / (1.f + expf(-x)));
    }
    waitall(gate);
    gemm(&mat[s][2], hidden[s], dst, id, nth);
    waitall(gate);
    for (int j = l; j < r; j++)
        dst[j] += in[s][j] / 32.f;
    waitall(gate);
}
static uint64_t sumline(const uint64_t *v, size_t n) {
    uint64_t a = 0, b = 0, c = 0, d = 0;
    size_t i = 0;
    for (; i + 4 <= n; i += 4) {
        a += v[i];
        b += v[i + 1];
        c += v[i + 2];
        d += v[i + 3];
    }
    for (; i < n; i++)
        a += v[i];
    return a + b + c + d;
}
// Two blocking handoffs. This deliberately includes the scheduler wake-up cost.
static void roundtrip(int rank, int num) {
    uint8_t *dst = mem[rank], *src = mem[1 - rank];
    unsigned v = 0;
    for (int k = 0; k < num; k++) {
        if (!rank && D)
            dst[0] = (uint8_t)k;
        waitall(&world);
        if (rank && D) {
            memcpy(dst, src, D);
            v += dst[k % D];
        }
        waitall(&world);
        if (!rank && D) {
            memcpy(dst, src, D);
            v += dst[k % D];
        }
    }
    sink[rank].value = v;
}
static void work(int id, int n) {
    int per = nt / groups, g = id / per, l = id % per;
    if (op == PING) {
        roundtrip(id, n);
        return;
    }
    for (int it = 0; it < n; it++) {
        switch (op) {
        case MAT:
            gemm(&mat[0][0], in[0], out[0], id, nt);
            break;
        case READ: {
            size_t w = bytes / groups / 8, start = w * l / per;
            sink[id].value = sumline((uint64_t *)mem[g] + start, w * (l + 1) / per - start);
            break;
        }
        case CHASE: {
            uint64_t p = sink[0].value;
            for (int i = 0; i < 8192; i++)
                p = chain[p];
            sink[0].value = p;
            break;
        }
        case KQ: {
            int heads = 48 * B / groups;
            for (int j = heads * l / per; j < heads * (l + 1) / per; j++) {
                int index = j + g * heads;
                const int8_t *restrict a = query[g] + index * 128, *restrict data =
                                                                       keys[g] + (j / (6 * B)) * D * 128;
                float *y = out[0] + index * D;
                for (int k = 0; k < D; k++)
                    y[k] = impl.key(a, data + k * 128) * (1.f / 4096);
            }
            break;
        }
        case RMS:
            for (int j = id; j < B; j += nt)
                impl.norm(f32 + j * D, out[0] + j * D, D);
            break;
        case BARRIER:
            waitall(&world);
            continue;
        case FFN:
            if (!stages) {
                block(0, 0, id, &world);
                block(1, 0, id, &world);
            } else if (simult) {
                static _Thread_local int phase;
                block(g, phase ^ g, l, &local[g]);
                phase ^= 1;
                waitall(&world);
            } else {
                if (!g)
                    block(0, 0, l, &local[0]);
                waitall(&world);
                if (g)
                    block(1, 0, l, &local[1]);
                waitall(&world);
            }
            continue;
        default:
            abort();
        }
        if (nt > 1)
            waitall(&world);
    }
}
static int count, cmd, ready;
static uint64_t validation;
static void *worker(void *ptr) {
    int id = (intptr_t)ptr;
    pin(cpus[id]);
    waitall(&world);
    if (simult) {
        // Fill stream 1 at stage A before the first steady-state tick.
        if (id < nt / 2)
            block(0, 1, id, &local[0]);
        waitall(&world);
    }
    if (!id) {
        printf("{\"bytes\":%zu,\"page_size\":%zu,\"start\":", bytes, pagesz);
        placement();
        printf(",\"samples_ns\":[");
    }
    waitall(&world);
    uint64_t t = ns();
    work(id, 1);
    waitall(&world);
    if (!id) {
        uint64_t dt = ns() - t;
        if (op == MAT)
            validation = digest(out[0], 4 * B * H);
        if (op == FFN)
            validation = digest(linkbuf[1][simult ? 1 : 0], D * B * 4);
        if (op == KQ)
            validation = digest(out[0], 4 * 48 * B * D);
        if (op == RMS)
            validation = digest(out[0], 4 * D * B);
        count = 1;
        cmd = (int)(dt ? dt : 1);
        ready = 0;
    }
    waitall(&world);
    // Use a pilot rather than timing process startup, page faults or thread creation.
    for (int step = 0; step < 7; step++) {
        if (!id) {
            int64_t mult = (int64_t)budget * 1000 / (cmd > 0 ? cmd : 1);
            if (mult < 1)
                mult = 1;
            if (mult > 32)
                mult = 32;
            int64_t k = count * mult;
            count = (int)(k > 4096 ? 4096 : k);
        }
        waitall(&world);
        int runs = count;
        t = ns();
        work(id, runs);
        waitall(&world);
        if (!id) {
            uint64_t dt = ns() - t;
            cmd = dt > 1000000000 ? 1000000000 : (int)dt;
            ready = dt >= (uint64_t)budget * 500 || runs == 4096;
        }
        waitall(&world);
        if (ready)
            break;
        waitall(&world);
    }
    for (int sample = 0; sample < repeat; sample++) {
        waitall(&world);
        t = ns();
        work(id, count);
        waitall(&world);
        if (!id) {
            uint64_t dt = ns() - t;
            printf("%s%.3f", sample ? "," : "", (double)dt / count / (op == CHASE ? 8192 : 1));
        }
    }
    waitall(&world);
    return NULL;
}
static int number(const char *s, int lo, int hi) {
    char *e;
    long v = strtol(s, &e, 10);
    NEED(*s && !*e && v >= lo && v <= hi);
    return (int)v;
}
int main(int argc, char **argv) {
    // Independent guardrails also apply when called without the Python runner.
    struct rlimit core = {0, 0};
    NEED(!setrlimit(RLIMIT_CORE, &core));
    struct rlimit cpu;
    NEED(!getrlimit(RLIMIT_CPU, &cpu));
    if (cpu.rlim_cur > 1)
        cpu.rlim_cur = 1;
    if (cpu.rlim_max > 1)
        cpu.rlim_max = 1;
    NEED(!setrlimit(RLIMIT_CPU, &cpu));
    signal(SIGALRM, SIG_DFL);
    alarm(2);
    NEED(argc >= 2);
    discover();
    if (!strcmp(argv[1], "info")) {
        printf("{\"vl\":%d,\"isa\":[", vl);
        for (int i = 0; i < nopts; i++)
            printf("%s\"%s\"", i ? "," : "", opts[i].name);
        printf("]}\n");
        return 0;
    }
    NEED(argc >= 3);
    for (int i = 0; i < nopts; i++)
        if (!strcmp(argv[2], opts[i].name))
            impl = opts[i];
    NEED(impl.tile);
    if (!strcmp(argv[1], "check"))
        return check();
    NEED(argc == 12);
    for (op = MAT; op <= FFN; op++)
        if (!strcmp(argv[1], names[op]))
            break;
    NEED(op <= FFN);
    B = number(argv[3], 1, 8);
    D = number(argv[4], 0, 1048576);
    H = number(argv[5], 0, 166144);
    for (char *s = strtok(argv[6], ","); s; s = strtok(NULL, ",")) {
        NEED(nt < LIMIT);
        int c = number(s, 0, CPU_SETSIZE - 1);
        for (int j = 0; j < nt; j++)
            NEED(cpus[j] != c);
        cpus[nt++] = c;
    }
    home[0] = number(argv[7], 0, CPU_SETSIZE - 1);
    home[1] = number(argv[8], 0, CPU_SETSIZE - 1);
    int mode = number(argv[9], 0, 4);
    groups = mode ? 2 : 1;
    striped = mode == 2;
    stages = mode >= 3;
    simult = mode == 4;
    parts = stages ? 1 : groups;
    repeat = number(argv[10], 1, 3);
    budget = number(argv[11], 1, 1000);
    NEED(nt >= groups && nt % groups == 0);
    NEED(!stages || op == FFN);
    if (op == MAT || op == FFN) {
        NEED(D >= 256 && D % 256 == 0 && D <= 16384 && H >= 16 && H % 16 == 0);
        NEED((int64_t)D * H <= (op == FFN ? 1572864 : 4194304));
        NEED(B == 2 || B == 4 || B == 8 || (B == 1 && impl.key));
    }
    if (op == FFN)
        NEED(H % 256 == 0 && H <= 16384);
    if (op == KQ)
        NEED(impl.key && D > 0 && D <= 512);
    if (op == RMS)
        NEED(impl.norm && D > 0 && D <= 4096 && D % 4 == 0);
    if (op == PING)
        NEED(nt == 2 && groups == 2 && D <= 98304 && D % 4 == 0);
    if (op == READ || op == CHASE)
        NEED(D > 0 && D <= 8);
    if (op == CHASE)
        NEED(nt == 1);
    pagesz = sysconf(_SC_PAGESIZE);
    init_gate(&world, nt);
    init_gate(&local[0], nt / groups);
    init_gate(&local[1], nt / groups);
    setup();
    if (op == FFN)
        for (int s = 0; s < 2; s++)
            for (int z = 0; z < 2; z++) {
                float *p = region(4 * D * B, stages ? s : 0, 0);
                linkbuf[s][z] = p;
                for (int i = 0; i < D * B; i++)
                    p[i] = (int8_t)hash32(i + 316) / 64.f;
            }
    pthread_t tid[LIMIT];
    for (int i = 1; i < nt; i++)
        NEED(!pthread_create(tid + i, NULL, worker, (void *)(intptr_t)i));
    worker(NULL);
    for (int i = 1; i < nt; i++)
        pthread_join(tid[i], NULL);
    struct rusage ru;
    getrusage(RUSAGE_SELF, &ru);
    printf("],\"loops\":%d,\"hash\":\"%016" PRIx64 "\",\"rss_kib\":%ld,\"end\":", count, validation,
           ru.ru_maxrss);
    placement();
    printf(",\"mapped\":%zu,\"cpu_us\":%llu}\n", allocated,
           (unsigned long long)(ru.ru_utime.tv_sec + ru.ru_stime.tv_sec) * 1000000 + ru.ru_utime.tv_usec +
               ru.ru_stime.tv_usec);
    return 0;
}
