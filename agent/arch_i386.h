/* arch_i386.h - what sys.h needs from the CPU architecture: i386.
 *
 * Syscalls go through int $0x80. Included by sys.h only; everything else
 * includes sys.h. Nothing here may call into libgcc: no 64-bit division or
 * modulo.
 */
#ifndef PCIPOKE_ARCH_I386_H
#define PCIPOKE_ARCH_I386_H

#define ARCH_NAME "i386"

/* ------------------------------------------------------------ syscall numbers */

#define SYS_exit 1
#define SYS_read 3
#define SYS_write 4
#define SYS_open 5
#define SYS_close 6
#define SYS_sync 36
#define SYS_ioctl 54
#define SYS_reboot 88
#define SYS_munmap 91
#define SYS_iopl 110
#define SYS_sysinfo 116
#define SYS_poll 168
#define SYS_mmap2 192
#define SYS_getdents64 220
#define SYS_exit_group 252
#define SYS_socket 359
#define SYS_bind 361
#define SYS_listen 363
#define SYS_accept4 364
#define SYS_setsockopt 366
#define SYS_sendto 369
#define SYS_recvfrom 371
#define SYS_shutdown 373
#define SYS_clock_gettime64 403
#define SYS_clock_nanosleep_time64 407

/* open() flags whose values differ between architectures */
#define O_LARGEFILE 0100000
#define O_DIRECTORY 0200000

/* ------------------------------------------------------------ syscalls */

static inline long sys0(long n)
{
    long r;
    __asm__ volatile("int $0x80" : "=a"(r) : "a"(n) : "memory");
    return r;
}

static inline long sys1(long n, long a)
{
    long r;
    __asm__ volatile("int $0x80" : "=a"(r) : "a"(n), "b"(a) : "memory");
    return r;
}

static inline long sys2(long n, long a, long b)
{
    long r;
    __asm__ volatile("int $0x80" : "=a"(r) : "a"(n), "b"(a), "c"(b) : "memory");
    return r;
}

static inline long sys3(long n, long a, long b, long c)
{
    long r;
    __asm__ volatile("int $0x80" : "=a"(r) : "a"(n), "b"(a), "c"(b), "d"(c) : "memory");
    return r;
}

static inline long sys4(long n, long a, long b, long c, long d)
{
    long r;
    __asm__ volatile("int $0x80" : "=a"(r) : "a"(n), "b"(a), "c"(b), "d"(c), "S"(d) : "memory");
    return r;
}

static inline long sys5(long n, long a, long b, long c, long d, long e)
{
    long r;
    __asm__ volatile("int $0x80"
                     : "=a"(r) : "a"(n), "b"(a), "c"(b), "d"(c), "S"(d), "D"(e) : "memory");
    return r;
}

/* The sixth argument goes in %ebp, which may be the frame pointer: push the
   value first (its operand is still addressable then), swap it in, restore. */
static inline long sys6(long n, long a, long b, long c, long d, long e, long f)
{
    long r;
    __asm__ volatile("pushl %7\n\t"
                     "push %%ebp\n\t"
                     "mov 4(%%esp), %%ebp\n\t"
                     "int $0x80\n\t"
                     "pop %%ebp\n\t"
                     "add $4, %%esp"
                     : "=a"(r)
                     : "a"(n), "b"(a), "c"(b), "d"(c), "S"(d), "D"(e), "g"(f)
                     : "memory");
    return r;
}

/* Syscalls return -errno on failure. */
#define IS_ERR(r) ((unsigned long)(r) >= (unsigned long)-4095)

/* ------------------------------------------------------------ memory-mapped I/O */

/* mmio_rd/mmio_wr treat the 1, 2 or 4 bytes at p as a little-endian number:
   that is what RD, WR and POLL mean on the wire, on every rig. mmio_rd_raw/
   mmio_wr_raw use the CPU's own byte order, for copying bytes so that they
   stay in address order (BLK_RD, BLK_WR). On a little-endian CPU like this
   one the two are the same; x86 orders uncached accesses by itself. */

static inline u32 mmio_rd_raw(volatile u8 *p, u8 width)
{
    switch (width) {
    case 1: return *(volatile u8 *)p;
    case 2: return *(volatile u16 *)p;
    default: return *(volatile u32 *)p;
    }
}

static inline void mmio_wr_raw(volatile u8 *p, u8 width, u32 v)
{
    switch (width) {
    case 1: *(volatile u8 *)p = (u8)v; break;
    case 2: *(volatile u16 *)p = (u16)v; break;
    default: *(volatile u32 *)p = v; break;
    }
}

static inline u32 mmio_rd(volatile u8 *p, u8 width) { return mmio_rd_raw(p, width); }
static inline void mmio_wr(volatile u8 *p, u8 width, u32 v) { mmio_wr_raw(p, width, v); }

/* ------------------------------------------------------------ port I/O */

#define ARCH_HAS_PORT_IO 1

static inline u8 inb(u16 p) { u8 v; __asm__ volatile("inb %1, %0" : "=a"(v) : "Nd"(p)); return v; }
static inline u16 inw(u16 p) { u16 v; __asm__ volatile("inw %1, %0" : "=a"(v) : "Nd"(p)); return v; }
static inline u32 inl(u16 p) { u32 v; __asm__ volatile("inl %1, %0" : "=a"(v) : "Nd"(p)); return v; }
static inline void outb(u16 p, u8 v) { __asm__ volatile("outb %0, %1" : : "a"(v), "Nd"(p)); }
static inline void outw(u16 p, u16 v) { __asm__ volatile("outw %0, %1" : : "a"(v), "Nd"(p)); }
static inline void outl(u16 p, u32 v) { __asm__ volatile("outl %0, %1" : : "a"(v), "Nd"(p)); }

static inline long sys_iopl(int level) { return sys1(SYS_iopl, level); }

#endif
