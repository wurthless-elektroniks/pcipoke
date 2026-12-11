/* platform_fake.c - no hardware, for testing the client on any machine the
 * agent builds for (PLATFORM=fake agent/build.sh -> pcipoke-agent-fake).
 *
 * 64 MB of anonymous memory stands in for physical memory, with the "DMA
 * region" at 24 MB; configuration space has bus 0 only, with an i810 host
 * bridge at 00:00.0 and a RAGE II at 00:0a.0 (BAR0 at 32 MB); ports are a
 * plain 64 KB array. REBOOT makes the agent exit.
 */
#include "agent.h"

#define FAKE_MEM_SIZE (64u << 20)
#define FAKE_RESV_BASE 0x01800000u
#define FAKE_RESV_SIZE 0x00800000u

static u8 *fake_mem;
static u8 fake_cfg[256 * 256];          /* bus 0 only: (dev << 3 | fn) * 256 + offset */
static u8 fake_ports[65536 + 4];

/* Configuration space and ports hold little-endian values, like the real thing. */
static u32 get_le(const u8 *p, u8 width)
{
    u32 v = 0;
    for (u8 i = 0; i < width; i++)
        v |= (u32)p[i] << (8 * i);
    return v;
}

static void put_le(u8 *p, u8 width, u32 v)
{
    for (u8 i = 0; i < width; i++)
        p[i] = (u8)(v >> (8 * i));
}

void plat_init(void)
{
    void *p = sys_mmap2(0, FAKE_MEM_SIZE, PROT_READ | PROT_WRITE, MAP_PRIVATE | MAP_ANONYMOUS, -1, 0);
    if (IS_ERR(p))
        fatal("fake mode: can't allocate %u MB", FAKE_MEM_SIZE >> 20);
    fake_mem = p;
    memset(fake_cfg, 0xFF, sizeof fake_cfg);
    /* 00:00.0 Intel 82810E host bridge */
    u8 *c = &fake_cfg[(0 << 3 | 0) * 256];
    memset(c, 0, 256);
    put_le(c + 0x00, 4, 0x71208086);
    put_le(c + 0x08, 4, 0x06000003);
    /* 00:0a.0 ATI RAGE II (1002:4755), BAR0 at 32 MB */
    c = &fake_cfg[(0x0A << 3 | 0) * 256];
    memset(c, 0, 256);
    put_le(c + 0x00, 4, 0x47551002);
    put_le(c + 0x08, 4, 0x0300009A);
    put_le(c + 0x10, 4, 0x02000008);
}

void plat_shutdown(void)
{
}

u32 plat_caps(void)
{
    return PLAT_CAP_CFG | PLAT_CAP_PORT_IO;
}

volatile u8 *plat_phys_ptr(u32 addr, u32 *avail, u32 *err)
{
    if (addr >= FAKE_MEM_SIZE) {
        *err = EFAULT;
        return 0;
    }
    *avail = FAKE_MEM_SIZE - addr;
    return fake_mem + addr;
}

u32 plat_cfg_read(u16 bdf, u16 off, u8 width)
{
    if (bdf >> 8)
        return width == 4 ? 0xFFFFFFFFu : (1u << (width * 8)) - 1;
    return get_le(&fake_cfg[(bdf & 0xFF) * 256 + off], width);
}

void plat_cfg_write(u16 bdf, u16 off, u8 width, u32 v)
{
    if (!(bdf >> 8))
        put_le(&fake_cfg[(bdf & 0xFF) * 256 + off], width, v);
}

u32 plat_port_in(u16 port, u8 width)
{
    return get_le(&fake_ports[port], width);
}

void plat_port_out(u16 port, u8 width, u32 v)
{
    put_le(&fake_ports[port], width, v);
}

int plat_list_devices(struct pp_pci_dev *devs, int max)
{
    int n = 0;
    for (u32 df = 0; df < 256 && n < max; df++) {
        if ((u16)plat_cfg_read((u16)df, 0, 2) == 0xFFFF)
            continue;
        memset(&devs[n], 0, sizeof devs[n]);
        devs[n].bdf = (u16)df;
        pci_fill_config(&devs[n], plat_cfg_read);
        u32 bar0 = plat_cfg_read((u16)df, 0x10, 4);
        if (bar0 & ~0xFu) {
            devs[n].bars[0].start = bar0 & ~0xFu;
            devs[n].bars[0].size = 0x01000000u;
            devs[n].bars[0].flags = 0x00002200u;
        }
        n++;
    }
    return n;
}

void plat_dma_region(u32 *base, u32 *size)
{
    *base = FAKE_RESV_BASE;
    *size = FAKE_RESV_SIZE;
}

/* Accepts the i86pc modes, so the client's defaults work unchanged. */
u16 plat_reboot_check(u8 mode)
{
    return mode > 2 ? PP_ERR_BAD_ARG : 0;
}

void plat_reboot(u8 mode)
{
    log_info("REBOOT (mode %u) in fake mode: exiting", mode);
    sys_exit(0);
}
