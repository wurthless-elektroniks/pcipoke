/* 86Box's Rage 128 (vid_ati_rage128_3d.c, _2d.c, _mem.c, _raster.c and _jit.c, linked as they are) fed with register writes and 0x25 packets.
     harness IN OUT       IN: VRAM size, VRAM, 2048 registers to load first, 256 palette entries (not used), then operations: code, count, dwords
                          1 register, value; 2 fill; 3 the payload of a 0x25 packet; 4 VRAM write; 5 host data
   The rest of 86Box is stubs: no GPU, no threads, no bus. One renderer thread and no recompiler, so it's the interpreter. */
#include <stdarg.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <stdatomic.h>
#include <86box/86box.h>
#include <86box/device.h>
#include <86box/mem.h>
#include <86box/timer.h>
#include <86box/thread.h>
#include <86box/video.h>
#include <86box/i2c.h>
#include <86box/vid_ddc.h>
#include <86box/vid_svga.h>
#include <86box/vid_ati_rage128.h>
#include <86box/vid_ati_rage128_regs.h>

void pclog(const char *f, ...) { (void) f; }
void rage128_log(const char *f, ...) { (void) f; }
_Thread_local int rage128_on_cce_thread, rage128_in_indirect;

static uint8_t *px(rage128_t *d, uint32_t base, uint32_t pitch, uint32_t bpp, uint32_t x, uint32_t y, int tiled)
{
    return &d->svga.vram[(base + (tiled ? r128_tile_off(x * bpp, y, pitch) : y * pitch + x * bpp)) & d->vram_mask];
}

static void reg(rage128_t *d, uint32_t off, uint32_t v)
{
    if (off == 0x71c)
        d->t3d.fpu_setup = v;
    else if (!rage128_2d_reg_write(d, off, v, 0xffffffff)) /* the order rage128.c offers them in */
        rage128_3d_reg_write(d, off, v, 0xffffffff);
}

int main(int argc, char **argv)
{
    FILE *f = fopen(argv[1], "rb"); long n;
    uint32_t *w, *p, *end; rage128_t *d = calloc(1, sizeof(*d));
    fseek(f, 0, SEEK_END); n = ftell(f); rewind(f); w = malloc(n); if (fread(w, 1, n, f) != (size_t) n) return 2;
    fclose(f); end = w + n / 4;
    d->vram_size = w[0]; d->vram_mask = w[0] - 1;
    d->svga.vram = malloc(w[0] + 64); d->svga.changedvram = calloc((w[0] >> 12) + 16, sizeof(*d->svga.changedvram)); d->svga.monitor = calloc(1, sizeof(monitor_t));
    d->svga.vram_max = w[0]; d->svga.vram_mask = w[0] - 1;
    d->pci_device_id = 0x5245; d->render_threads = 1;
    memcpy(d->svga.vram, w + 1, w[0]); p = w + 1 + w[0] / 4;
    rage128_2d_reset(d); rage128_3d_reset(d); memset(d->t3d.fog_table, 0xff, sizeof(d->t3d.fog_table)); /* as rage128.c does at reset */
    for (uint32_t i = 0; i < 2048; i++)
        if (p[i] && (i == 0x71c / 4 || (i >= 0x1a00 / 4 && i != 0x1bd4 / 4 && i != 0x1a34 / 4 && i != 0x1ad0 / 4 && i != 0x1968 / 4 && i != 0x196c / 4 && i != 0x1a14 / 4 && i != 0x1a18 / 4)))
            reg(d, i * 4, p[i]);
    p += 2048 + 256;
    while (p < end) {
        uint32_t op = *p++, c = *p++, *q = p; p += c;
        if (op == 1) reg(d, q[0], q[1]);
        else if (op == 3) { rage128_3d_packet3(d, 0xc0002500 | (c - 1) << 16, q, c); rage128_raster_flush(d); if (getenv("DBG")) fprintf(stderr, "draw n %u fmt %x cntl %x dst %x pitch %u dt %x sc %x %x z %x misc %x scale %x fpu %x tex %x mask %x seq %u shadow %u\n", c, q[0], q[1], d->dst_offset, d->dst_pitch, d->dp_datatype, d->sc_top_left, d->sc_bottom_right, d->t3d.z_offset, d->t3d.misc_3d_state_cntl, d->t3d.scale_3d_cntl, d->t3d.fpu_setup, d->t3d.tex_cntl, d->t3d.plane_3d_mask, d->r3d_draw_seq, d->t3d.composite_shadow_id); }
        else if (op == 4) { uint32_t *x = (uint32_t *) &d->svga.vram[q[0]]; *x = (*x & ~q[1]) | (q[2] & q[1]); }
        else if (op == 2) { for (uint32_t y = q[5]; y < q[5] + q[7]; y++) for (uint32_t x = q[4]; x < q[4] + q[6]; x++) for (uint32_t b = 0; b < q[2]; b++) { uint8_t *t = px(d, q[0], q[1], q[2], x, y, q[3]) + b, m = q[9] >> 8 * b; *t = (*t & ~m) | ((q[8] >> 8 * b) & m); } }
        else if (op == 5) { uint8_t *b = (uint8_t *) (q + 8); for (uint32_t y = 0; y < q[7]; y++) for (uint32_t x = 0; x < q[6]; x++, b += q[2]) memcpy(px(d, q[0], q[1], q[2], q[4] + x, q[5] + y, q[3]), b, q[2]); }
    }
    rage128_raster_flush(d);
    f = fopen(argv[2], "wb"); fwrite(d->svga.vram, 1, w[0], f); fclose(f); printf("0 triangles, 0 ms\n");
    return 0;
}
