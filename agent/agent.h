/* agent.h - what the agent's source files share with each other.
 *
 *   agent.c            the protocol: commands, sockets, beacon, watchdog, startup
 *   util.c             mini libc, logging, text parsing
 *   pcidev.c           PCI device descriptions, the sysfs device list
 *   devmem.c           physical memory through /dev/mem, in cached windows
 *   platform_<name>.c  one machine family, chosen at build time (see below)
 *   arch_<arch>.c/.h   CPU architecture: syscalls, MMIO accessors, _start
 */
#ifndef PCIPOKE_AGENT_H
#define PCIPOKE_AGENT_H

#include <stdarg.h>
#include "sys.h"
#include "proto.h"

#define EFAULT 14
#define EBADF 9

/* ------------------------------------------------------------ util.c */

int streq(const char *a, const char *b);
int startswith(const char *s, const char *prefix);
int startswith_nocase(const char *s, const char *prefix);
char *put_u32(char *p, u32 v, unsigned base, int width);
int hexval(char c);
u64 parse_hex(const char **sp);         /* optional 0x; keeps the low 64 bits */
u64 parse_memsize(const char **sp);     /* decimal or 0x hex, optional K/M/G suffix */
u32 parse_dec(const char *s);

/* Read a whole (small) file into buf, NUL-terminated. Returns its length or -errno. */
long read_file(const char *path, u8 *buf, u32 cap);

/* Scratch buffer for read_file(); its contents don't survive a call into
   another file's code. */
extern u8 filebuf[16384];

/* Console logging to stderr: "pcipoke-agent: [LEVEL] message". Supports %s
   %c %d %u %x and a zero-padded width for %x/%u (e.g. %08x). */
enum log_level { LOG_INFO, LOG_WARN, LOG_ERROR, LOG_FATAL };
void vlog(int level, const char *fmt, va_list ap);
void log_info(const char *fmt, ...);
void log_warn(const char *fmt, ...);
void log_error(const char *fmt, ...);

/* Log [FATAL], shut the agent down and halt (agent.c). */
void fatal(const char *fmt, ...) __attribute__((noreturn));

/* ------------------------------------------------------------ pcidev.c */

#define MAX_DEVS 64

typedef u32 cfg_read_fn(u16 bdf, u16 off, u8 width);

/* Fill in IDs, class and subsystem from configuration space. */
void pci_fill_config(struct pp_pci_dev *d, cfg_read_fn *cfg_read);

/* List the PCI functions in /sys/bus/pci/devices with their kernel-assigned
   resources, sorted by bdf. cfg_read, if not 0, fills in the configuration
   space fields. Returns the number of devices (at most max). */
int pci_sysfs_list(struct pp_pci_dev *devs, int max, cfg_read_fn *cfg_read);

/* Sort devs by bdf. */
void pci_sort(struct pp_pci_dev *devs, int n);

/* Parsers, exposed for harness-tests/selftest.c. */
int parse_bdf_name(const char *name, u16 *bdf);       /* "dddd:bb:dd.f", domain 0 only */
void parse_resources(struct pp_pci_dev *d, const char *s);  /* sysfs "resource" file */

/* ------------------------------------------------------------ devmem.c */

/* Open /dev/mem; fatal() if it can't. */
void devmem_open(void);
/* Pointer to physical address addr and the number of bytes mapped from there
   to the end of its window (*avail). On failure returns 0 and sets *err. */
volatile u8 *devmem_ptr(u32 addr, u32 *avail, u32 *err);
/* Unmap every window and close /dev/mem. */
void devmem_close(void);

/* ------------------------------------------------------------ the platform

   One machine family per build, chosen by build.sh (PLATFORM=..., which
   defines PLATFORM_<NAME>). Its platform_<name>.h says what it has:

     PLAT_NAME            name for the log, e.g. "i86pc"
     PLAT_FAKE            1 if memory, devices and reboot are simulated
     PLAT_HAS_CFG         1 if it can do CFG_RD/CFG_WR
     PLAT_HAS_PORT_IO     1 if it can do IN/OUT
     PLAT_INSTANCE_FILE   where the agent-start counter lives

   and platform_<name>.c defines the plat_ functions below. The optional ones
   exist only where the matching PLAT_HAS_ is 1; leaving out a required one
   fails at link time. */

#if defined(PLATFORM_I86PC)
#include "platform_i86pc.h"
#elif defined(PLATFORM_FAKE)
#include "platform_fake.h"
#else
#error "pcipoke agent: no PLATFORM_<name> defined (build with agent/build.sh)"
#endif

/* What works at run time, which can be less than what the platform has
   (on x86, both need iopl(3) to have succeeded). */
#define PLAT_CAP_CFG 1u         /* CFG_RD/CFG_WR */
#define PLAT_CAP_PORT_IO 2u     /* IN/OUT */

/* Set up hardware access. fatal() on anything the agent can't run without. */
void plat_init(void);
/* Release mappings and file descriptors before the agent halts. */
void plat_shutdown(void);
/* PLAT_CAP_ bits. */
u32 plat_caps(void);

/* Physical memory: see devmem_ptr(). */
volatile u8 *plat_phys_ptr(u32 addr, u32 *avail, u32 *err);

#if PLAT_HAS_CFG
/* Configuration space (only with PLAT_CAP_CFG); off < 256, aligned to width. */
u32 plat_cfg_read(u16 bdf, u16 off, u8 width);
void plat_cfg_write(u16 bdf, u16 off, u8 width, u32 v);
#endif

#if PLAT_HAS_PORT_IO
/* Port I/O (only with PLAT_CAP_PORT_IO). */
u32 plat_port_in(u16 port, u8 width);
void plat_port_out(u16 port, u8 width, u32 v);
#endif

/* The PCI functions, sorted by bdf. Returns how many (at most max). */
int plat_list_devices(struct pp_pci_dev *devs, int max);

/* The physical region set aside for DMA; base and size 0 if none. Called
   once at startup, after plat_init(). */
void plat_dma_region(u32 *base, u32 *size);

/* 0 if REBOOT mode can be done, or the PP_ERR_ code to refuse it with. */
u16 plat_reboot_check(u8 mode);
/* Reset the machine (the client has been answered and disconnected).
   Returns only if the reset didn't happen. */
void plat_reboot(u8 mode);

/* ------------------------------------------------------------ exposed for harness-tests/selftest.c */

/* agent.c: parse the kernel's "xxxxxxxx-xxxx-xxxx-xxxx-xxxxxxxxxxxx" boot id. */
int parse_boot_id(const char *text, u8 out[16]);

/* platform_i86pc.c: check memmap=SIZE$ADDR against /proc/iomem. */
enum { RESV_OK = 0, RESV_NONE = -1, RESV_ABOVE_4G = -2, RESV_NOT_RESERVED = -3, RESV_OVERLAPS_RAM = -4 };
int parse_reserved(const char *cmdline, const char *iomem, u32 *rbase, u32 *rsize);

#endif
