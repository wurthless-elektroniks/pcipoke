/* devmem.c - physical memory through /dev/mem, mapped in 1 MB windows with an
 * LRU cache of NWIN of them. Uncached (O_SYNC), so it serves MMIO, framebuffer
 * apertures and the DMA region alike. Needs CONFIG_DEVMEM, and
 * CONFIG_STRICT_DEVMEM off so that device memory and the DMA region can be
 * mapped. */
#include "agent.h"

#define WIN_SHIFT 20
#define WIN_SIZE (1u << WIN_SHIFT)
#define PAGE_SIZE 4096u
#define NWIN 16

struct window {
    u32 base;
    u32 size;
    u8 *ptr;
    u32 stamp;
};

static int memfd = -1;
static struct window win[NWIN];
static u32 win_clock;

void devmem_open(void)
{
    long fd = sys_open("/dev/mem", O_RDWR | O_SYNC | O_CLOEXEC, 0);
    if (IS_ERR(fd))
        fatal("can't open /dev/mem (errno %u)%s", (u32)-fd,
              fd == -2 ? ": kernel needs CONFIG_DEVMEM" : "");
    memfd = (int)fd;
}

volatile u8 *devmem_ptr(u32 addr, u32 *avail, u32 *err)
{
    if (memfd < 0) {
        *err = EBADF;                   /* /dev/mem didn't open */
        return 0;
    }
    win_clock++;
    for (int i = 0; i < NWIN; i++) {
        struct window *w = &win[i];
        if (w->ptr && addr - w->base < w->size) {
            w->stamp = win_clock;
            *avail = w->size - (addr - w->base);
            return w->ptr + (addr - w->base);
        }
    }
    int victim = 0;
    for (int i = 1; i < NWIN; i++)
        if (!win[i].ptr || (win[victim].ptr && win[i].stamp < win[victim].stamp))
            victim = i;
    struct window *w = &win[victim];
    if (w->ptr) {
        sys_munmap(w->ptr, w->size);
        w->ptr = 0;
    }
    /* Try a whole 1 MB window; fall back to a single page if the window spans
       ranges the kernel won't map together. */
    u32 base = addr & ~(WIN_SIZE - 1), size = WIN_SIZE;
    void *p = sys_mmap2(0, size, PROT_READ | PROT_WRITE, MAP_SHARED, memfd, base >> 12);
    if (IS_ERR(p)) {
        base = addr & ~(PAGE_SIZE - 1);
        size = PAGE_SIZE;
        p = sys_mmap2(0, size, PROT_READ | PROT_WRITE, MAP_SHARED, memfd, base >> 12);
        if (IS_ERR(p)) {
            *err = (u32)-(long)p;
            return 0;
        }
    }
    w->base = base;
    w->size = size;
    w->ptr = p;
    w->stamp = win_clock;
    *avail = size - (addr - base);
    return w->ptr + (addr - base);
}

void devmem_close(void)
{
    for (int i = 0; i < NWIN; i++)
        if (win[i].ptr) {
            sys_munmap(win[i].ptr, win[i].size);
            win[i].ptr = 0;
        }
    if (memfd >= 0) {
        sys_close(memfd);
        memfd = -1;
    }
}
