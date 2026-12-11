/* pcidev.c - PCI device descriptions for INFO, from configuration space and
 * from the kernel's view in /sys/bus/pci/devices. */
#include "agent.h"

static u8 dentbuf[16384];

void pci_fill_config(struct pp_pci_dev *d, cfg_read_fn *cfg_read)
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

int parse_bdf_name(const char *name, u16 *bdf)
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

/* One "start end flags" line per resource: BAR0-5, then the expansion ROM. */
void parse_resources(struct pp_pci_dev *d, const char *s)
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

void pci_sort(struct pp_pci_dev *devs, int n)
{
    for (int i = 1; i < n; i++) {
        struct pp_pci_dev t = devs[i];
        int j = i;
        while (j > 0 && devs[j - 1].bdf > t.bdf) {
            devs[j] = devs[j - 1];
            j--;
        }
        devs[j] = t;
    }
}

int pci_sysfs_list(struct pp_pci_dev *devs, int max, cfg_read_fn *cfg_read)
{
    int n = 0;
    long fd = sys_open("/sys/bus/pci/devices", O_RDONLY | O_DIRECTORY | O_CLOEXEC, 0);
    if (IS_ERR(fd))
        return 0;
    for (;;) {
        long r = sys_getdents64((int)fd, dentbuf, sizeof dentbuf);
        if (r <= 0)
            break;
        for (long pos = 0; pos < r;) {
            struct linux_dirent64 *e = (struct linux_dirent64 *)(dentbuf + pos);
            pos += e->d_reclen;
            u16 bdf;
            if (n >= max || parse_bdf_name(e->d_name, &bdf))
                continue;
            memset(&devs[n], 0, sizeof devs[n]);
            devs[n].bdf = bdf;
            if (cfg_read)
                pci_fill_config(&devs[n], cfg_read);
            fill_dev_resources(&devs[n], e->d_name);
            n++;
        }
    }
    sys_close((int)fd);
    pci_sort(devs, n);          /* directory order is arbitrary */
    return n;
}
