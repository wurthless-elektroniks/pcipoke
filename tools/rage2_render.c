/* rage2_render.c - draws what a RAGE II+DVD or RAGE IIC draws, from the register writes alone.
 * Built and run by rage2_render.py; checked against the cards by macrun_replay.py. The rules are written up in
 * yosemite-slop, atirage/rage2dvd-hardware.md.
 *
 *   rage2_render STREAM OUT CARD [START]
 *     STREAM  records of two u32 (little-endian): register offset and value; or, with bit 31 of the first set, a VRAM
 *             address and the byte written there. Byte-wide register writes aren't handled.
 *     OUT     the 4 MB of VRAM afterwards (it starts out 0)
 *     CARD    0 RAGE II+DVD, 1 RAGE IIC: they differ in the blender's source factors 6 and 7 only
 *     START   4 MB of VRAM to start from (else 0)
 *   prints: 3D pixels walked, 1 if a CL8 texture was drawn, 1 if a blend read VRAM from 3 MB on, pixels that read a
 *           texel past their level's texels (a map whose short side has run out: what lies there decides them)
 *
 * What it knows: 2D fills, VRAM copies left to right and host data, as the Mac OS driver uses them; trapezoids and lines,
 * shaded or textured, Z, alpha mask, colour compare, the four light functions, fog, blending, dithering, DP_MIX. Not:
 * trajectories and patterns, the front-end scaler. A CL8 texture shows the entries written to TEX_PALETTE, which on the
 * card takes DAC_CNTL bit 11.
 */
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>


enum { VRAM = 4 << 20 };
static uint8_t vram[VRAM + 4];
static uint32_t regs[256], palette[256];
#define REG(offset) regs[(offset) >> 2]

enum {
    DST_OFF_PITCH = 0x100, DST_Y_X = 0x10c, DST_HEIGHT_WIDTH = 0x118, DST_BRES_LNTH = 0x120, DST_BRES_ERR = 0x124,
    DST_BRES_INC = 0x128, DST_BRES_DEC = 0x12c, DST_CNTL = 0x130, DST_Y_X_3D = 0x134, TRAIL_BRES_ERR = 0x138,
    TRAIL_BRES_INC = 0x13c, TRAIL_BRES_DEC = 0x140, Z_OFF_PITCH = 0x148, Z_CNTL = 0x14c, SRC_OFF_PITCH = 0x180,
    SRC_Y_X = 0x18c, TEX_0_OFF = 0x1c0, SCALE_3D_CNTL = 0x1fc, HOST_DATA0 = 0x200, HOST_DATA7 = 0x21c,
    SC_LEFT_RIGHT = 0x2a8, SC_TOP_BOTTOM = 0x2b4, DP_FRGD_CLR = 0x2c4, DP_WRITE_MASK = 0x2c8, DP_PIX_WIDTH = 0x2d0,
    DP_MIX = 0x2d4, DP_SRC = 0x2d8, CLR_CMP_CLR = 0x300, CLR_CMP_MASK = 0x304, CLR_CMP_CNTL = 0x308, S_REGS = 0x340, T_REGS = 0x358, TEX_SIZE_PITCH = 0x370, TEX_PALETTE = 0x37c,
    Z_X_INC = 0x3e4, Z_Y_INC = 0x3e8, Z_START = 0x3ec
};
static const int COLOUR[4][3] = {{0x3c0, 0x3c4, 0x3c8}, {0x3cc, 0x3d0, 0x3d4}, {0x3d8, 0x3dc, 0x3e0}, {0x3f0, 0x3f4, 0x3f8}};
enum { CL8 = 2, ARGB1555 = 3, RGB565 = 4, ARGB8888 = 6, ARGB4444 = 15 };

static int iic;
static int carry[3];                    /* the dither carry: one per channel, for everything drawn */
static int trail_x;
static int saw_cl8, read_above;
static long walked, read_outside;

static int sext(uint32_t v, int bits)
{
    v &= (1u << bits) - 1;
    return v >> (bits - 1) ? (int)v - (1 << bits) : (int)v;
}

static int bytes(int code) { return code == CL8 ? 1 : code == ARGB8888 ? 4 : 2; }
static int magnitude(int v) { return v < 0 ? -v : v; }
static int top(int v) { return v > 255 ? 255 : v; }

static uint32_t peek(uint32_t at, int n)
{
    uint32_t v = 0;
    at &= VRAM - 1;
    for (int i = 0; i < n; i++)
        v |= (uint32_t)vram[at + i] << 8 * i;
    return v;
}

static void poke(uint32_t at, int n, uint32_t v)
{
    at &= VRAM - 1;
    for (int i = 0; i < n; i++)
        vram[at + i] = v >> 8 * i;
}

static uint32_t surface(int reg, int x, int y, int n)
{
    return (REG(reg) & 0xfffff) * 8 + (y * (int)((REG(reg) >> 22) * 8) + x) * n;
}

static int scissored(int x, int y)
{
    uint32_t across = REG(SC_LEFT_RIGHT), down = REG(SC_TOP_BOTTOM);
    return x < sext(across, 13) || x > sext(across >> 16, 13) || y < sext(down, 15) || y > sext(down >> 16, 15);
}

/* ------------------------------------------------------------------ 2D: fills, copies, host data */

/* ------------------------------------------------------------------ colour compare and DP_MIX */

enum { KEY_DST, KEY_SRC, KEY_TEXEL };           /* CLR_CMP_CNTL 25:24; 3 never drops anything */

/* does colour compare drop the pixel? */
static int key(int function, uint32_t v, uint32_t mask)
{
    int equal = !((v ^ REG(CLR_CMP_CLR)) & REG(CLR_CMP_MASK) & mask);
    return function == 1 || function == 3 || ((function | 2) == 6 && !equal) || ((function | 2) == 7 && equal);
}

/* the compare with the destination or with the pixel to be written, both in the surface's own format */
static int surface_key(uint32_t out, uint32_t old, int n)
{
    int source = REG(CLR_CMP_CNTL) >> 24 & 3;
    return source < KEY_TEXEL && key(REG(CLR_CMP_CNTL) & 7, source == KEY_SRC ? out : old, n == 4 ? ~0u : (1u << 8 * n) - 1);
}

/* the foreground mix, 7 (the source) if the stream never sets it */
static uint32_t mix(uint32_t s, uint32_t d)
{
    switch (REG(DP_MIX) >> 16 & 31) {
    case 0: return ~d;
    case 1: return 0;
    case 2: return ~0u;
    case 3: return d;
    case 4: return ~s;
    case 5: return d ^ s;
    case 6: return ~d ^ s;
    case 8: return ~d | ~s;
    case 9: return d | ~s;
    case 10: return ~d | s;
    case 11: return d | s;
    case 12: return d & s;
    case 13: return ~d & s;
    case 14: return d & ~s;
    case 15: return ~d & ~s;
    default: return s;
    }
}

static struct { int busy, x, y, width, height, column, row; } host;

static void put(int x, int y, uint32_t v)
{
    int n = bytes(REG(DP_PIX_WIDTH) & 15);
    if (scissored(x, y))
        return;
    uint32_t at = surface(DST_OFF_PITCH, x, y, n), mask = REG(DP_WRITE_MASK), old = peek(at, n);
    if (!surface_key(v, old, n))
        poke(at, n, (old & ~mask) | (mix(v, old) & mask));
}

static void host_data(uint32_t v)
{
    int n = bytes(REG(DP_PIX_WIDTH) >> 16 & 15);
    for (int i = 0; i < 4 / n && host.busy; i++) {
        put(host.x + host.column, host.y + host.row, n == 4 ? v : v >> 8 * n * i & ((1u << 8 * n) - 1));
        if (++host.column == host.width) {          /* every row starts in a dword of its own */
            host.column = 0;
            host.busy = ++host.row < host.height;
            return;
        }
    }
}

static void rectangle(uint32_t size)
{
    int x = sext(REG(DST_Y_X) >> 16, 13), y = sext(REG(DST_Y_X), 15), width = size >> 16 & 0x1fff, height = size & 0x7fff;
    int source = REG(DP_SRC) >> 8 & 7, n = bytes(REG(DP_PIX_WIDTH) >> 8 & 15);
    int sx = sext(REG(SRC_Y_X) >> 16, 13), sy = sext(REG(SRC_Y_X), 15);
    if (source == 2) {
        host.busy = width && height;
        host.x = x, host.y = y, host.width = width, host.height = height, host.column = host.row = 0;
        return;
    }
    for (int j = 0; j < height; j++)
        for (int i = 0; i < width; i++)
            put(x + i, y + j, source == 1 ? REG(DP_FRGD_CLR) : peek(surface(SRC_OFF_PITCH, sx + i, sy + j, n), n));
}

/* ------------------------------------------------------------------ arithmetic */

/* colour x times factor f / 255, near enough: the engine's product */
static int product(int x, int f)
{
    f++;
    return ((x * (f >> 4) >> 3) + (x * (f & 15) >> 7)) >> 1;
}

/* p and q weighted n - f and f of n (8 or 16): each product keeps one bit below the units, their sum is rounded */
static int between(int p, int q, int f, int n)
{
    int shift = n == 8 ? 2 : 3;
    return ((p * (n - f) >> shift) + (q * f >> shift) + 1) >> 1;
}

/* the 8 bits of a colour or alpha accumulator, 9 integer bits, clamped: 0x100 to 0x17f is past 255, the rest below 0 */
static int component(int c)
{
    int v = c >> 16 & 511;
    return v >= 0x180 ? 0 : top(v);
}

/* ------------------------------------------------------------------ textures */

static uint32_t cntl;                                   /* SCALE_3D_CNTL */
static int texel_code, log2_width, log2_max, log2_height;
static int mask_bit;                                    /* of the last texel read */
static int texel_key;                                   /* it makes colour compare drop the pixel */
static int weight_alpha;                                /* TEX_BLEND_FCN 3's alpha, -1 otherwise */
static int outside;                                     /* a texel read past its level's texels */

static int widen(int v, int bits) { return v << (8 - bits) | v >> (2 * bits - 8); }

/* The row pitch, and the mask on a coordinate, from a 4-bit exponent (log2 side - level). For 0 to 10 the pitch is 2^e and
 * the mask 2^e - 1. Past a short side's last level the difference is negative, 15 or 14 in 4 bits, and the decoder, built
 * for 0 to 10 only, asserts several shifts at once: as if lines 0-7 decoded the low 3 bits (except for 8 to 10), line 8
 * bit 3 alone, line 9 bits 3 and 0, line 10 bits 3 and 1, and v were ORed in at each line that fires. 15 gives shifts 7, 9
 * and 10, so rows 1, 2, 3 at 1664, 3328, 3968 texels; 14 gives 6 and 10, row 1 at 1088 (run 20261221-155358, every pixel,
 * both cards, maps 16 x 64, 16 x 128, 8 x 64, 4- and 2-byte texels). The mask follows the lowest shift. */
static int shifts(int e)
{
    int b3 = e >> 3 & 1, b2 = e >> 2 & 1, b1 = e >> 1 & 1, b0 = e & 1, lines = 0;
    if (!b3 || b2)
        lines |= 1 << (e & 7);
    if (b3 && !b1 && !b0)
        lines |= 1 << 8;
    if (b3 && b0)
        lines |= 1 << 9;
    if (b3 && b1)
        lines |= 1 << 10;
    return lines;
}

static uint32_t row(int v, int lines)
{
    uint32_t out = 0;
    for (int k = 0; k <= 10; k++)
        if (lines >> k & 1)
            out |= (uint32_t)v << k;
    return out;
}

static int low_mask(int lines)
{
    int k = 0;
    while (!(lines >> k & 1))
        k++;
    return (1 << k) - 1;
}

static void texel(int level, int u, int v, int c[4])
{
    int across = shifts((log2_width - level) & 15), down = shifts((log2_height - level) & 15), n = bytes(texel_code);
    u &= low_mask(across);
    v &= low_mask(down);
    uint32_t index = row(v, across) | u;
    int real = (log2_width > level ? log2_width - level : 0) + (log2_height > level ? log2_height - level : 0);
    if (index >= 1u << real)
        outside = 1;
    /* the map of 2^k texels is at TEX_k_OFF */
    uint32_t t = peek((REG(TEX_0_OFF + 4 * (log2_max - level)) & 0x7fffff) + index * n, n);
    if (texel_code == CL8)
        saw_cl8 = 1, t = palette[t] | 0xff000000;
    /* the alpha mask looks at one bit: the lowest of the alpha */
    mask_bit = texel_code == ARGB8888 || texel_code == CL8 ? t >> 24 & 1 : texel_code == ARGB4444 ? t >> 12 & 1
             : texel_code == RGB565 ? 1 : t >> 15 & 1;
    switch (texel_code) {
    case CL8:
    case ARGB8888:
        c[0] = t >> 16 & 255, c[1] = t >> 8 & 255, c[2] = t & 255, c[3] = t >> 24;
        break;
    case ARGB4444:
        c[0] = (t >> 8 & 15) * 17, c[1] = (t >> 4 & 15) * 17, c[2] = (t & 15) * 17, c[3] = (t >> 12) * 17;
        break;
    case RGB565:
        c[0] = widen(t >> 11, 5), c[1] = widen(t >> 5 & 63, 6), c[2] = widen(t & 31, 5), c[3] = 255;
        break;
    default:
        c[0] = widen(t >> 10 & 31, 5), c[1] = widen(t >> 5 & 31, 5), c[2] = widen(t & 31, 5), c[3] = t >> 15 ? 255 : 0;
    }
    /* Colour compare takes the colour widened to 8 bits (CL8: the palette's) and 255 for the alpha. Function 2, "never" with
     * the other sources, is "always" here. */
    int function = REG(CLR_CMP_CNTL) & 7;
    texel_key = (REG(CLR_CMP_CNTL) >> 24 & 3) == KEY_TEXEL
        && (function == 2 || key(function, 0xff000000 | (uint32_t)c[0] << 16 | c[1] << 8 | c[2], ~0u));
}

/* The whole map is 2^26 in S and in T: only the low 26 bits count. c: colour, alpha, the mask's bit, colour compare's verdict. */
static void nearest(int level, int s, int t, int c[6])
{
    int shift = 26 - (log2_max - level);
    texel(level, (s & 0x3ffffff) >> shift, (t & 0x3ffffff) >> shift, c);
    c[4] = mask_bit, c[5] = texel_key;
}

/* Eighths of a texel, down first, then across; alpha isn't filtered: it's the nearest texel's. With SCALE_3D_CNTL bit 9 colour
 * compare goes by the nearest texel, without it any of the four drops the pixel. The neighbours come from the coordinate before it's masked: half a texel back from 0 is -1, which past a map's short side reads far outside it. */
static void bilinear(int level, int s, int t, int c[6])
{
    int shift = 26 - (log2_max - level), a[4], b[4], d[4], e[4], near[6], any;
    nearest(level, s, t, near);
    s = (s & 0x3ffffff) - (1 << (shift - 1)), t = (t & 0x3ffffff) - (1 << (shift - 1));
    int u = s >> shift, v = t >> shift, across = s >> (shift - 3) & 7, down = t >> (shift - 3) & 7;
    texel(level, u, v, a), any = texel_key;
    texel(level, u + 1, v, b), any |= texel_key;
    texel(level, u, v + 1, d), any |= texel_key;
    texel(level, u + 1, v + 1, e), any |= texel_key;
    for (int k = 0; k < 3; k++)
        c[k] = between(between(a[k], d[k], down, 8), between(b[k], e[k], down, 8), across, 8);
    c[3] = near[3], c[4] = near[4], c[5] = cntl >> 9 & 1 ? near[5] : any;
}

/* The texel's colour and alpha at S, T; the alpha the mask looks at is returned. step is the largest of the four steps, S
 * and T, to the next pixel and to the next row. */
static int sample(int s, int t, int step, int c[6])
{
    int one = 1 << (26 - log2_max), function = cntl >> 26 & 3, linear = cntl >> 25 & 1, levels = cntl >> 24 & 1 ? 0 : log2_max;
    int level = 0;
    weight_alpha = -1;
    if (step < one) {                                   /* magnified */
        /* TEX_BLEND_FCN 2 and 3 filter as if BILINEAR_TEX_EN were set, but without it write nothing: the pixel still moves
         * the dither carry, with the filtered colour */
        (linear || function >= 2 ? bilinear : nearest)(0, s, t, c);
        weight_alpha = function == 3 ? 0 : -1;
        return function >= 2 && !linear ? -1 : c[4];    /* -1: not drawn */
    }
    if (function == 0 || function == 2) {               /* level L from 9/8 of 2^(L - 1) on */
        while (level < levels && 8LL * step >= 9LL * one << level)
            level++;
        (function ? bilinear : nearest)(level, s, t, c);
        return c[4];
    }
    /* between two levels: L, from 2^L on, and L + 1, whose weight goes by eighths of the octave */
    while (level < levels && step >= 2LL * one << level)
        level++;
    int eighth = level < levels ? (int)(8 * (step - ((long long)one << level)) / ((long long)one << level)) : 0;
    int weight = eighth ? 2 * eighth - 1 : 0;           /* of 16 */
    if (function == 1) {
        int next[6];
        nearest(level, s, t, c);
        if (weight) {
            nearest(level + 1, s, t, next);
            for (int k = 0; k < 3; k++)
                c[k] = between(c[k], next[k], weight, 16);
            c[3] = next[3], c[4] = next[4];             /* alpha and mask from level L + 1 */
        }
        return c[4];
    }
    bilinear(level, s, t, c);
    weight_alpha = (256 - 16 * weight) & 255;
    return c[4];
}

/* ------------------------------------------------------------------ one pixel */

static const int RANK[8][4] = {{15, 7, 13, 5}, {3, 11, 1, 9}, {12, 4, 14, 6}, {0, 8, 2, 10},
                               {13, 5, 15, 7}, {1, 9, 3, 11}, {14, 6, 12, 4}, {2, 10, 0, 8}};

static int factor(int code, int other, int alpha, int source)
{
    if (iic && source && code > 5)
        code -= 2;
    switch (code) {
    case 0: return 0;
    case 1: return 255;
    case 2: return other;
    case 3: return 255 - other;
    case 4: return alpha;
    case 5: return 255 - alpha;
    case 6: return alpha | other;
    default: return 255 - (alpha & other);
    }
}

/* the level of channel k, bits wide; the carry moves on whether or not the pixel is written */
static int quantize(int v, int k, int bits, int x, int y)
{
    int six = bits == 6, scaled = six ? 4 * v - (v >> 4) + (v >> 6) : 2 * v - (v >> 4) + (v >> 7);
    if (!six && k == 1)
        scaled -= (v >> 3) & ~(v >> 6) & 1;             /* ARGB1555 green */
    if (!(cntl & 4)) {                                  /* no dither */
        carry[k] = (carry[k] + (six ? 4 * v + (v >> 6) : 2 * v + (v >> 7))) & 15;
        return v >> (8 - bits);
    }
    int sum = scaled + (cntl & 2 ? RANK[y & 7][x & 3] : carry[k]), level = sum >> 4;
    carry[k] = cntl & 2 ? RANK[y & 7][x & 3] : sum & 15;
    return level >> bits ? (1 << bits) - 1 : level;
}

static void pixel(int x, int y, const int colour[4], int z, int s, int t, int step)
{
    int code = REG(DP_PIX_WIDTH) & 15, n = bytes(code), green = code == RGB565 ? 6 : 5;
    int drawn = !scissored(x, y), c[3], shade[4], alpha;
    uint32_t zc = REG(Z_CNTL), z_at = surface(Z_OFF_PITCH, x, y, 2);
    z = z >> 12 & 0x1ffff;
    z = z >= 0x18000 ? 0 : z > 0xffff ? 0xffff : z;
    if (drawn && zc & 1) {
        int old = peek(z_at, 2), passes[8] = {0, z < old, z <= old, z == old, z >= old, z > old, z != old, 1};
        drawn = passes[zc >> 4 & 7];
    }
    for (int k = 0; k < 4; k++)
        shade[k] = component(colour[k]);
    c[0] = shade[0], c[1] = shade[1], c[2] = shade[2], alpha = shade[3];

    if ((cntl >> 6 & 3) == 2) {
        int tx[6], map_alpha = cntl >> 30 & 1, masking = cntl >> 28 & 1, light = cntl >> 22 & 3;
        int mask = sample(s, t, step, tx);
        if (mask < 0 || tx[5])
            drawn = 0;
        else if (map_alpha && masking && !(cntl >> 29 & 1) && !mask)
            drawn = 0;
        /* The alpha the blender and functions 0, 1 and 3 get: with the mask on, the texel's alpha is only the mask; with
         * TEX_BLEND_FCN 3, the weight, whatever else is set. Decal weighs by the texel's own alpha under TEX_MAP_AEN, and by
         * the shaded alpha, or under TEX_BLEND_FCN 3 by the weight, without it. */
        int ta = tx[3], a = weight_alpha >= 0 ? weight_alpha : map_alpha && !masking ? ta : alpha;
        int decal = weight_alpha >= 0 ? a : alpha;
        for (int k = 0; k < 3; k++)
            c[k] = light == 0 ? tx[k] : light == 1 ? product(tx[k], shade[k]) : light == 3 ? product(tx[k], a)
                 : map_alpha ? top(product(tx[k], ta) + product(shade[k], 255 - ta)) : product(tx[k], decal);
        if (light != 2 || weight_alpha >= 0)
            alpha = a;
    }

    uint32_t at = surface(DST_OFF_PITCH, x, y, n), old = peek(at, n), out;
    int blend = cntl >> 11 & 3, fs = cntl >> 16 & 7, fd = cntl >> 19 & 7;       /* 1 with the destination, 2 with the fog */
    if (blend) {
        uint32_t under = blend == 2 ? REG(DP_FRGD_CLR) : old;
        int d[3] = {under >> 16 & 255, under >> 8 & 255, under & 255};
        if (blend == 1 && code != ARGB8888) {
            d[0] = widen(old >> (5 + green) & 31, 5), d[1] = widen(old >> 5 & ((1 << green) - 1), green);
            d[2] = widen(old & 31, 5);
        }
        if (blend == 1 && (at & (VRAM - 1)) >= 3u << 20)
            read_above = 1;
        for (int k = 0; k < 3; k++)
            c[k] = top(product(c[k], factor(fs, d[k], alpha, 1)) + product(d[k], factor(fd, c[k], alpha, 0)));
    }
    if (code == ARGB8888)
        out = c[0] << 16 | c[1] << 8 | c[2];
    else {
        int r = quantize(c[0], 0, 5, x, y), g = quantize(c[1], 1, green, x, y), b = quantize(c[2], 2, 5, x, y);
        out = r << (5 + green) | g << 5 | b;
    }
    walked++;
    read_outside += outside, outside = 0;
    if (drawn && !surface_key(out, old, n)) {
        uint32_t mask = REG(DP_WRITE_MASK);
        poke(at, n, (old & ~mask) | (mix(out, old) & mask));
        if (zc & 0x100)
            poke(z_at, 2, z);
    }
}

/* ------------------------------------------------------------------ S and T */

/* second order: the first-order increments are added without their low 5 bits, but keep them */
struct walk { int at, x, y, x2, y2, xy; };
#define WHOLE(v) ((v) & ~31)

static struct walk load(int base)
{
    struct walk w = {sext(REG(base + 0x14) & ~31u, 26), sext(REG(base + 0x0c), 28), sext(REG(base + 0x10), 28),
                     sext(REG(base), 27), sext(REG(base + 4), 27), sext(REG(base + 8), 27)};
    return w;
}

static void store(int base, struct walk w)
{
    REG(base + 0x14) = w.at & 0x3ffffff, REG(base + 0x0c) = w.x & 0xfffffff, REG(base + 0x10) = w.y & 0xfffffff;
}

static void next_row(struct walk *w) { w->at += WHOLE(w->y), w->y += w->y2, w->x += w->xy; }
static void next_column(struct walk *w) { w->at += WHOLE(w->x), w->x += w->x2, w->y += w->xy; }

/* the shaded colours and Z: planes, stepped at the lead edge */
struct planes { int c[4], x[4], y[4], z, zx, zy; };

static struct planes planes(void)
{
    struct planes p = {.z = sext(REG(Z_START), 29), .zx = sext(REG(Z_X_INC), 29), .zy = sext(REG(Z_Y_INC), 29)};
    for (int k = 0; k < 4; k++) {
        p.x[k] = sext(REG(COLOUR[k][0]) & ~15u, 25);
        p.y[k] = sext(REG(COLOUR[k][1]) & ~15u, 25);
        p.c[k] = sext(REG(COLOUR[k][2]) & ~15u, 25);
    }
    return p;
}

static void step_planes(struct planes *p, int across, int down)
{
    for (int k = 0; k < 4; k++)
        p->c[k] += across * p->x[k] + down * p->y[k];
    p->z += across * p->zx + down * p->zy;
}

static void finish(int x, int y, int error, struct planes *p)
{
    REG(DST_Y_X_3D) = (x & 0x1fff) << 16 | (y & 0x7fff), REG(DST_BRES_ERR) = error & 0x3ffff, REG(Z_START) = p->z & 0x1fffffff;
    for (int k = 0; k < 4; k++)
        REG(COLOUR[k][2]) = p->c[k] & 0x1ffffff;
}

static void set_up(void)
{
    cntl = REG(SCALE_3D_CNTL), texel_code = REG(DP_PIX_WIDTH) >> 28;
    log2_width = REG(TEX_SIZE_PITCH) & 15, log2_max = REG(TEX_SIZE_PITCH) >> 4 & 15, log2_height = REG(TEX_SIZE_PITCH) >> 8 & 15;
}

/* ------------------------------------------------------------------ trapezoids */

struct edge { int error, inc, dec, sign; };

static struct edge edge(int base, int sign)
{
    struct edge e = {sext(REG(base), 18), sext(REG(base + 4), 18), sext(REG(base + 8), 18), sign};
    return e;
}

/* Does the edge step (again) in this row? The sums wrap, and the driver's big terms count on it: a DEC of -144000 is
 * +118144 in the register. (A DEC of 0 would step for ever.) */
static int steps(struct edge *e)
{
    if (!e->dec || !(e->error > 0 || (e->error == 0 && !e->sign)))
        return 0;
    e->error = sext(e->error + e->dec, 18);
    return 1;
}

static void trapezoid(uint32_t length)
{
    uint32_t dc = REG(DST_CNTL);
    int x = sext(REG(DST_Y_X_3D) >> 16, 13), y = sext(REG(DST_Y_X_3D), 15), rows = length & 0x7fff;
    int right = dc & 1 ? 1 : -1, down = dc & 2 ? 1 : -1, trail_right = dc & 0x2000 ? 1 : -1, fill = dc & 0x4000 ? 1 : -1;
    struct edge lead = edge(DST_BRES_ERR, dc >> 11 & 1), trail = edge(TRAIL_BRES_ERR, dc >> 15 & 1);
    struct planes p = planes();
    struct walk s = load(S_REGS), t = load(T_REGS);
    set_up();
    int textured = (cntl >> 6 & 3) == 2;
    int along = fill * right;                   /* the span runs the way the lead steps (and the increments count): 1; else -1 */
    if (length >> 31)
        trail_x = sext(length >> 16, 13);

    for (int row = -1;;) {
        /* the edges move before the first row and after each one, the last included */
        int due = row >= 0;
        if (due) {
            y = sext(y + down, 15);
            lead.error = sext(lead.error + lead.inc, 18), trail.error = sext(trail.error + trail.inc, 18);
            step_planes(&p, 0, 1);
        }
        /* S and T take the row's step after the lead's, or before them if the span runs the other way: with the low bits
         * lost at every addition the order shows */
        if (due && along < 0)
            next_row(&s), next_row(&t);
        while (steps(&lead)) {
            x += right;
            step_planes(&p, 1, 0);
            next_column(&s), next_column(&t);
        }
        if (due && along > 0)
            next_row(&s), next_row(&t);
        while (steps(&trail))
            trail_x += trail_right;
        if (++row == rows)
            break;

        if ((cntl & 0xc) == 0xc)                /* DITHER_INIT */
            carry[0] = carry[1] = carry[2] = 0;
        int width = sext((trail_x - x) * fill, 14);
        if (width < 0)
            width &= 8191;                      /* crossed: right round the 13 bits of X */
        struct planes q = p;
        struct walk u = s, v = t;
        if (along < 0)                          /* the step back, X_INC2 - X_INC, is made with a NOT and comes out 1 less */
            u.x = s.x2 + ~s.x, v.x = t.x2 + ~t.x;
        /* the step to the next row, for the mip level, follows the span too, by XY_INC2 without its low 7 bits */
        int s_down = s.y, t_down = t.y, s_xy = along * (s.xy & ~127), t_xy = along * (t.xy & ~127);
        if (along < 0)
            s_down += s_xy, t_down += t_xy;
        for (int i = 0; i < width; i++) {
            int step = 0, four[4] = {magnitude(u.x), magnitude(v.x), magnitude(s_down), magnitude(t_down)};
            for (int k = 0; k < 4; k++)
                step = four[k] > step ? four[k] : step;
            pixel(sext(x + fill * i, 13), y, q.c, q.z, u.at, v.at, step);
            step_planes(&q, along, 0);
            u.at += WHOLE(u.x), u.x += u.x2, s_down += s_xy;
            v.at += WHOLE(v.x), v.x += v.x2, t_down += t_xy;
        }
    }
    finish(x, y, lead.error, &p);
    REG(TRAIL_BRES_ERR) = trail.error & 0x3ffff;
    if (textured)
        store(S_REGS, s), store(T_REGS, t);
}

/* ------------------------------------------------------------------ lines */

static void line(uint32_t length)
{
    uint32_t dc = REG(DST_CNTL);
    int x = sext(REG(DST_Y_X_3D) >> 16, 13), y = sext(REG(DST_Y_X_3D), 15), count = length & 0x7fff;
    int right = dc & 1 ? 1 : -1, down = dc & 2 ? 1 : -1, steep = dc >> 2 & 1, last = dc >> 5 & 1, at_zero = !(dc & 0x800);
    int inc = sext(REG(DST_BRES_INC), 18), dec = sext(REG(DST_BRES_DEC), 18), error = sext(REG(DST_BRES_ERR) + inc, 18);
    struct planes p = planes();
    struct walk s = load(S_REGS), t = load(T_REGS);
    if (length >> 31)
        return;                                 /* LINE_DIS */
    set_up();
    for (int i = 0; i < count; i++) {
        if ((cntl & 0xc) == 0xc)
            carry[0] = carry[1] = carry[2] = 0;
        int step = 0, four[4] = {magnitude(s.x), magnitude(t.x), magnitude(s.y), magnitude(t.y)};
        for (int k = 0; k < 4; k++)
            step = four[k] > step ? four[k] : step;
        if (i < count - 1 || last)
            pixel(x, y, p.c, p.z, s.at, t.at, step);
        if (i == count - 1)
            break;
        int minor = error > 0 || (error == 0 && at_zero);
        error = sext(error + (minor ? dec : inc), 18);
        if (minor)
            error = sext(error + (error > 0 || (error == 0 && at_zero) ? dec : inc), 18);
        if (minor || !steep) {
            x = sext(x + right, 13), step_planes(&p, 1, 0);
            next_column(&s), next_column(&t);
        }
        if (minor || steep) {
            y = sext(y + down, 15), step_planes(&p, 0, 1);
            next_row(&s), next_row(&t);
        }
    }
    finish(x, y, error, &p);
    if ((cntl >> 6 & 3) == 2)
        store(S_REGS, s), store(T_REGS, t);
}

/* ------------------------------------------------------------------ */

static void write_register(int offset, uint32_t v)
{
    if (offset >= HOST_DATA0 && offset <= HOST_DATA7) {
        host_data(v);
        return;
    }
    /* the accumulators only take writes while SCALE_3D_FCN isn't 0 */
    if (!(REG(SCALE_3D_CNTL) >> 6 & 3))
        for (int k = 0; k < 4; k++)
            if (offset == COLOUR[k][2] || offset == Z_START || (offset >= S_REGS + 0xc && offset <= S_REGS + 0x14)
                || (offset >= T_REGS + 0xc && offset <= T_REGS + 0x14))
                return;
    REG(offset) = v;
    if (offset == TEX_PALETTE)
        palette[v >> 24] = v & 0xffffff;
    else if (offset == DST_HEIGHT_WIDTH)
        rectangle(v);
    else if (offset == DST_BRES_LNTH)
        (v & 0x8000 ? trapezoid : line)(v);
}

int main(int argc, char **argv)
{
    uint32_t record[2];
    FILE *f;
    if (argc == 5 && (!(f = fopen(argv[4], "rb")) || fread(vram, 1, VRAM, f) != VRAM || fclose(f)))
        return 2;
    if ((argc != 4 && argc != 5) || !(f = fopen(argv[1], "rb")))
        return 2;
    iic = atoi(argv[3]);
    REG(DP_MIX) = 0x00070007;
    while (fread(record, 8, 1, f) == 1) {
        if (record[0] >> 31)
            vram[record[0] & (VRAM - 1)] = record[1];
        else
            write_register(record[0] & 0x3fc, record[1]);
    }
    fclose(f);
    if (!(f = fopen(argv[2], "wb")) || fwrite(vram, 1, VRAM, f) != VRAM || fclose(f))
        return 2;
    printf("%ld %d %d %ld\n", walked, saw_cl8, read_above, read_outside);
    return 0;
}
