#ifndef VELO_FREESTANDING_H
#define VELO_FREESTANDING_H

/*
 * Velo Freestanding C99 Runtime Header (Phase 86 / Task 86.2)
 *
 * Strictly freestanding: depends ONLY on <stdint.h>, <stddef.h>, and <stdbool.h>.
 * Zero hosted libc includes (<stdio.h>, <stdlib.h>, <string.h>, <math.h>) and
 * zero OS allocator or syscall assumptions.
 */

#include <stdint.h>
#include <stddef.h>
#include <stdbool.h>

/* ============================================================================
 * Fixed-Width Primitive Aliases (matching runtime/velo_runtime.h)
 * ============================================================================ */
typedef int8_t    i8;
typedef int16_t   i16;
typedef int32_t   i32;
typedef int64_t   i64;
typedef uint8_t   u8;
typedef uint16_t  u16;
typedef uint32_t  u32;
typedef uint64_t  u64;
typedef float     f32;
typedef double    f64;
typedef size_t    usize;
typedef ptrdiff_t isize;

/* ============================================================================
 * Overrideable Kernel Panic Hook
 *
 * Kernel code may override `velo_kernel_panic` in one of two ways:
 *   1. Provide a strong `void velo_kernel_panic(const char* msg)` symbol in a
 *      linked object file (resolved via weak linkage on GCC/Clang).
 *   2. Define `VELO_KERNEL_PANIC_OVERRIDE` before including this header and
 *      supply a custom definition in the same translation unit.
 * ============================================================================ */
void velo_kernel_panic(const char* msg);

#ifndef VELO_KERNEL_PANIC_OVERRIDE
#if defined(__GNUC__) || defined(__clang__)
__attribute__((weak))
#endif
void velo_kernel_panic(const char* msg) {
    (void)msg;
    for (;;) {
#if (defined(__GNUC__) || defined(__clang__)) && (defined(__x86_64__) || defined(__i386__))
        __asm__ __volatile__("hlt");
#elif (defined(__GNUC__) || defined(__clang__)) && (defined(__aarch64__) || defined(__arm__))
        __asm__ __volatile__("wfi");
#elif (defined(__GNUC__) || defined(__clang__)) && defined(__riscv)
        __asm__ __volatile__("wfi");
#endif
    }
}
#endif

/* Host platform name for stdlib helpers (e.g. path_to_native):
 * freestanding targets have no host OS, so report "unknown"
 * (callers treat anything but "windows" as POSIX separators). */
#ifndef VELO_HOST_PLATFORM_DEFINED
#define VELO_HOST_PLATFORM_DEFINED
static inline const char* velo_host_platform(void) { return "unknown"; }
#endif

/* ============================================================================
 * Safe Mixed Signed vs Unsigned Integer Comparisons
 * ============================================================================ */
static inline bool velo_cmp_eq_s_u(int64_t a, uint64_t b) { return (a >= 0) && ((uint64_t)a == b); }
static inline bool velo_cmp_ne_s_u(int64_t a, uint64_t b) { return (a < 0) || ((uint64_t)a != b); }
static inline bool velo_cmp_lt_s_u(int64_t a, uint64_t b) { return (a < 0) || ((uint64_t)a < b); }
static inline bool velo_cmp_le_s_u(int64_t a, uint64_t b) { return (a < 0) || ((uint64_t)a <= b); }
static inline bool velo_cmp_gt_s_u(int64_t a, uint64_t b) { return (a > 0) && ((uint64_t)a > b); }
static inline bool velo_cmp_ge_s_u(int64_t a, uint64_t b) { return (a >= 0) && ((uint64_t)a >= b); }

static inline bool velo_cmp_eq_u_s(uint64_t a, int64_t b) { return (b >= 0) && (a == (uint64_t)b); }
static inline bool velo_cmp_ne_u_s(uint64_t a, int64_t b) { return (b < 0) || (a != (uint64_t)b); }
static inline bool velo_cmp_lt_u_s(uint64_t a, int64_t b) { return (b > 0) && (a < (uint64_t)b); }
static inline bool velo_cmp_le_u_s(uint64_t a, int64_t b) { return (b >= 0) && (a <= (uint64_t)b); }
static inline bool velo_cmp_gt_u_s(uint64_t a, int64_t b) { return (b < 0) || (a > (uint64_t)b); }
static inline bool velo_cmp_ge_u_s(uint64_t a, int64_t b) { return (b <= 0) || (a >= (uint64_t)b); }

/* ============================================================================
 * Overflow-Safe Integer Arithmetic & Division Guard Helpers
 * (Portable C99 — zero libgcc __mulodi4 or hosted abort dependencies)
 * ============================================================================ */
static inline bool velo_checked_add_u64(uint64_t a, uint64_t b, uint64_t* out) {
    if (!out || a > UINT64_MAX - b) return false;
    *out = a + b;
    return true;
}

static inline bool velo_checked_sub_u64(uint64_t a, uint64_t b, uint64_t* out) {
    if (!out || a < b) return false;
    *out = a - b;
    return true;
}

static inline bool velo_checked_mul_u64(uint64_t a, uint64_t b, uint64_t* out) {
    if (!out) return false;
    if (a == 0 || b == 0) {
        *out = 0;
        return true;
    }
    if (a > UINT64_MAX / b) return false;
    *out = a * b;
    return true;
}

static inline bool velo_checked_add_i64(int64_t a, int64_t b, int64_t* out) {
    if (!out) return false;
    if ((b > 0 && a > INT64_MAX - b) || (b < 0 && a < INT64_MIN - b)) return false;
    *out = a + b;
    return true;
}

static inline bool velo_checked_sub_i64(int64_t a, int64_t b, int64_t* out) {
    if (!out) return false;
    if ((b < 0 && a > INT64_MAX + b) || (b > 0 && a < INT64_MIN + b)) return false;
    *out = a - b;
    return true;
}

static inline bool velo_checked_mul_i64(int64_t a, int64_t b, int64_t* out) {
    if (!out) return false;
    if (a == 0 || b == 0) {
        *out = 0;
        return true;
    }
    if (a == INT64_MIN) {
        if (b == 1) {
            *out = INT64_MIN;
            return true;
        }
        return false;
    }
    if (b == INT64_MIN) {
        if (a == 1) {
            *out = INT64_MIN;
            return true;
        }
        return false;
    }
    bool neg = (a < 0) != (b < 0);
    uint64_t ua = a < 0 ? (uint64_t)(-a) : (uint64_t)a;
    uint64_t ub = b < 0 ? (uint64_t)(-b) : (uint64_t)b;
    uint64_t limit = (uint64_t)INT64_MAX + (neg ? 1ULL : 0ULL);
    if (ua > limit / ub) return false;
    uint64_t mag = ua * ub;
    if (!neg) {
        *out = (int64_t)mag;
    } else if (mag == (uint64_t)INT64_MAX + 1ULL) {
        *out = INT64_MIN;
    } else {
        *out = -(int64_t)mag;
    }
    return true;
}

static inline bool velo_checked_add_usize(size_t a, size_t b, size_t* out) {
    if (!out || a > SIZE_MAX - b) return false;
    *out = a + b;
    return true;
}

static inline bool velo_checked_sub_usize(size_t a, size_t b, size_t* out) {
    if (!out || a < b) return false;
    *out = a - b;
    return true;
}

static inline bool velo_checked_mul_usize(size_t a, size_t b, size_t* out) {
    if (!out) return false;
    if (a == 0 || b == 0) {
        *out = 0;
        return true;
    }
    if (a > SIZE_MAX / b) return false;
    *out = a * b;
    return true;
}

static inline bool velo_align_up_usize(size_t val, size_t align, size_t* out) {
    if (!out || align == 0 || (align & (align - 1)) != 0) return false;
    size_t mask = align - 1;
    if (val > SIZE_MAX - mask) return false;
    *out = (val + mask) & ~mask;
    return true;
}

static inline int64_t velo_div_guard_loc(int64_t b, const char* file, int line) {
    (void)file;
    (void)line;
    if (b == 0) {
        velo_kernel_panic("division by zero");
        return 1;
    }
    return b;
}

#define velo_div_guard(b) velo_div_guard_loc((int64_t)(b), __FILE__, __LINE__)

/* ============================================================================
 * Array & Range Bounds Checks
 * ============================================================================ */
static inline void velo_panic_range_step(int line, int col) {
    (void)line;
    (void)col;
    velo_kernel_panic("range loop step must be greater than zero");
}

static inline void velo_arr_oob(int64_t idx, size_t len) {
    (void)idx;
    (void)len;
    velo_kernel_panic("array index out of bounds");
}

static inline size_t velo_arr_idx(int64_t idx, size_t len) {
    if (idx < 0 || (uint64_t)idx >= (uint64_t)len) {
        velo_arr_oob(idx, len);
        return 0;
    }
    return (size_t)idx;
}

static inline size_t velo_bounds_check(size_t idx, size_t len) {
    if (idx >= len) {
        velo_kernel_panic("bounds check failed");
        return 0;
    }
    return idx;
}

/* ============================================================================
 * Freestanding Slice Types & Bounds-Checked Accessors
 * ============================================================================ */
typedef struct VeloSlice {
    const void* ptr;
    size_t len;
    size_t elem_size;
} VeloSlice;

typedef struct VeloMutSlice {
    void* ptr;
    size_t len;
    size_t elem_size;
} VeloMutSlice;

typedef struct VeloByteSlice {
    const uint8_t* ptr;
    size_t len;
} VeloByteSlice;

static inline VeloSlice velo_slice_make(const void* ptr, size_t len, size_t elem_size) {
    if ((len > 0 && ptr == NULL) || elem_size == 0) {
        velo_kernel_panic("invalid slice");
    }
    VeloSlice s;
    s.ptr = ptr;
    s.len = len;
    s.elem_size = elem_size;
    return s;
}

static inline VeloMutSlice velo_mut_slice_make(void* ptr, size_t len, size_t elem_size) {
    if ((len > 0 && ptr == NULL) || elem_size == 0) {
        velo_kernel_panic("invalid mutable slice");
    }
    VeloMutSlice s;
    s.ptr = ptr;
    s.len = len;
    s.elem_size = elem_size;
    return s;
}

static inline VeloByteSlice velo_byte_slice_make(const uint8_t* ptr, size_t len) {
    if (len > 0 && ptr == NULL) {
        velo_kernel_panic("invalid byte slice");
    }
    VeloByteSlice s;
    s.ptr = ptr;
    s.len = len;
    return s;
}

static inline const void* velo_slice_get(VeloSlice s, size_t idx) {
    if (s.ptr == NULL || s.elem_size == 0 || idx >= s.len) {
        velo_kernel_panic("slice index out of bounds");
        return NULL;
    }
    return (const void*)((const uint8_t*)s.ptr + idx * s.elem_size);
}

static inline void* velo_mut_slice_at(VeloMutSlice s, size_t idx) {
    if (s.ptr == NULL || s.elem_size == 0 || idx >= s.len) {
        velo_kernel_panic("mutable slice index out of bounds");
        return NULL;
    }
    return (void*)((uint8_t*)s.ptr + idx * s.elem_size);
}

static inline uint8_t velo_byte_slice_get(VeloByteSlice s, size_t idx) {
    if (s.ptr == NULL || idx >= s.len) {
        velo_kernel_panic("byte slice index out of bounds");
        return 0;
    }
    return s.ptr[idx];
}

static inline VeloSlice velo_slice_sub(VeloSlice s, size_t start, size_t end) {
    if (start > end || end > s.len || (end > start && s.ptr == NULL) || s.elem_size == 0) {
        velo_kernel_panic("subslice range out of bounds");
    }
    VeloSlice out;
    out.ptr = (s.ptr != NULL && end > start)
        ? (const void*)((const uint8_t*)s.ptr + start * s.elem_size)
        : s.ptr;
    out.len = end - start;
    out.elem_size = s.elem_size;
    return out;
}

static inline VeloByteSlice velo_byte_slice_sub(VeloByteSlice s, size_t start, size_t end) {
    if (start > end || end > s.len || (end > start && s.ptr == NULL)) {
        velo_kernel_panic("byte subslice range out of bounds");
    }
    VeloByteSlice out;
    out.ptr = (s.ptr != NULL && end > start) ? (s.ptr + start) : s.ptr;
    out.len = end - start;
    return out;
}

/* ============================================================================
 * Freestanding String & Raw Memory Primitives (zero <string.h> dependency)
 * ============================================================================ */
static inline size_t velo_str_len(const char* s) {
    if (!s) {
        velo_kernel_panic("velo_str_len got null string");
        return 0;
    }
    size_t n = 0;
    while (s[n] != '\0') {
        n++;
    }
    return n;
}

static inline int velo_freestanding_strcmp(const char* a, const char* b) {
    if (a == b) return 0;
    if (!a) return -1;
    if (!b) return 1;
    while (*a != '\0' && *a == *b) {
        a++;
        b++;
    }
    return (int)(unsigned char)(*a) - (int)(unsigned char)(*b);
}

static inline bool velo_str_eq(const char* a, const char* b) {
    if (a == b) return true;
    if (!a || !b) return false;
    return velo_freestanding_strcmp(a, b) == 0;
}

static inline bool velo_str_neq(const char* a, const char* b) {
    return !velo_str_eq(a, b);
}

static inline void* velo_freestanding_memcpy(void* dest, const void* src, size_t n) {
    uint8_t* d = (uint8_t*)dest;
    const uint8_t* s = (const uint8_t*)src;
    for (size_t i = 0; i < n; i++) {
        d[i] = s[i];
    }
    return dest;
}

static inline void* velo_freestanding_memmove(void* dest, const void* src, size_t n) {
    uint8_t* d = (uint8_t*)dest;
    const uint8_t* s = (const uint8_t*)src;
    if (n == 0 || d == s) return dest;
    if ((uintptr_t)d < (uintptr_t)s) {
        for (size_t i = 0; i < n; i++) {
            d[i] = s[i];
        }
    } else {
        for (size_t i = n; i > 0; i--) {
            d[i - 1] = s[i - 1];
        }
    }
    return dest;
}

static inline void* velo_freestanding_memset(void* dest, int val, size_t n) {
    uint8_t* d = (uint8_t*)dest;
    uint8_t byte_val = (uint8_t)(val & 0xFF);
    for (size_t i = 0; i < n; i++) {
        d[i] = byte_val;
    }
    return dest;
}

/* ============================================================================
 * Static / Physical-Buffer Zone Arenas (Task 86.6: zero OS allocator)
 * ============================================================================ */
#define VELO_ZONE_WM_INLINE 32

typedef struct VeloZoneWatermark {
    size_t primary_offset;
} VeloZoneWatermark;

typedef struct VeloZoneArena {
    uint8_t*          base;
    size_t            cap;
    size_t            offset;
    size_t            wm_count;
    VeloZoneWatermark wm_inline[VELO_ZONE_WM_INLINE];
} VeloZoneArena;

typedef VeloZoneArena* VeloAllocator;

#if defined(__GNUC__) || defined(__clang__)
__attribute__((weak))
#endif
VeloZoneArena* g_velo_fs_zone_active = NULL;

static inline VeloZoneArena* velo_zone_active(void) {
    if (!g_velo_fs_zone_active) {
        velo_kernel_panic("no active buffer-backed zone arena");
        return NULL;
    }
    return g_velo_fs_zone_active;
}

static inline VeloZoneArena* velo_zone_enter_arena(VeloZoneArena* a) {
    if (!a) {
        velo_kernel_panic("cannot enter null zone arena");
        return NULL;
    }
    VeloZoneArena* prev = g_velo_fs_zone_active;
    g_velo_fs_zone_active = a;
    return prev;
}

static inline VeloZoneArena* velo_zone_enter_buffer(VeloZoneArena* a, void* buf, size_t cap) {
    if (!a || !buf) {
        velo_kernel_panic("zone buffer cannot be null");
        return NULL;
    }
    if (cap == 0) {
        velo_kernel_panic("zone buffer capacity must be > 0");
        return NULL;
    }
    a->base = (uint8_t*)buf;
    a->cap = cap;
    a->offset = 0;
    a->wm_count = 0;
    return velo_zone_enter_arena(a);
}

static inline void velo_zone_leave_arena(VeloZoneArena* prev) {
    g_velo_fs_zone_active = prev;
}

static inline size_t velo_zone_push(void) {
    VeloZoneArena* z = velo_zone_active();
    if (!z) return 0;
    if (z->wm_count >= VELO_ZONE_WM_INLINE) {
        velo_kernel_panic("freestanding zone watermark stack overflow");
        return 0;
    }
    z->wm_inline[z->wm_count].primary_offset = z->offset;
    z->wm_count++;
    return z->wm_count;
}

static inline void velo_zone_pop(size_t watermark) {
    VeloZoneArena* z = g_velo_fs_zone_active;
    if (!z) return;
    if (watermark > 0 && watermark <= z->wm_count) {
        size_t idx = watermark - 1;
        z->offset = z->wm_inline[idx].primary_offset;
        z->wm_count = idx;
    } else if (watermark > z->wm_count) {
        velo_kernel_panic("invalid zone watermark pop");
    }
}

static inline void* velo_alloc_with(VeloAllocator a, size_t size, size_t count) {
    if (!a) {
        velo_kernel_panic("no active buffer-backed zone arena");
        return NULL;
    }
    size_t total = 0;
    size_t aligned = 0;
    if (!velo_checked_mul_usize(size, count, &total) || !velo_align_up_usize(total, 8, &aligned)) {
        velo_kernel_panic("allocation size overflow");
        return NULL;
    }
    if (a->offset > a->cap || aligned > a->cap - a->offset) {
        velo_kernel_panic("buffer zone out of memory");
        return NULL;
    }
    void* ptr = (void*)&a->base[a->offset];
    a->offset += aligned;
    velo_freestanding_memset(ptr, 0, aligned);
    return ptr;
}

static inline void* velo_mem_alloc(size_t size, size_t count) {
    VeloZoneArena* z = velo_zone_active();
    if (!z) return NULL;
    return velo_alloc_with(z, size, count);
}

static inline size_t velo_mem_used(void) {
    if (!g_velo_fs_zone_active) return 0;
    return g_velo_fs_zone_active->offset;
}

static inline size_t velo_alloc_used(VeloAllocator a) {
    return a ? a->offset : 0;
}

/* Under -ffreestanding (__STDC_HOSTED__ == 0), map standard C99 string/memory
 * calls emitted by Velo codegen (strcmp, strlen, memcpy, memmove, memset) onto
 * our standalone freestanding helpers so kernels link cleanly with -nostdlib. */
#if defined(__STDC_HOSTED__) && (__STDC_HOSTED__ == 0)
#ifndef strcmp
#define strcmp(a, b) velo_freestanding_strcmp((a), (b))
#endif
#ifndef strlen
#define strlen(s) velo_str_len((s))
#endif
#ifndef memcpy
#define memcpy(d, s, n) velo_freestanding_memcpy((d), (s), (n))
#endif
#ifndef memmove
#define memmove(d, s, n) velo_freestanding_memmove((d), (s), (n))
#endif
#ifndef memset
#define memset(d, v, n) velo_freestanding_memset((d), (v), (n))
#endif
#endif

static inline bool velo_mem_overlaps(const void* a, const void* b, long long len_a, long long len_b) {
    if (!a || !b || len_a <= 0 || len_b <= 0) return false;
    uintptr_t ua = (uintptr_t)a;
    uintptr_t ub = (uintptr_t)b;
    if (ua <= ub) {
        return (ub - ua) < (size_t)len_a;
    }
    return (ua - ub) < (size_t)len_b;
}

static inline void velo_byte_copy(void* dest, const void* src, long long count) {
    if (count < 0) {
        velo_kernel_panic("mem.copy negative byte count");
        return;
    }
    if (count == 0) return;
    if (!dest || !src) {
        velo_kernel_panic("mem.copy null pointer");
        return;
    }
    if (velo_mem_overlaps(dest, src, count, count)) {
        velo_kernel_panic("mem.copy source and destination overlap");
        return;
    }
    velo_freestanding_memcpy(dest, src, (size_t)count);
}

static inline void velo_byte_move(void* dest, const void* src, long long count) {
    if (count < 0) {
        velo_kernel_panic("mem.move negative byte count");
        return;
    }
    if (count == 0 || dest == src) return;
    if (!dest || !src) {
        velo_kernel_panic("mem.move null pointer");
        return;
    }
    velo_freestanding_memmove(dest, src, (size_t)count);
}

static inline void velo_byte_set(void* dest, int val, long long count) {
    if (count < 0) {
        velo_kernel_panic("mem.set negative byte count");
        return;
    }
    if (count == 0) return;
    if (!dest) {
        velo_kernel_panic("mem.set null pointer");
        return;
    }
    velo_freestanding_memset(dest, val, (size_t)count);
}

/* ============================================================================
 * Assertions & Optional Types (?T)
 * ============================================================================ */
static inline void velo_assert_fail(const char* expr_str, const char* file, int line, const char* msg) {
    (void)file;
    (void)line;
    if (msg && msg[0] != '\0') {
        velo_kernel_panic(msg);
    } else if (expr_str && expr_str[0] != '\0') {
        velo_kernel_panic(expr_str);
    } else {
        velo_kernel_panic("assertion failed");
    }
}

#define velo_assert(cond, file, line, msg) do { \
    if (!(cond)) { \
        velo_assert_fail(#cond, file, line, msg); \
    } \
} while (0)

typedef struct { bool has; int8_t val; } _Velo_Opt_i8;
typedef struct { bool has; int16_t val; } _Velo_Opt_i16;
typedef struct { bool has; int32_t val; } _Velo_Opt_i32;
typedef struct { bool has; int64_t val; } _Velo_Opt_i64;
typedef struct { bool has; uint8_t val; } _Velo_Opt_u8;
typedef struct { bool has; uint16_t val; } _Velo_Opt_u16;
typedef struct { bool has; uint32_t val; } _Velo_Opt_u32;
typedef struct { bool has; uint64_t val; } _Velo_Opt_u64;
typedef struct { bool has; float val; } _Velo_Opt_f32;
typedef struct { bool has; double val; } _Velo_Opt_f64;
typedef struct { bool has; bool val; } _Velo_Opt_bool;
typedef struct { bool has; size_t val; } _Velo_Opt_usize;
typedef struct { bool has; ptrdiff_t val; } _Velo_Opt_isize;

static inline void* velo_opt_unwrap_ptr(const void* ptr, const char* file, int line, int col) {
    (void)file;
    (void)line;
    (void)col;
    if (!ptr) {
        velo_kernel_panic("unexpected null unwrap");
        return NULL;
    }
    return (void*)ptr;
}

static inline void* velo_opt_coalesce_ptr(const void* ptr, const void* fallback) {
    return ptr ? (void*)ptr : (void*)fallback;
}

#define VELO_DEFINE_OPT_UNWRAP_(VNAME, CTYPE, STYPE) \
static inline CTYPE velo_opt_unwrap_##VNAME(STYPE opt, const char* file, int line, int col) { \
    (void)file; \
    (void)line; \
    (void)col; \
    if (!opt.has) { \
        velo_kernel_panic("unexpected null unwrap"); \
        return (CTYPE)0; \
    } \
    return opt.val; \
}

VELO_DEFINE_OPT_UNWRAP_(i8,    int8_t,    _Velo_Opt_i8)
VELO_DEFINE_OPT_UNWRAP_(i16,   int16_t,   _Velo_Opt_i16)
VELO_DEFINE_OPT_UNWRAP_(i32,   int32_t,   _Velo_Opt_i32)
VELO_DEFINE_OPT_UNWRAP_(i64,   int64_t,   _Velo_Opt_i64)
VELO_DEFINE_OPT_UNWRAP_(u8,    uint8_t,   _Velo_Opt_u8)
VELO_DEFINE_OPT_UNWRAP_(u16,   uint16_t,  _Velo_Opt_u16)
VELO_DEFINE_OPT_UNWRAP_(u32,   uint32_t,  _Velo_Opt_u32)
VELO_DEFINE_OPT_UNWRAP_(u64,   uint64_t,  _Velo_Opt_u64)
VELO_DEFINE_OPT_UNWRAP_(f32,   float,     _Velo_Opt_f32)
VELO_DEFINE_OPT_UNWRAP_(f64,   double,    _Velo_Opt_f64)
VELO_DEFINE_OPT_UNWRAP_(bool,  bool,      _Velo_Opt_bool)
VELO_DEFINE_OPT_UNWRAP_(usize, size_t,    _Velo_Opt_usize)
VELO_DEFINE_OPT_UNWRAP_(isize, ptrdiff_t, _Velo_Opt_isize)

#undef VELO_DEFINE_OPT_UNWRAP_

#endif /* VELO_FREESTANDING_H */
