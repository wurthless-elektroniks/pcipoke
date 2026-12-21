/* macrun_diffusion.c - draws a macrun stream's shaded trapezoids by the RAGE II rules, with the
 * error diffusion carry kept as asked, and compares the result with the card's surface.
 * Built and run by macrun_diffusion.py; see there.
 *
 *   macrun_diffusion STREAM SURFACE OFFSET RESTART KILLED [PRODUCTS]
 *     STREAM   the case's register writes, 6 bytes each: u16 tag, u32 value (little-endian)
 *     SURFACE  the card's 640 x 480 ARGB1555 surface
 *     OFFSET   its VRAM offset, as DST_OFF_PITCH has it
 *     RESTART  the carry goes back to 0: 0 never, 1 with every triangle, 2 trapezoid, 3 span
 *     KILLED   pixels that don't reach the surface add to the carry: 1 Z failed, 2 scissored, 3 both
 *     PRODUCTS the blender's product table, 256 rows (colour) of 256 bytes (factor), for blended trapezoids
 *   prints: trapezoids, trapezoids it can't draw (textured, fogged, blended without PRODUCTS), pixels drawn on one side only, pixels equal, pixels drawn
 */
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

enum { W = 640, H = 480 };
static uint16_t card[W * H], out[W * H], zbuf[W * H];
static uint8_t drawn[W * H];
static uint8_t T[256][256];
static uint32_t R[256];                         /* registers by offset / 4 */
#define REG(off) R[(off) / 4]

static int sx(uint32_t v, int bits)
{
    v &= (1u << bits) - 1;
    return v >> (bits - 1) ? (int)v - (1 << bits) : (int)v;
}

/* the 8-bit component scaled to 16ths of a 5-bit level; ARGB1555 green is one less for some v */
static int scaled(int v, int green)
{
    return 2 * v - (v >> 4) + (v >> 7) - (green ? (v >> 3) & ~(v >> 6) & 1 : 0);
}

/* 9 integer bits, clamped. Where "past 255" turns into "below 0" isn't known and doesn't matter to the
 * carry: scaled() is a multiple of 16 at both ends. */
static int component(int64_t c)
{
    int v = (int)(c >> 16) & 511;
    return v >= 0x180 ? 0 : v > 255 ? 255 : v;
}

/* a blend factor: codes 0 to 5 (the driver uses no others); other: the other side's colour, a: alpha */
static int factor(int code, int other, int a)
{
    int f[8] = {0, 255, other, 255 - other, a, 255 - a, a, 255 - a};
    return f[code];
}

int main(int argc, char **argv)
{
    if (argc != 6 && argc != 7)
        return 2;
    FILE *f;
    if (argc == 7) {
        if (!(f = fopen(argv[6], "rb")) || fread(T, 1, sizeof T, f) != sizeof T)
            return 2;
        fclose(f);
    }
    f = fopen(argv[2], "rb");
    if (!f || fread(card, 2, W * H, f) != W * H)
        return 2;
    fclose(f);
    if (!(f = fopen(argv[1], "rb")))
        return 2;
    uint32_t offset = strtoul(argv[3], 0, 0);
    int restart = atoi(argv[4]), killed = atoi(argv[5]);
    int carry[3] = {0, 0, 0}, fresh = 0, x = 0, y = 0, trail = 0, le = 0;
    int64_t c[4] = {0, 0, 0, 0}, z = 0;          /* R, G, B, A */
    long traps = 0, other = 0;
    uint8_t w[6];
    memset(zbuf, 0xff, sizeof zbuf);

    while (fread(w, 6, 1, f) == 1) {
        uint32_t tag = w[0] | w[1] << 8, v = w[2] | w[3] << 8 | w[4] << 16 | (uint32_t)w[5] << 24;
        if (tag & 0x1000)
            continue;
        REG(tag & 0x3fc) = v;
        if ((tag & 0x3fc) == 0x134)
            fresh = 1;                          /* DST_Y_X: a new triangle; without it, its second trapezoid */
        if ((tag & 0x3fc) != 0x120 || !(v & 0x8000))
            continue;
        uint32_t cntl = REG(0x130), zc = REG(0x14c);
        if (v >> 31)
            trail = sx(v >> 16, 13);
        if (fresh) {
            x = sx(REG(0x134) >> 16, 13), y = sx(REG(0x134), 15), le = sx(REG(0x124), 18);
            for (int k = 0; k < 4; k++)
                c[k] = sx(REG(0x3c8 + 12 * k + (k == 3 ? 12 : 0)) & ~15u, 25);
            z = sx(REG(0x3ec), 29);
        }
        if (restart == 2 || (restart == 1 && fresh))
            memset(carry, 0, sizeof carry);
        fresh = 0;
        traps++;
        uint32_t s3d = REG(0x1fc);
        int blend = (s3d >> 11) & 3;
        if (((s3d >> 6) & 3) != 3 || blend > 1 || (blend && argc != 7))
            other++;
        int te = sx(REG(0x138), 18), li = sx(REG(0x128), 18), ld = sx(REG(0x12c), 18);
        int ti = sx(REG(0x13c), 18), td = sx(REG(0x140), 18);
        int lsign = !!(cntl & 0x800), tsign = !!(cntl & 0x8000);
        int ldir = cntl & 1 ? 1 : -1, tdir = cntl & 0x2000 ? 1 : -1, ydir = cntl & 2 ? 1 : -1;
        int fill = cntl & 0x4000 ? 1 : -1;
        int64_t xi[4], yi[4], zx = sx(REG(0x3e4), 29), zy = sx(REG(0x3e8), 29);
        for (int k = 0; k < 4; k++) {
            xi[k] = sx(REG(0x3c0 + 12 * k + (k == 3 ? 12 : 0)) & ~15u, 25);
            yi[k] = sx(REG(0x3c4 + 12 * k + (k == 3 ? 12 : 0)) & ~15u, 25);
        }
        int here = (REG(0x100) & 0xfffff) * 8 == offset;
        int left = sx(REG(0x2a8), 13), right = sx(REG(0x2a8) >> 16, 13);
        int top = sx(REG(0x2b4), 15), bottom = sx(REG(0x2b4) >> 16, 15);

        for (int row = 0; row < (int)(v & 0x7fff); row++) {
            while (le > 0 || (le == 0 && !lsign)) {
                x += ldir, le = sx(le + ld, 18), z += zx;
                for (int k = 0; k < 4; k++)
                    c[k] += xi[k];
            }
            while (te > 0 || (te == 0 && !tsign))
                trail += tdir, te = sx(te + td, 18);
            if (restart == 3)
                memset(carry, 0, sizeof carry);
            int width = sx((trail - x) * fill, 14);
            if (width < 0)
                width &= 8191;                  /* crossed: right round the 13-bit X */
            int64_t cc[4] = {c[0], c[1], c[2], c[3]}, zz = z;
            for (int p = 0; p < width && here; p++) {
                int px = sx(x + fill * p, 13), i = y * W + px;
                int inside = px >= left && px <= right && y >= top && y <= bottom && px >= 0 && px < W && y >= 0 && y < H;
                int zv = (int)(zz >> 12) & 0x1ffff, pass = inside;
                zv = zv >= 0x18000 ? 0 : zv > 0xffff ? 0xffff : zv;
                if (inside && (zc & 1)) {
                    int old = zbuf[i];
                    int cmp[8] = {0, zv < old, zv <= old, zv == old, zv >= old, zv > old, zv != old, 1};
                    pass = cmp[(zc >> 4) & 7];
                }
                /* a pixel that isn't drawn blends with memory too; what lies past this surface isn't known here */
                int under = i >= 0 && i < W * H ? out[i] : 0, a = component(cc[3]);
                int level[3], adds = pass || (killed & (inside ? 1 : 2));
                for (int k = 0; k < 3; k++) {
                    int v8 = component(cc[k]);
                    if (blend) {
                        int d = under >> (10 - 5 * k) & 31, src = v8;
                        d = d << 3 | d >> 2;
                        v8 = T[src][factor(s3d >> 16 & 7, d, a)] + T[d][factor(s3d >> 19 & 7, src, a)];
                        v8 = v8 > 255 ? 255 : v8;
                    }
                    int s = scaled(v8, k == 1) + carry[k];
                    level[k] = s >> 4 > 31 ? 31 : s >> 4;
                    if (adds)
                        carry[k] = s & 15;
                    cc[k] += xi[k] * fill * ldir;
                }
                cc[3] += xi[3] * fill * ldir;
                zz += zx * fill * ldir;
                if (pass) {
                    out[i] = level[0] << 10 | level[1] << 5 | level[2];
                    drawn[i] = 1;
                    if (zc & 0x100)
                        zbuf[i] = zv;
                }
            }
            /* Y is 15 bits, the edge errors 18 (rage2_fields.py, rage2_stall.py) */
            y = sx(y + ydir, 15), le = sx(le + li, 18), te = sx(te + ti, 18), z += zy;
            for (int k = 0; k < 4; k++)
                c[k] += yi[k];
        }
    }
    fclose(f);
    long coverage = 0, equal = 0, total = 0;
    for (int i = 0; i < W * H; i++) {
        coverage += (out[i] != 0) != (card[i] != 0);
        total += drawn[i];
        equal += drawn[i] && out[i] == card[i];
    }
    printf("%ld %ld %ld %ld %ld\n", traps, other, coverage, equal, total);
    return 0;
}
