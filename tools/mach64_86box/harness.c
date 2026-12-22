/* 86Box's mach64 draw engine (2D, 3D and front-end scaler, linked as they are) driven like tools/rage2_render.c and
   tools/mame_atirage/harness.cpp: same command line, so that the scripts there can run it.
     harness STREAM OUT CARD [START]      CARD 0: RAGE II+DVD (86Box's Rage II+), 1: RAGE IIC
   The rest of 86Box is stubs: no threads, no DMA, no bus master. */
#include <stdarg.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include "video/vid_ati_mach64.h"
#include <86box/agpgart.h>
#include <86box/dma.h>

#define VRAM_SIZE (4 << 20)

int       mach64_width[8] = { WIDTH_1BIT, WIDTH_4BIT, 0, 1, 1, 2, 2, 0 }; /* as in vid_ati_mach64.c */
uint64_t  timer_freq      = 1000000;
uint32_t  table_6to8[256];
uint32_t *video_6to8 = table_6to8;

uint64_t plat_timer_read(void) { return 0; }
void     pclog(const char *fmt, ...) { (void) fmt; }
uint8_t  log2i(uint32_t v) { uint8_t n = 0; while (v >>= 1) n++; return n; }
const uint8_t *agpgart_bus_ptr(uint32_t addr, uint32_t len) { (void) addr; (void) len; return NULL; }
void      dma_bm_read(uint32_t addr, uint8_t *dst, uint32_t len, int size) { (void) addr; (void) size; memset(dst, 0, len); }
thread_t *thread_create_named(void (*f)(void *), void *p, const char *n) { (void) f; (void) p; (void) n; return NULL; }
int       thread_wait(thread_t *t) { (void) t; return 0; }
event_t  *thread_create_event(void) { return NULL; }
void      thread_set_event(event_t *e) { (void) e; }
void      thread_reset_event(event_t *e) { (void) e; }
int       thread_wait_event(event_t *e, int t) { (void) e; (void) t; return 0; }
void      thread_destroy_event(event_t *e) { (void) e; }
int       thread_wait_mutex(mutex_t *m) { (void) m; return 1; }
int       thread_release_mutex(mutex_t *m) { (void) m; return 1; }
int       mach64_ragepro_gui_write(mach64_t *m, uint32_t a, uint32_t v, uint32_t t) { (void) m; (void) a; (void) v; (void) t; return 0; }

int
main(int argc, char **argv)
{
    mach64_t *m;
    FILE     *f;
    uint32_t  rec[2];

    if ((argc != 4) && (argc != 5))
        return 2;
    for (int c = 0; c < 256; c++)
        table_6to8[c] = (c & 0x3f) * 255 / 63;
    m                   = calloc(1, sizeof(*m));
    m->svga.vram        = calloc(1, VRAM_SIZE);
    m->svga.changedvram = calloc(VRAM_SIZE >> 12, sizeof(*m->svga.changedvram));
    m->svga.monitor     = calloc(1, sizeof(monitor_t));
    m->svga.ramdac_type = RAMDAC_8BIT;
    m->vram_size        = VRAM_SIZE >> 20;
    m->vram_mask        = VRAM_SIZE - 1;
    m->type             = MACH64_GTB;
    m->rage2c           = atoi(argv[3]);
    m->gt3d             = mach64_3d_init(m);
    if (argc == 5) {
        if (!(f = fopen(argv[4], "rb")) || (fread(m->svga.vram, 1, VRAM_SIZE, f) != VRAM_SIZE))
            return 2;
        fclose(f);
    }
    mach64_reset_engine(m);
    mach64_queue(m, 0x2d4, 0x00070007, FIFO_WRITE_DWORD); /* a stream may leave the mix to the harness */
    if (!(f = fopen(argv[1], "rb")))
        return 2;
    while (fread(rec, 8, 1, f) == 1) {
        if (rec[0] >> 31) {
            mach64_wait_fifo_idle(m);
            m->svga.vram[rec[0] & (VRAM_SIZE - 1)] = rec[1];
        } else if (rec[0] & 0x300) /* the draw engine's registers go through the FIFO; the others change nothing here */
            mach64_queue(m, rec[0] & 0x3fc, rec[1], FIFO_WRITE_DWORD);
    }
    mach64_wait_fifo_idle(m);
    fclose(f);
    if (!(f = fopen(argv[2], "wb")) || (fwrite(m->svga.vram, 1, VRAM_SIZE, f) != VRAM_SIZE) || fclose(f))
        return 2;
    printf("0 0 0 0\n");
    return 0;
}
