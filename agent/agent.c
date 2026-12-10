/* pcipoke agent: a small TCP server that pokes PCI cards for a remote client.
 *
 * Runs on the test machine (i386 Linux, from a ramdisk). Freestanding: no libc,
 * raw syscalls only (sys.h). The wire protocol is generated from
 * protocol.toml into proto.h.
 *
 * Usage: pcipoke-agent [-p port] [-b] [-i ifname] [-W] [-F]
 *   -p port    TCP port (default from the protocol spec)
 *   -b         send multicast presence beacons while idle
 *   -i ifname  interface for beacons (default eth0)
 *   -W         don't open /dev/watchdog
 *   -F         fake mode: 64 MB of anonymous memory instead of /dev/mem, a fake
 *              PCI device and port space; REBOOT exits. For testing the client
 *              on any x86 Linux machine without hardware.
 */
#include <stdarg.h>
#include "sys.h"
#include "proto.h"

#define AGENT_VERSION 1

#define WIN_SHIFT 20                    /* physical memory is mapped in 1 MB windows */
#define WIN_SIZE (1u << WIN_SHIFT)
#define PAGE_SIZE 4096u
#define NWIN 16
#define CHUNK 65536u                    /* streaming chunk for BLK_RD/BLK_WR */
#define STALL_US 10000000ull            /* drop a client that stops mid-message for 10 s */
#define ERR_REPLY_SIZE (PP_HEADER_SIZE + PP_ERROR_REP_SIZE)
#define MAX_DEVS 64
#define FAKE_MEM_SIZE (64u << 20)
#define FAKE_RESV_BASE 0x01800000u
#define FAKE_RESV_SIZE 0x00800000u
#define EFAULT 14

#define INSTANCE_FILE "/.pcipoke-instance"
#define FAKE_INSTANCE_FILE "/tmp/.pcipoke-instance-fake"

/* ------------------------------------------------------------ mini libc */

void *memcpy(void *d, const void *s, size_t n)
{
    u8 *dp = d;
    const u8 *sp = s;
    while (n--)
        *dp++ = *sp++;
    return d;
}

void *memmove(void *d, const void *s, size_t n)
{
    u8 *dp = d;
    const u8 *sp = s;
    if (dp < sp) {
        while (n--)
            *dp++ = *sp++;
    } else {
        while (n--)
            dp[n] = sp[n];
    }
    return d;
}

void *memset(void *d, int c, size_t n)
{
    u8 *dp = d;
    while (n--)
        *dp++ = (u8)c;
    return d;
}

int memcmp(const void *a, const void *b, size_t n)
{
    const u8 *x = a, *y = b;
    for (; n; n--, x++, y++)
        if (*x != *y)
            return *x - *y;
    return 0;
}

size_t strlen(const char *s)
{
    size_t n = 0;
    while (s[n])
        n++;
    return n;
}

static int streq(const char *a, const char *b)
{
    while (*a && *a == *b)
        a++, b++;
    return *a == *b;
}

static int startswith(const char *s, const char *prefix)
{
    while (*prefix)
        if (*s++ != *prefix++)
            return 0;
    return 1;
}

/* ------------------------------------------------------------ logging */

static char *put_u32(char *p, u32 v, unsigned base, int width)
{
    char tmp[12];
    int n = 0;
    do {
        u32 d = v % base;
        tmp[n++] = (char)(d < 10 ? '0' + d : 'a' + d - 10);
        v /= base;
    } while (v);
    while (n < width)
        tmp[n++] = '0';
    while (n)
        *p++ = tmp[--n];
    return p;
}

enum log_level { LOG_INFO, LOG_WARN, LOG_ERROR, LOG_FATAL };
static const char *const level_tag[] = { "[INFO] ", "[WARN] ", "[ERROR] ", "[FATAL] " };

/* Format to the console (stderr). Supports %s %c %d %u %x and a zero-padded
   width for %x/%u (e.g. %08x). */
static void vlog(int level, const char *fmt, va_list ap)
{
    char buf[256];
    char *p = buf, *end = buf + sizeof buf - 16;
    for (const char *f = "pcipoke-agent: "; *f;)
        *p++ = *f++;
    for (const char *f = level_tag[level]; *f;)
        *p++ = *f++;
    while (*fmt && p < end) {
        if (*fmt != '%') {
            *p++ = *fmt++;
            continue;
        }
        fmt++;
        int width = 0;
        while (*fmt >= '0' && *fmt <= '9')
            width = width * 10 + (*fmt++ - '0');
        switch (*fmt++) {
        case 's': {
            const char *str = va_arg(ap, const char *);
            while (*str && p < end)
                *p++ = *str++;
            break;
        }
        case 'c':
            *p++ = (char)va_arg(ap, int);
            break;
        case 'd': {
            s32 v = va_arg(ap, s32);
            if (v < 0) {
                *p++ = '-';
                v = -v;
            }
            p = put_u32(p, (u32)v, 10, width);
            break;
        }
        case 'u':
            p = put_u32(p, va_arg(ap, u32), 10, width);
            break;
        case 'x':
            p = put_u32(p, va_arg(ap, u32), 16, width);
            break;
        default:
            *p++ = '?';
        }
    }
    *p++ = '\n';
    sys_write(2, buf, (size_t)(p - buf));
}

#define DEFINE_LOG(name, level)                 \
    static void name(const char *fmt, ...)      \
    {                                           \
        va_list ap;                             \
        va_start(ap, fmt);                      \
        vlog(level, fmt, ap);                   \
        va_end(ap);                             \
    }
DEFINE_LOG(log_info, LOG_INFO)
DEFINE_LOG(log_warn, LOG_WARN)
DEFINE_LOG(log_error, LOG_ERROR)

static void fatal(const char *fmt, ...) __attribute__((noreturn));

/* ------------------------------------------------------------ state */

struct window {
    u32 base;
    u32 size;
    u8 *ptr;
    u32 stamp;
};

static struct {
    /* options */
    int fake, beacon, use_wd;
    u16 port;
    const char *ifname;
    /* resources */
    int memfd, wdfd, iopl_ok, beacon_fd, listen_fd;
    u64 last_kick;
    struct window win[NWIN];
    u32 win_clock;
    /* identity */
    u8 boot_id[16];
    u32 instance;
    u32 resv_base, resv_size;
    /* fake mode */
    u8 *fake_mem;
} g;

static u8 fake_cfg[256 * 256];          /* bus 0 only: (dev << 3 | fn) * 256 + offset */
static u8 fake_ports[65536 + 4];

static u8 reqbuf[PP_MAX_BUFFERED + 16];
static u8 repbuf[PP_MAX_BUFFERED + 64];
static u8 iobuf[CHUNK];
static u8 filebuf[16384];

/* ------------------------------------------------------------ watchdog */

static void wd_kick(void)
{
    if (g.wdfd < 0)
        return;
    u64 t = now_us();
    if (t - g.last_kick < 1000000u)
        return;
    g.last_kick = t;
    sys_write(g.wdfd, "k", 1);          /* anything but 'V', which would allow a magic close */
}

/* Log a [FATAL] message, shut the agent's services down and halt. The halt
   keeps the watchdog fed so the message stays on the console instead of the
   board rebooting; fix the cause and reset the board. */
static void fatal(const char *fmt, ...)
{
    va_list ap;
    va_start(ap, fmt);
    vlog(LOG_FATAL, fmt, ap);
    va_end(ap);
    if (g.listen_fd >= 0)
        sys_close(g.listen_fd);
    if (g.beacon_fd >= 0)
        sys_close(g.beacon_fd);
    for (int i = 0; i < NWIN; i++)
        if (g.win[i].ptr)
            sys_munmap(g.win[i].ptr, g.win[i].size);
    if (g.memfd >= 0)
        sys_close(g.memfd);
    log_info("agent halted");
    for (;;) {
        sleep_us(1000000);
        wd_kick();
    }
}

/* ------------------------------------------------------------ physical memory */

/* Pointer to physical address addr and the number of bytes mapped from there
   to the end of its window (*avail). On failure returns 0 and sets *err. */
static volatile u8 *phys_ptr(u32 addr, u32 *avail, u32 *err)
{
    if (g.fake) {
        if (addr >= FAKE_MEM_SIZE) {
            *err = EFAULT;
            return 0;
        }
        *avail = FAKE_MEM_SIZE - addr;
        return g.fake_mem + addr;
    }
    if (g.memfd < 0) {
        *err = 9;                       /* EBADF: /dev/mem didn't open */
        return 0;
    }
    g.win_clock++;
    for (int i = 0; i < NWIN; i++) {
        struct window *w = &g.win[i];
        if (w->ptr && addr - w->base < w->size) {
            w->stamp = g.win_clock;
            *avail = w->size - (addr - w->base);
            return w->ptr + (addr - w->base);
        }
    }
    int victim = 0;
    for (int i = 1; i < NWIN; i++)
        if (!g.win[i].ptr || (g.win[victim].ptr && g.win[i].stamp < g.win[victim].stamp))
            victim = i;
    struct window *w = &g.win[victim];
    if (w->ptr) {
        sys_munmap(w->ptr, w->size);
        w->ptr = 0;
    }
    /* Try a whole 1 MB window; fall back to a single page if the window spans
       ranges the kernel won't map together. */
    u32 base = addr & ~(WIN_SIZE - 1), size = WIN_SIZE;
    void *p = sys_mmap2(0, size, PROT_READ | PROT_WRITE, MAP_SHARED, g.memfd, base >> 12);
    if (IS_ERR(p)) {
        base = addr & ~(PAGE_SIZE - 1);
        size = PAGE_SIZE;
        p = sys_mmap2(0, size, PROT_READ | PROT_WRITE, MAP_SHARED, g.memfd, base >> 12);
        if (IS_ERR(p)) {
            *err = (u32)-(long)p;
            return 0;
        }
    }
    w->base = base;
    w->size = size;
    w->ptr = p;
    w->stamp = g.win_clock;
    *avail = size - (addr - base);
    return w->ptr + (addr - base);
}

static u32 mem_read(volatile u8 *p, u8 width)
{
    switch (width) {
    case 1: return *(volatile u8 *)p;
    case 2: return *(volatile u16 *)p;
    default: return *(volatile u32 *)p;
    }
}

static void mem_write(volatile u8 *p, u8 width, u32 v)
{
    switch (width) {
    case 1: *(volatile u8 *)p = (u8)v; break;
    case 2: *(volatile u16 *)p = (u16)v; break;
    default: *(volatile u32 *)p = v; break;
    }
}

static int width_ok(u8 w) { return w == 1 || w == 2 || w == 4; }

/* Copy n bytes of physical memory at addr into dst with width-sized reads. */
static int phys_read_block(u8 *dst, u32 addr, u32 n, u8 width, u32 *err)
{
    while (n) {
        u32 avail;
        volatile u8 *p = phys_ptr(addr, &avail, err);
        if (!p)
            return -1;
        u32 k = n < avail ? n : avail;
        for (u32 i = 0; i < k; i += width) {
            u32 v = mem_read(p + i, width);
            memcpy(dst + i, &v, width);
        }
        dst += k;
        addr += k;
        n -= k;
    }
    return 0;
}

static int phys_write_block(u32 addr, const u8 *src, u32 n, u8 width, u32 *err)
{
    while (n) {
        u32 avail;
        volatile u8 *p = phys_ptr(addr, &avail, err);
        if (!p)
            return -1;
        u32 k = n < avail ? n : avail;
        for (u32 i = 0; i < k; i += width) {
            u32 v = 0;
            memcpy(&v, src + i, width);
            mem_write(p + i, width, v);
        }
        src += k;
        addr += k;
        n -= k;
    }
    return 0;
}

/* ------------------------------------------------------------ ports and config space */

static u32 port_in(u16 port, u8 width)
{
    if (g.fake) {
        u32 v = 0;
        memcpy(&v, &fake_ports[port], width);
        return v;
    }
    switch (width) {
    case 1: return inb(port);
    case 2: return inw(port);
    default: return inl(port);
    }
}

static void port_out(u16 port, u8 width, u32 v)
{
    if (g.fake) {
        memcpy(&fake_ports[port], &v, width);
        return;
    }
    switch (width) {
    case 1: outb(port, (u8)v); break;
    case 2: outw(port, (u16)v); break;
    default: outl(port, v); break;
    }
}

/* Configuration mechanism #1 (ports 0xCF8/0xCFC). */
static u32 cfg_read(u16 bdf, u16 off, u8 width)
{
    if (g.fake) {
        if (bdf >> 8)
            return width == 4 ? 0xFFFFFFFFu : (1u << (width * 8)) - 1;
        u32 v = 0;
        memcpy(&v, &fake_cfg[(bdf & 0xFF) * 256 + off], width);
        return v;
    }
    outl(0xCF8, 0x80000000u | ((u32)bdf << 8) | (off & 0xFC));
    switch (width) {
    case 1: return inb(0xCFC + (off & 3));
    case 2: return inw(0xCFC + (off & 2));
    default: return inl(0xCFC);
    }
}

static void cfg_write(u16 bdf, u16 off, u8 width, u32 v)
{
    if (g.fake) {
        if (!(bdf >> 8))
            memcpy(&fake_cfg[(bdf & 0xFF) * 256 + off], &v, width);
        return;
    }
    outl(0xCF8, 0x80000000u | ((u32)bdf << 8) | (off & 0xFC));
    switch (width) {
    case 1: outb(0xCFC + (off & 3), (u8)v); break;
    case 2: outw(0xCFC + (off & 2), (u16)v); break;
    default: outl(0xCFC, v); break;
    }
}

/* ------------------------------------------------------------ text parsing */

static long read_file(const char *path, u8 *buf, u32 cap)
{
    long fd = sys_open(path, O_RDONLY | O_CLOEXEC, 0);
    if (IS_ERR(fd))
        return fd;
    u32 n = 0;
    for (;;) {
        long r = sys_read((int)fd, buf + n, cap - 1 - n);
        if (r == -EINTR)
            continue;
        if (r <= 0)
            break;
        n += (u32)r;
        if (n >= cap - 1)
            break;
    }
    sys_close((int)fd);
    buf[n] = 0;
    return n;
}

static int hexval(char c)
{
    if (c >= '0' && c <= '9') return c - '0';
    if (c >= 'a' && c <= 'f') return c - 'a' + 10;
    if (c >= 'A' && c <= 'F') return c - 'A' + 10;
    return -1;
}

/* Parse a hex number (optional 0x). Keeps the low 64 bits. */
static u64 parse_hex(const char **sp)
{
    const char *s = *sp;
    u64 v = 0;
    if (s[0] == '0' && (s[1] == 'x' || s[1] == 'X'))
        s += 2;
    for (int d; (d = hexval(*s)) >= 0; s++)
        v = (v << 4) | (u32)d;
    *sp = s;
    return v;
}

/* Parse a kernel-style number: decimal or 0x hex, optional K/M/G suffix. */
static u64 parse_memsize(const char **sp)
{
    const char *s = *sp;
    u64 v = 0;
    if (s[0] == '0' && (s[1] == 'x' || s[1] == 'X')) {
        v = parse_hex(&s);
    } else {
        while (*s >= '0' && *s <= '9')
            v = v * 10 + (u32)(*s++ - '0');
    }
    switch (*s) {
    case 'k': case 'K': v <<= 10; s++; break;
    case 'm': case 'M': v <<= 20; s++; break;
    case 'g': case 'G': v <<= 30; s++; break;
    }
    *sp = s;
    return v;
}

static u32 parse_dec(const char *s)
{
    u32 v = 0;
    while (*s >= '0' && *s <= '9')
        v = v * 10 + (u32)(*s++ - '0');
    return v;
}

/* ------------------------------------------------------------ startup information */

/* Parse the kernel's "xxxxxxxx-xxxx-xxxx-xxxx-xxxxxxxxxxxx" boot id. */
static int parse_boot_id(const char *text, u8 out[16])
{
    int n = 0;
    memset(out, 0, 16);
    for (const char *s = text; *s && *s != '\n' && n < 32; s++) {
        int d = hexval(*s);
        if (d < 0) {
            if (*s != '-')
                break;
            continue;
        }
        out[n / 2] |= (u8)(n & 1 ? d : d << 4);
        n++;
    }
    if (n != 32) {
        memset(out, 0, 16);
        return -1;
    }
    return 0;
}

static void load_boot_id(void)
{
    memset(g.boot_id, 0, sizeof g.boot_id);
    if (read_file("/proc/sys/kernel/random/boot_id", filebuf, sizeof filebuf) > 0)
        parse_boot_id((const char *)filebuf, g.boot_id);
}

static void bump_instance(void)
{
    const char *path = g.fake ? FAKE_INSTANCE_FILE : INSTANCE_FILE;
    u32 n = 0;
    if (read_file(path, filebuf, sizeof filebuf) > 0)
        n = parse_dec((const char *)filebuf);
    g.instance = n + 1;
    char text[16];
    char *e = put_u32(text, g.instance, 10, 0);
    *e++ = '\n';
    long fd = sys_open(path, O_WRONLY | O_CREAT | O_TRUNC | O_CLOEXEC, 0644);
    if (!IS_ERR(fd)) {
        sys_write((int)fd, text, (size_t)(e - text));
        sys_close((int)fd);
    }
}

/* Find memmap=SIZE$ADDR on the kernel command line and check that /proc/iomem
   shows that range inside a top-level "reserved" entry and outside "System RAM".
   Returns 0 and the range, or one of the RESV_ failure codes. The range is
   reported even on failure, for the log message. */
enum { RESV_OK = 0, RESV_NONE = -1, RESV_ABOVE_4G = -2, RESV_NOT_RESERVED = -3, RESV_OVERLAPS_RAM = -4 };

static int startswith_nocase(const char *s, const char *prefix)
{
    for (; *prefix; s++, prefix++) {
        char a = *s, b = *prefix;
        if (a >= 'A' && a <= 'Z')
            a = (char)(a + 32);
        if (b >= 'A' && b <= 'Z')
            b = (char)(b + 32);
        if (a != b)
            return 0;
    }
    return 1;
}

static int parse_reserved(const char *cmdline, const char *iomem, u32 *rbase, u32 *rsize)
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

static void find_reserved(void)
{
    static char cmdline[4096];
    g.resv_base = g.resv_size = 0;
    if (g.fake) {
        g.resv_base = FAKE_RESV_BASE;
        g.resv_size = FAKE_RESV_SIZE;
        return;
    }
    if (read_file("/proc/cmdline", (u8 *)cmdline, sizeof cmdline) <= 0)
        return;
    if (read_file("/proc/iomem", filebuf, sizeof filebuf) <= 0)
        filebuf[0] = 0;
    u32 base = 0, size = 0;
    int r = parse_reserved(cmdline, (const char *)filebuf, &base, &size);
    switch (r) {
    case RESV_OK:
        g.resv_base = base;
        g.resv_size = size;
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

/* ------------------------------------------------------------ PCI device list */

static int parse_bdf_name(const char *name, u16 *bdf)
{
    /* "dddd:bb:dd.f" */
    const char *s = name;
    if (strlen(name) != 12 || name[4] != ':' || name[7] != ':' || name[10] != '.')
        return -1;
    u64 domain = parse_hex(&s);
    if (domain != 0 || *s != ':')
        return -1;
    s++;
    u32 bus = (u32)parse_hex(&s);
    s++;
    u32 dev = (u32)parse_hex(&s);
    s++;
    u32 fn = (u32)parse_hex(&s);
    if (bus > 255 || dev > 31 || fn > 7)
        return -1;
    *bdf = (u16)(bus << 8 | dev << 3 | fn);
    return 0;
}

static void fill_dev_config(struct pp_pci_dev *d)
{
    u32 id = cfg_read(d->bdf, 0x00, 4);
    u32 cls = cfg_read(d->bdf, 0x08, 4);
    u32 hdr = cfg_read(d->bdf, 0x0C, 4);
    u32 sub = cfg_read(d->bdf, 0x2C, 4);
    d->vendor = (u16)id;
    d->device = (u16)(id >> 16);
    d->revision = (u8)cls;
    d->class_code = cls >> 8;
    d->header_type = (u8)(hdr >> 16);
    if ((d->header_type & 0x7F) == 0) {
        d->subsys_vendor = (u16)sub;
        d->subsys_id = (u16)(sub >> 16);
    }
}

/* Parse a sysfs "resource" file: one "start end flags" line per resource,
   BAR0-5 then the expansion ROM. */
static void parse_resources(struct pp_pci_dev *d, const char *s)
{
    for (int i = 0; i < 7 && *s; i++) {
        u64 start = parse_hex(&s);
        while (*s == ' ')
            s++;
        u64 end = parse_hex(&s);
        while (*s == ' ')
            s++;
        u64 flags = parse_hex(&s);
        while (*s && *s != '\n')
            s++;
        if (*s)
            s++;
        if (end > start || (start && end == start)) {
            d->bars[i].start = (u32)start;
            d->bars[i].size = (u32)(end - start + 1);
        }
        d->bars[i].flags = (u32)flags;
    }
}

static void fill_dev_resources(struct pp_pci_dev *d, const char *name)
{
    char path[64];
    char *p = path;
    for (const char *s = "/sys/bus/pci/devices/"; *s;)
        *p++ = *s++;
    for (const char *s = name; *s;)
        *p++ = *s++;
    for (const char *s = "/resource"; *s;)
        *p++ = *s++;
    *p = 0;
    if (read_file(path, filebuf, sizeof filebuf) > 0)
        parse_resources(d, (const char *)filebuf);
}

static int list_devices(struct pp_pci_dev *devs)
{
    int n = 0;
    if (g.fake) {
        for (u32 df = 0; df < 256 && n < MAX_DEVS; df++) {
            if ((u16)cfg_read((u16)df, 0, 2) == 0xFFFF)
                continue;
            memset(&devs[n], 0, sizeof devs[n]);
            devs[n].bdf = (u16)df;
            fill_dev_config(&devs[n]);
            u32 bar0 = cfg_read((u16)df, 0x10, 4);
            if (bar0 & ~0xFu) {
                devs[n].bars[0].start = bar0 & ~0xFu;
                devs[n].bars[0].size = 0x01000000u;
                devs[n].bars[0].flags = 0x00002200u;
            }
            n++;
        }
        return n;
    }
    long fd = sys_open("/sys/bus/pci/devices", O_RDONLY | O_DIRECTORY | O_CLOEXEC, 0);
    if (IS_ERR(fd))
        return 0;
    for (;;) {
        long r = sys_getdents64((int)fd, iobuf, sizeof iobuf);
        if (r <= 0)
            break;
        for (long pos = 0; pos < r;) {
            struct linux_dirent64 *e = (struct linux_dirent64 *)(iobuf + pos);
            pos += e->d_reclen;
            u16 bdf;
            if (n >= MAX_DEVS || parse_bdf_name(e->d_name, &bdf))
                continue;
            memset(&devs[n], 0, sizeof devs[n]);
            devs[n].bdf = bdf;
            if (g.iopl_ok)
                fill_dev_config(&devs[n]);
            fill_dev_resources(&devs[n], e->d_name);
            n++;
        }
    }
    sys_close((int)fd);
    /* directory order is arbitrary: sort by bdf */
    for (int i = 1; i < n; i++) {
        struct pp_pci_dev t = devs[i];
        int j = i;
        while (j > 0 && devs[j - 1].bdf > t.bdf) {
            devs[j] = devs[j - 1];
            j--;
        }
        devs[j] = t;
    }
    return n;
}

/* ------------------------------------------------------------ command execution */

static u32 put_hdr(u8 *out, u8 type, u32 len)
{
    out[0] = type;
    out[1] = (u8)len;
    out[2] = (u8)(len >> 8);
    out[3] = (u8)(len >> 16);
    return PP_HEADER_SIZE + len;
}

static u32 put_err(u8 *out, u16 code, u32 detail)
{
    struct pp_error_rep e = { code, 0, detail };
    memcpy(out + PP_HEADER_SIZE, &e, sizeof e);
    return put_hdr(out, PP_CMD_ERROR, sizeof e);
}

static u32 put_value(u8 *out, u8 type, u32 value)
{
    memcpy(out + PP_HEADER_SIZE, &value, 4);
    return put_hdr(out, type, 4);
}

/* Validate a block request's geometry. Returns 0 or an error code. */
static u16 check_block(u32 addr, u8 width, u32 row_bytes, u32 pitch, u32 rows, u64 *total)
{
    if (!width_ok(width) || (addr | row_bytes | pitch) & (width - 1u))
        return PP_ERR_BAD_ARG;
    *total = (u64)row_bytes * rows;
    if (rows && (u64)addr + (u64)pitch * (rows - 1) + row_bytes > 0x100000000ull)
        return PP_ERR_BAD_ARG;
    return 0;
}

static u32 do_info(u8 *out, u32 cap)
{
    static struct pp_pci_dev devs[MAX_DEVS];
    struct pp_info_rep r;
    struct sysinfo si;
    memset(&r, 0, sizeof r);
    r.proto_version = PP_PROTO_VERSION;
    r.agent_version = AGENT_VERSION;
    memcpy(r.boot_id, g.boot_id, 16);
    r.instance = g.instance;
    if (!IS_ERR(sys_sysinfo(&si))) {
        r.mem_total_kb = (u32)(((u64)si.totalram * si.mem_unit) >> 10);
        r.mem_free_kb = (u32)(((u64)si.freeram * si.mem_unit) >> 10);
    }
    r.resv_base = g.resv_base;
    r.resv_size = g.resv_size;
    r.flags = (g.fake ? 1u : 0) | (g.wdfd >= 0 ? 2u : 0) | (g.iopl_ok ? 4u : 0);
    int n = list_devices(devs);
    u32 len = sizeof r + (u32)n * sizeof devs[0];
    if (PP_HEADER_SIZE + len + ERR_REPLY_SIZE > cap)
        return put_err(out, PP_ERR_TOO_BIG, len);
    memcpy(out + PP_HEADER_SIZE, &r, sizeof r);
    memcpy(out + PP_HEADER_SIZE + sizeof r, devs, (u32)n * sizeof devs[0]);
    return put_hdr(out, PP_CMD_INFO, len);
}

static u32 exec_cmd(u8 type, const u8 *p, u32 len, u8 *out, u32 cap, int in_batch);

static u32 do_batch(const u8 *p, u32 len, u8 *out, u32 cap)
{
    u32 pos = PP_HEADER_SIZE, in = 0;
    while (in < len) {
        if (cap - pos < 32) {           /* keep room for a small reply plus a later error */
            pos += put_err(out + pos, PP_ERR_TOO_BIG, in);
            break;
        }
        if (len - in < PP_HEADER_SIZE) {
            pos += put_err(out + pos, PP_ERR_BAD_LEN, in);
            break;
        }
        u8 sub = p[in];
        u32 sublen = p[in + 1] | (u32)p[in + 2] << 8 | (u32)p[in + 3] << 16;
        in += PP_HEADER_SIZE;
        if (sublen > len - in) {
            pos += put_err(out + pos, PP_ERR_BAD_LEN, in - PP_HEADER_SIZE);
            break;
        }
        u32 n = exec_cmd(sub, p + in, sublen, out + pos, cap - pos, 1);
        int failed = out[pos] == PP_CMD_ERROR;
        pos += n;
        in += sublen;
        if (failed)
            break;
    }
    return put_hdr(out, PP_CMD_BATCH, pos - PP_HEADER_SIZE);
}

/* Execute one buffered command. Writes its reply (or an ERROR) to out and
   returns the reply's total size. cap must be at least ERR_REPLY_SIZE; a
   successful reply always leaves ERR_REPLY_SIZE bytes free, so a batch can
   still report an error after it. */
static u32 exec_cmd(u8 type, const u8 *p, u32 len, u8 *out, u32 cap, int in_batch)
{
    u32 err = 0;
#define NEED_LEN(n) do { if (len != (n)) return put_err(out, PP_ERR_BAD_LEN, len); } while (0)
#define NEED_IOPL() do { if (!g.iopl_ok) return put_err(out, PP_ERR_NO_IOPL, 0); } while (0)
    switch (type) {
    case PP_CMD_INFO:
        NEED_LEN(0);
        return do_info(out, cap);

    case PP_CMD_PING:
        NEED_LEN(0);
        return put_hdr(out, PP_CMD_PING, 0);

    case PP_CMD_CFG_RD: {
        struct pp_cfg_rd_req r;
        NEED_LEN(sizeof r);
        memcpy(&r, p, sizeof r);
        NEED_IOPL();
        if (!width_ok(r.width) || r.offset >= 256 || (r.offset & (r.width - 1u)))
            return put_err(out, PP_ERR_BAD_ARG, 0);
        return put_value(out, PP_CMD_CFG_RD, cfg_read(r.bdf, r.offset, r.width));
    }

    case PP_CMD_CFG_WR: {
        struct pp_cfg_wr_req r;
        NEED_LEN(sizeof r);
        memcpy(&r, p, sizeof r);
        NEED_IOPL();
        if (!width_ok(r.width) || r.offset >= 256 || (r.offset & (r.width - 1u)))
            return put_err(out, PP_ERR_BAD_ARG, 0);
        cfg_write(r.bdf, r.offset, r.width, r.value);
        return put_hdr(out, PP_CMD_CFG_WR, 0);
    }

    case PP_CMD_RD: {
        struct pp_rd_req r;
        u32 avail;
        NEED_LEN(sizeof r);
        memcpy(&r, p, sizeof r);
        if (!width_ok(r.width) || (r.addr & (r.width - 1u)))
            return put_err(out, PP_ERR_BAD_ARG, 0);
        volatile u8 *m = phys_ptr(r.addr, &avail, &err);
        if (!m)
            return put_err(out, PP_ERR_MAP, err);
        return put_value(out, PP_CMD_RD, mem_read(m, r.width));
    }

    case PP_CMD_WR: {
        struct pp_wr_req r;
        u32 avail;
        NEED_LEN(sizeof r);
        memcpy(&r, p, sizeof r);
        if (!width_ok(r.width) || (r.addr & (r.width - 1u)))
            return put_err(out, PP_ERR_BAD_ARG, 0);
        volatile u8 *m = phys_ptr(r.addr, &avail, &err);
        if (!m)
            return put_err(out, PP_ERR_MAP, err);
        mem_write(m, r.width, r.value);
        return put_hdr(out, PP_CMD_WR, 0);
    }

    case PP_CMD_IN: {
        struct pp_in_req r;
        NEED_LEN(sizeof r);
        memcpy(&r, p, sizeof r);
        NEED_IOPL();
        if (!width_ok(r.width) || (u32)r.port + r.width > 0x10000u)
            return put_err(out, PP_ERR_BAD_ARG, 0);
        return put_value(out, PP_CMD_IN, port_in(r.port, r.width));
    }

    case PP_CMD_OUT: {
        struct pp_out_req r;
        NEED_LEN(sizeof r);
        memcpy(&r, p, sizeof r);
        NEED_IOPL();
        if (!width_ok(r.width) || (u32)r.port + r.width > 0x10000u)
            return put_err(out, PP_ERR_BAD_ARG, 0);
        port_out(r.port, r.width, r.value);
        return put_hdr(out, PP_CMD_OUT, 0);
    }

    case PP_CMD_BLK_RD: {
        struct pp_blk_rd_req r;
        u64 total;
        NEED_LEN(sizeof r);
        memcpy(&r, p, sizeof r);
        u16 e = check_block(r.addr, r.width, r.row_bytes, r.pitch, r.rows, &total);
        if (e)
            return put_err(out, e, 0);
        if (PP_HEADER_SIZE + total + ERR_REPLY_SIZE > cap)
            return put_err(out, PP_ERR_TOO_BIG, (u32)(total > 0xFFFFFFFFu ? 0xFFFFFFFFu : total));
        u8 *dst = out + PP_HEADER_SIZE;
        for (u32 i = 0; i < r.rows; i++, dst += r.row_bytes)
            if (phys_read_block(dst, r.addr + i * r.pitch, r.row_bytes, r.width, &err))
                return put_err(out, PP_ERR_MAP, err);
        return put_hdr(out, PP_CMD_BLK_RD, (u32)total);
    }

    case PP_CMD_BLK_WR: {
        struct pp_blk_wr_req r;
        u64 total;
        if (len < sizeof r)
            return put_err(out, PP_ERR_BAD_LEN, len);
        memcpy(&r, p, sizeof r);
        u32 n = len - sizeof r;
        u16 e = check_block(r.addr, r.width, n, n, 1, &total);
        if (e)
            return put_err(out, e, 0);
        if (phys_write_block(r.addr, p + sizeof r, n, r.width, &err))
            return put_err(out, PP_ERR_MAP, err);
        return put_hdr(out, PP_CMD_BLK_WR, 0);
    }

    case PP_CMD_POLL: {
        struct pp_poll_req r;
        u32 avail;
        NEED_LEN(sizeof r);
        memcpy(&r, p, sizeof r);
        if (!width_ok(r.width) || (r.addr & (r.width - 1u)))
            return put_err(out, PP_ERR_BAD_ARG, 0);
        volatile u8 *m = phys_ptr(r.addr, &avail, &err);
        if (!m)
            return put_err(out, PP_ERR_MAP, err);
        u64 start = now_us();
        for (;;) {
            u32 v = mem_read(m, r.width);
            if ((v & r.mask) == r.expect)
                return put_value(out, PP_CMD_POLL, v);
            if (now_us() - start >= r.timeout_us)
                return put_err(out, PP_ERR_TIMEOUT, v);
            wd_kick();
        }
    }

    case PP_CMD_DELAY: {
        struct pp_delay_req r;
        NEED_LEN(sizeof r);
        memcpy(&r, p, sizeof r);
        if (r.us >= 2000) {
            for (u32 left = r.us; left;) {
                u32 step = left > 500000u ? 500000u : left;
                sleep_us(step);
                left -= step;
                wd_kick();
            }
        } else {
            u64 start = now_us();
            while (now_us() - start < r.us) {}
        }
        return put_hdr(out, PP_CMD_DELAY, 0);
    }

    case PP_CMD_BATCH:
        if (in_batch)
            return put_err(out, PP_ERR_NOT_ALLOWED, type);
        return do_batch(p, len, out, cap);

    case PP_CMD_REBOOT:
        return put_err(out, PP_ERR_NOT_ALLOWED, type);   /* only allowed on its own */

    default:
        return put_err(out, PP_ERR_BAD_CMD, type);
    }
#undef NEED_LEN
#undef NEED_IOPL
}

/* ------------------------------------------------------------ socket I/O */

/* Receive exactly n bytes. While nothing has arrived and idle_ok is set, wait
   forever (kicking the watchdog); once a message has started, give up if the
   client stalls for STALL_US. Returns 0, or -1 if the connection is gone. */
static int recv_all(int fd, u8 *buf, u32 n, int idle_ok)
{
    u32 got = 0;
    u64 last = now_us();
    while (got < n) {
        struct pollfd pfd = { fd, POLLIN, 0 };
        long r = sys_poll(&pfd, 1, 1000);
        wd_kick();
        if (r == 0) {
            if ((got || !idle_ok) && now_us() - last > STALL_US) {
                log_warn("client stalled mid-message, dropping it");
                return -1;
            }
            continue;
        }
        if (r < 0) {
            if (r == -EINTR)
                continue;
            return -1;
        }
        r = sys_recv(fd, buf + got, n - got, 0);
        if (r == -EINTR || r == -EAGAIN)
            continue;
        if (r <= 0)
            return -1;
        got += (u32)r;
        last = now_us();
    }
    return 0;
}

static int send_all(int fd, const u8 *buf, u32 n)
{
    while (n) {
        long r = sys_sendto(fd, buf, n, MSG_NOSIGNAL, 0, 0);
        if (r == -EINTR || r == -EAGAIN)
            continue;
        if (r <= 0)
            return -1;
        buf += r;
        n -= (u32)r;
        wd_kick();
    }
    return 0;
}

static int drain(int fd, u32 n)
{
    while (n) {
        u32 k = n < CHUNK ? n : CHUNK;
        if (recv_all(fd, iobuf, k, 0))
            return -1;
        n -= k;
    }
    return 0;
}

static int send_error(int fd, u16 code, u32 detail)
{
    u8 buf[ERR_REPLY_SIZE];
    return send_all(fd, buf, put_err(buf, code, detail));
}

/* BLK_RD on its own: stream the reply instead of buffering it. */
static int stream_blk_rd(int fd, const u8 *p, u32 len)
{
    struct pp_blk_rd_req r;
    u64 total;
    u32 err = 0;
    if (len != sizeof r)
        return send_error(fd, PP_ERR_BAD_LEN, len);
    memcpy(&r, p, sizeof r);
    u16 e = check_block(r.addr, r.width, r.row_bytes, r.pitch, r.rows, &total);
    if (e)
        return send_error(fd, e, 0);
    if (total > PP_MAX_PAYLOAD)
        return send_error(fd, PP_ERR_TOO_BIG, (u32)(total > 0xFFFFFFFFu ? 0xFFFFFFFFu : total));
    /* Check the first row maps before committing to a reply header. */
    if (r.rows && r.row_bytes) {
        u32 avail;
        if (!phys_ptr(r.addr, &avail, &err))
            return send_error(fd, PP_ERR_MAP, err);
    }
    u8 hdr[PP_HEADER_SIZE];
    put_hdr(hdr, PP_CMD_BLK_RD, (u32)total);
    if (send_all(fd, hdr, sizeof hdr))
        return -1;
    for (u32 i = 0; i < r.rows; i++) {
        u32 addr = r.addr + i * r.pitch;
        for (u32 done = 0; done < r.row_bytes;) {
            u32 k = r.row_bytes - done < CHUNK ? r.row_bytes - done : CHUNK;
            if (phys_read_block(iobuf, addr + done, k, r.width, &err)) {
                /* The header is already out: the only way to signal this is to drop the client. */
                log_error("BLK_RD: mapping %08x failed (errno %u) mid-reply, dropping client", addr + done, err);
                return -1;
            }
            if (send_all(fd, iobuf, k))
                return -1;
            done += k;
        }
    }
    return 0;
}

/* BLK_WR on its own: stream the data straight into memory. */
static int stream_blk_wr(int fd, u32 len)
{
    struct pp_blk_wr_req r;
    u64 total;
    u32 err = 0;
    if (len < sizeof r) {
        if (drain(fd, len))
            return -1;
        return send_error(fd, PP_ERR_BAD_LEN, len);
    }
    if (recv_all(fd, (u8 *)&r, sizeof r, 0))
        return -1;
    u32 n = len - sizeof r;
    u16 e = check_block(r.addr, r.width, n, n, 1, &total);
    if (e) {
        if (drain(fd, n))
            return -1;
        return send_error(fd, e, 0);
    }
    u32 addr = r.addr;
    u16 fail = 0;
    while (n) {
        u32 k = n < CHUNK ? n : CHUNK;
        if (recv_all(fd, iobuf, k, 0))
            return -1;
        if (!fail && phys_write_block(addr, iobuf, k, r.width, &err))
            fail = PP_ERR_MAP;          /* keep reading so the stream stays in step */
        addr += k;
        n -= k;
    }
    if (fail)
        return send_error(fd, fail, err);
    u8 hdr[PP_HEADER_SIZE];
    return send_all(fd, hdr, put_hdr(hdr, PP_CMD_BLK_WR, 0));
}

/* Returns 0 if the request was refused (an error was sent and the connection
   stays up), -1 once the connection is closed. */
static int do_reboot(int fd, const u8 *p, u32 len)
{
    struct pp_reboot_req r;
    if (len != sizeof r)
        return send_error(fd, PP_ERR_BAD_LEN, len);
    memcpy(&r, p, sizeof r);
    if (r.mode > 2)
        return send_error(fd, PP_ERR_BAD_ARG, r.mode);
    if (r.mode && !g.iopl_ok)
        return send_error(fd, PP_ERR_NO_IOPL, 0);
    u8 hdr[PP_HEADER_SIZE];
    send_all(fd, hdr, put_hdr(hdr, PP_CMD_REBOOT, 0));
    sys_shutdown(fd, SHUT_RDWR);
    sleep_us(200000);                   /* let the acknowledgement leave */
    if (g.fake) {
        log_info("REBOOT (mode %u) in fake mode: exiting", r.mode);
        sys_exit(0);
    }
    log_info("REBOOT mode %u", r.mode);
    sys_sync();
    if (r.mode == 0) {
        long e = sys_reboot(LINUX_REBOOT_CMD_RESTART);
        log_error("reboot() failed: errno %u", (u32)-e);
    } else {
        u8 v = r.mode == 1 ? 0x06 : 0x0E;
        outb(0xCF9, (u8)(v & ~0x04));   /* select the reset type, then trigger it */
        outb(0xCF9, v);
        sleep_us(1000000);
        log_error("port 0xCF9 reset didn't happen");
    }
    return -1;
}

/* ------------------------------------------------------------ connection handling */

static void serve(int fd)
{
    for (;;) {
        u8 hdr[PP_HEADER_SIZE];
        if (recv_all(fd, hdr, sizeof hdr, 1))
            return;
        u8 type = hdr[0];
        u32 len = hdr[1] | (u32)hdr[2] << 8 | (u32)hdr[3] << 16;
        if (type == PP_CMD_BLK_WR) {
            if (stream_blk_wr(fd, len))
                return;
            continue;
        }
        if (len > PP_MAX_BUFFERED) {
            if (drain(fd, len) || send_error(fd, PP_ERR_TOO_BIG, len))
                return;
            continue;
        }
        if (recv_all(fd, reqbuf, len, 0))
            return;
        if (type == PP_CMD_BLK_RD) {
            if (stream_blk_rd(fd, reqbuf, len))
                return;
            continue;
        }
        if (type == PP_CMD_REBOOT) {
            if (do_reboot(fd, reqbuf, len))
                return;
            continue;
        }
        /* A reply's payload may not exceed PP_MAX_BUFFERED. */
        u32 n = exec_cmd(type, reqbuf, len, repbuf, PP_HEADER_SIZE + PP_MAX_BUFFERED, 0);
        if (send_all(fd, repbuf, n))
            return;
    }
}

static void send_beacon(void)
{
    struct pp_beacon b;
    struct sockaddr_in to;
    memset(&b, 0, sizeof b);
    b.magic = PP_BEACON_MAGIC;
    b.version = PP_PROTO_VERSION;
    b.tcp_port = g.port;
    memcpy(b.boot_id, g.boot_id, 16);
    b.instance = g.instance;
    memset(&to, 0, sizeof to);
    to.sin_family = AF_INET;
    to.sin_port = htons(PP_BEACON_PORT);
    to.sin_addr = PP_BEACON_GROUP_S_ADDR;
    sys_sendto(g.beacon_fd, &b, sizeof b, MSG_NOSIGNAL, &to, sizeof to);
}

static void setup_beacon(void)
{
    long fd = sys_socket(AF_INET, SOCK_DGRAM | SOCK_CLOEXEC, 0);
    if (IS_ERR(fd)) {
        log_warn("beacon: socket failed (errno %u)", (u32)-fd);
        return;
    }
    struct ifreq_index ifr;
    memset(&ifr, 0, sizeof ifr);
    for (int i = 0; i < 15 && g.ifname[i]; i++)
        ifr.ifr_name[i] = g.ifname[i];
    long r = sys_ioctl((int)fd, SIOCGIFINDEX, &ifr);
    if (IS_ERR(r)) {
        log_warn("beacon: no interface %s (errno %u)", g.ifname, (u32)-r);
        sys_close((int)fd);
        return;
    }
    struct ip_mreqn mr = { 0, 0, ifr.ifr_ifindex };
    int ttl = 1;
    sys_setsockopt((int)fd, IPPROTO_IP, IP_MULTICAST_IF, &mr, sizeof mr);
    sys_setsockopt((int)fd, IPPROTO_IP, IP_MULTICAST_TTL, &ttl, sizeof ttl);
    g.beacon_fd = (int)fd;
    log_info("beacon: %s:%u via %s", PP_BEACON_GROUP, (u32)PP_BEACON_PORT, g.ifname);
}

static void usage(const char *arg)
{
    fatal("bad argument %s; usage: pcipoke-agent [-p port] [-b] [-i ifname] [-W] [-F]", arg);
}

static void fake_setup(void)
{
    void *p = sys_mmap2(0, FAKE_MEM_SIZE, PROT_READ | PROT_WRITE, MAP_PRIVATE | MAP_ANONYMOUS, -1, 0);
    if (IS_ERR(p))
        fatal("fake mode: can't allocate %u MB", FAKE_MEM_SIZE >> 20);
    g.fake_mem = p;
    memset(fake_cfg, 0xFF, sizeof fake_cfg);
    /* 00:00.0 Intel 82810E host bridge */
    u8 *c = &fake_cfg[(0 << 3 | 0) * 256];
    memset(c, 0, 256);
    u32 v = 0x71208086; memcpy(c + 0x00, &v, 4);
    v = 0x06000003;     memcpy(c + 0x08, &v, 4);
    /* 00:0a.0 ATI RAGE II (1002:4755), BAR0 at 32 MB */
    c = &fake_cfg[(0x0A << 3 | 0) * 256];
    memset(c, 0, 256);
    v = 0x47551002;     memcpy(c + 0x00, &v, 4);
    v = 0x0300009A;     memcpy(c + 0x08, &v, 4);
    v = 0x02000008;     memcpy(c + 0x10, &v, 4);
    g.iopl_ok = 1;
}

#ifndef PCIPOKE_NO_MAIN
void start_c(long *sp)
{
    int argc = (int)sp[0];
    char **argv = (char **)(sp + 1);

    g.port = PP_TCP_PORT;
    g.ifname = "eth0";
    g.use_wd = 1;
    g.memfd = g.wdfd = g.beacon_fd = g.listen_fd = -1;
    for (int i = 1; i < argc; i++) {
        const char *a = argv[i];
        if (streq(a, "-p") && i + 1 < argc) {
            u32 port = parse_dec(argv[++i]);
            if (!port || port > 65535)
                usage(argv[i]);
            g.port = (u16)port;
        } else if (streq(a, "-i") && i + 1 < argc) {
            g.ifname = argv[++i];
        } else if (streq(a, "-b")) {
            g.beacon = 1;
        } else if (streq(a, "-W")) {
            g.use_wd = 0;
        } else if (streq(a, "-F")) {
            g.fake = 1;
        } else {
            usage(a);
        }
    }

    if (g.fake) {
        fake_setup();
    } else {
        long fd = sys_open("/dev/mem", O_RDWR | O_SYNC | O_CLOEXEC, 0);
        if (IS_ERR(fd))
            fatal("can't open /dev/mem (errno %u)%s", (u32)-fd,
                  fd == -2 ? ": kernel needs CONFIG_DEVMEM" : "");
        g.memfd = (int)fd;
        long r = sys_iopl(3);
        if (IS_ERR(r))
            fatal("iopl failed (errno %u)%s", (u32)-r,
                  r == -38 ? ": kernel needs CONFIG_X86_IOPL_IOPERM" : "");
        g.iopl_ok = 1;
        if (g.use_wd) {
            fd = sys_open("/dev/watchdog", O_WRONLY | O_CLOEXEC, 0);
            if (IS_ERR(fd)) {
                log_warn("no watchdog (errno %u)", (u32)-fd);
            } else {
                g.wdfd = (int)fd;
                g.last_kick = 0;
                wd_kick();
            }
        }
    }
    load_boot_id();
    bump_instance();
    find_reserved();

    long lfd = sys_socket(AF_INET, SOCK_STREAM | SOCK_CLOEXEC, 0);
    if (IS_ERR(lfd))
        fatal("socket failed (errno %u)", (u32)-lfd);
    g.listen_fd = (int)lfd;
    int one = 1;
    sys_setsockopt((int)lfd, SOL_SOCKET, SO_REUSEADDR, &one, sizeof one);
    struct sockaddr_in sa;
    memset(&sa, 0, sizeof sa);
    sa.sin_family = AF_INET;
    sa.sin_port = htons(g.port);
    long r = sys_bind((int)lfd, &sa, sizeof sa);
    if (IS_ERR(r))
        fatal("bind to port %u failed (errno %u)", (u32)g.port, (u32)-r);
    sys_listen((int)lfd, 1);
    if (g.beacon)
        setup_beacon();

    log_info("agent %u, protocol %u, instance %u, port %u%s%s%s", (u32)AGENT_VERSION,
         (u32)PP_PROTO_VERSION, g.instance, (u32)g.port, g.fake ? ", FAKE MODE" : "",
         g.wdfd >= 0 ? ", watchdog" : "", g.resv_size ? ", DMA region" : "");
    if (g.resv_size)
        log_info("DMA region %08x-%08x", g.resv_base, g.resv_base + g.resv_size - 1);

    for (;;) {
        struct pollfd pfd = { (int)lfd, POLLIN, 0 };
        long pr = sys_poll(&pfd, 1, 1000);
        wd_kick();
        if (pr == 0) {
            if (g.beacon_fd >= 0)
                send_beacon();
            continue;
        }
        if (pr < 0)
            continue;
        struct sockaddr_in peer;
        s32 plen = sizeof peer;
        long cfd = sys_accept4((int)lfd, &peer, &plen, SOCK_CLOEXEC);
        if (IS_ERR(cfd))
            continue;
        sys_setsockopt((int)cfd, IPPROTO_TCP, TCP_NODELAY, &one, sizeof one);
        u32 ip = peer.sin_addr;
        log_info("client %u.%u.%u.%u connected", ip & 0xFF, (ip >> 8) & 0xFF, (ip >> 16) & 0xFF, ip >> 24);
        serve((int)cfd);
        sys_close((int)cfd);
        log_info("client disconnected");
    }
}

__asm__(".globl _start\n"
        "_start:\n"
        "    xor %ebp, %ebp\n"
        "    mov %esp, %eax\n"
        "    and $-16, %esp\n"
        "    sub $12, %esp\n"
        "    push %eax\n"
        "    call start_c\n"
        "    hlt\n");
#endif /* PCIPOKE_NO_MAIN */
