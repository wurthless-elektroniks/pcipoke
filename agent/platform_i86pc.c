/* platform_i86pc.c - x86 PCs.
 *
 * Physical memory through /dev/mem; configuration space through mechanism #1
 * (ports 0xCF8/0xCFC) and port I/O directly, both after iopl(3); the DMA
 * region from memmap=SIZE$ADDR on the kernel command line; resets through the
 * kernel or port 0xCF9.
 */
#include "agent.h"

static int iopl_ok;

void plat_init(void)
{
    devmem_open();
    long r = sys_iopl(3);
    if (IS_ERR(r))
        fatal("iopl failed (errno %u)%s", (u32)-r,
              r == -38 ? ": kernel needs CONFIG_X86_IOPL_IOPERM" : "");
    iopl_ok = 1;
}

void plat_shutdown(void)
{
    devmem_close();
}

u32 plat_caps(void)
{
    return iopl_ok ? PLAT_CAP_CFG | PLAT_CAP_PORT_IO : 0;
}

volatile u8 *plat_phys_ptr(u32 addr, u32 *avail, u32 *err)
{
    return devmem_ptr(addr, avail, err);
}

/* ------------------------------------------------------------ ports and config space */

u32 plat_port_in(u16 port, u8 width)
{
    switch (width) {
    case 1: return inb(port);
    case 2: return inw(port);
    default: return inl(port);
    }
}

void plat_port_out(u16 port, u8 width, u32 v)
{
    switch (width) {
    case 1: outb(port, (u8)v); break;
    case 2: outw(port, (u16)v); break;
    default: outl(port, v); break;
    }
}

/* Configuration mechanism #1 (ports 0xCF8/0xCFC). */
u32 plat_cfg_read(u16 bdf, u16 off, u8 width)
{
    outl(0xCF8, 0x80000000u | ((u32)bdf << 8) | (off & 0xFC));
    switch (width) {
    case 1: return inb(0xCFC + (off & 3));
    case 2: return inw(0xCFC + (off & 2));
    default: return inl(0xCFC);
    }
}

void plat_cfg_write(u16 bdf, u16 off, u8 width, u32 v)
{
    outl(0xCF8, 0x80000000u | ((u32)bdf << 8) | (off & 0xFC));
    switch (width) {
    case 1: outb(0xCFC + (off & 3), (u8)v); break;
    case 2: outw(0xCFC + (off & 2), (u16)v); break;
    default: outl(0xCFC, v); break;
    }
}

int plat_list_devices(struct pp_pci_dev *devs, int max)
{
    return pci_sysfs_list(devs, max, iopl_ok ? plat_cfg_read : 0);
}

/* ------------------------------------------------------------ DMA region */

/* Find memmap=SIZE$ADDR on the kernel command line and check that /proc/iomem
   shows that range inside a top-level "reserved" entry and outside "System RAM".
   Returns RESV_OK and the range, or one of the RESV_ failure codes. The range
   is reported even on failure, for the log message. */
int parse_reserved(const char *cmdline, const char *iomem, u32 *rbase, u32 *rsize)
{
    u64 base = 0, size = 0;
    for (const char *s = cmdline; *s; s++) {
        if ((s == cmdline || s[-1] == ' ') && startswith(s, "memmap=")) {
            const char *p = s + 7;
            u64 sz = parse_memsize(&p);
            if (*p == '$') {
                p++;
                base = parse_memsize(&p);
                size = sz;
                break;
            }
        }
    }
    if (!size)
        return RESV_NONE;
    *rbase = (u32)base;
    *rsize = (u32)size;
    if (base + size > 0x100000000ull)
        return RESV_ABOVE_4G;
    int covered = 0, overlaps_ram = 0;
    u64 last = base + size - 1;
    for (const char *s = iomem; *s;) {
        const char *line = s;
        while (*s && *s != '\n')
            s++;
        if (*s)
            s++;
        if (hexval(*line) < 0)          /* nested entries are indented */
            continue;
        const char *p = line;
        u64 start = parse_hex(&p);
        if (*p++ != '-')
            continue;
        u64 end = parse_hex(&p);
        if (!startswith(p, " : "))
            continue;
        p += 3;
        /* "Reserved" on current kernels, "reserved" on older ones */
        if (startswith_nocase(p, "reserved") && (p[8] == '\n' || p[8] == 0)) {
            if (start <= base && end >= last)
                covered = 1;
        } else if (startswith(p, "System RAM")) {
            if (start <= last && end >= base)
                overlaps_ram = 1;
        }
    }
    if (overlaps_ram)
        return RESV_OVERLAPS_RAM;
    if (!covered)
        return RESV_NOT_RESERVED;
    return RESV_OK;
}

void plat_dma_region(u32 *rbase, u32 *rsize)
{
    static char cmdline[4096];
    *rbase = *rsize = 0;
    if (read_file("/proc/cmdline", (u8 *)cmdline, sizeof cmdline) <= 0)
        return;
    if (read_file("/proc/iomem", filebuf, sizeof filebuf) <= 0)
        filebuf[0] = 0;
    u32 base = 0, size = 0;
    int r = parse_reserved(cmdline, (const char *)filebuf, &base, &size);
    switch (r) {
    case RESV_OK:
        *rbase = base;
        *rsize = size;
        break;
    case RESV_NONE:
        log_warn("no memmap=SIZE$ADDR on the kernel command line: no DMA region");
        break;
    case RESV_ABOVE_4G:
        log_warn("memmap= region %08x+%x goes past 4 GB: no DMA region", base, size);
        break;
    case RESV_OVERLAPS_RAM:
        log_warn("memmap= region %08x+%x overlaps System RAM in /proc/iomem: no DMA region", base, size);
        break;
    case RESV_NOT_RESERVED:
        log_warn("memmap= region %08x+%x is not inside a Reserved entry in /proc/iomem: no DMA region",
                 base, size);
        break;
    }
}

/* ------------------------------------------------------------ reset */

/* mode 0 = kernel restart, 1 = port 0xCF9 hard reset (0x06), 2 = port 0xCF9 full reset (0x0E) */
u16 plat_reboot_check(u8 mode)
{
    if (mode > 2)
        return PP_ERR_BAD_ARG;
    if (mode && !iopl_ok)
        return PP_ERR_NO_IOPL;
    return 0;
}

void plat_reboot(u8 mode)
{
    log_info("REBOOT mode %u", mode);
    sys_sync();
    if (mode == 0) {
        long e = sys_reboot(LINUX_REBOOT_CMD_RESTART);
        log_error("reboot() failed: errno %u", (u32)-e);
    } else {
        u8 v = mode == 1 ? 0x06 : 0x0E;
        outb(0xCF9, (u8)(v & ~0x04));   /* select the reset type, then trigger it */
        outb(0xCF9, v);
        sleep_us(1000000);
        log_error("port 0xCF9 reset didn't happen");
    }
}
