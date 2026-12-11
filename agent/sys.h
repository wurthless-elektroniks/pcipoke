/* sys.h - the little of a C library the agent needs, on raw Linux syscalls.
 *
 * The agent is built freestanding (-ffreestanding -nostdlib -static), so it
 * needs no libc for the target on the build machine. The syscall mechanism,
 * syscall numbers, memory-mapped I/O accessors and port I/O (where there is
 * any) come from the architecture header, arch_<arch>.h.
 * Nothing here may call into libgcc: no 64-bit division or modulo.
 */
#ifndef PCIPOKE_SYS_H
#define PCIPOKE_SYS_H

#include <stdint.h>
#include <stddef.h>

typedef uint8_t u8;
typedef uint16_t u16;
typedef uint32_t u32;
typedef uint64_t u64;
typedef int32_t s32;
typedef int64_t s64;

#if defined(__i386__)
#include "arch_i386.h"
#else
#error "pcipoke agent: no arch_*.h for this architecture"
#endif

#ifndef ARCH_HAS_PORT_IO
#define ARCH_HAS_PORT_IO 0
#endif

/* ------------------------------------------------------------ constants */

#define O_RDONLY 0
#define O_WRONLY 1
#define O_RDWR 2
#define O_CREAT 0100
#define O_TRUNC 01000
#define O_SYNC 04010000
#define O_CLOEXEC 02000000

#define PROT_READ 1
#define PROT_WRITE 2
#define MAP_SHARED 1
#define MAP_PRIVATE 2
#define MAP_ANONYMOUS 0x20

#define AF_INET 2
#define SOCK_STREAM 1
#define SOCK_DGRAM 2
#define SOCK_CLOEXEC 02000000
#define SOL_SOCKET 1
#define SO_REUSEADDR 2
#define IPPROTO_IP 0
#define IPPROTO_TCP 6
#define TCP_NODELAY 1
#define IP_MULTICAST_IF 32
#define IP_MULTICAST_TTL 33
#define MSG_NOSIGNAL 0x4000
#define SHUT_RDWR 2
#define SIOCGIFINDEX 0x8933

#define POLLIN 1
#define POLLERR 8
#define POLLHUP 0x10

#define CLOCK_MONOTONIC 1

#define LINUX_REBOOT_MAGIC1 0xfee1dead
#define LINUX_REBOOT_MAGIC2 672274793
#define LINUX_REBOOT_CMD_RESTART 0x01234567

#define EINTR 4
#define EAGAIN 11

struct sockaddr_in {
    u16 sin_family;
    u16 sin_port;  /* network byte order */
    u32 sin_addr;  /* network byte order */
    u8 sin_zero[8];
};

struct ip_mreqn {
    u32 imr_multiaddr;
    u32 imr_address;
    s32 imr_ifindex;
};

struct ifreq_index {
    char ifr_name[16];
    s32 ifr_ifindex;
    u8 pad[12];
};

struct pollfd {
    s32 fd;
    short events;
    short revents;
};

struct kernel_timespec {
    s64 tv_sec;
    s64 tv_nsec;
};

struct linux_dirent64 {
    u64 d_ino;
    s64 d_off;
    u16 d_reclen;
    u8 d_type;
    char d_name[];
};

/* struct sysinfo as 32-bit Linux lays it out */
struct sysinfo {
    long uptime;
    unsigned long loads[3];
    unsigned long totalram;
    unsigned long freeram;
    unsigned long sharedram;
    unsigned long bufferram;
    unsigned long totalswap;
    unsigned long freeswap;
    unsigned short procs;
    unsigned short pad;
    unsigned long totalhigh;
    unsigned long freehigh;
    unsigned int mem_unit;
    char _f[8];
};

#if __BYTE_ORDER__ == __ORDER_LITTLE_ENDIAN__
static inline u16 htons(u16 v) { return (u16)((v << 8) | (v >> 8)); }
#else
static inline u16 htons(u16 v) { return v; }
#endif

/* ------------------------------------------------------------ wrappers */

static inline long sys_read(int fd, void *buf, size_t n) { return sys3(SYS_read, fd, (long)buf, (long)n); }
static inline long sys_write(int fd, const void *buf, size_t n) { return sys3(SYS_write, fd, (long)buf, (long)n); }
static inline long sys_open(const char *path, int flags, int mode) { return sys3(SYS_open, (long)path, flags | O_LARGEFILE, mode); }
static inline long sys_close(int fd) { return sys1(SYS_close, fd); }
static inline void sys_exit(int code) { sys1(SYS_exit_group, code); for (;;) {} }

static inline void *sys_mmap2(void *addr, size_t len, int prot, int flags, int fd, u32 pgoff)
{
    return (void *)sys6(SYS_mmap2, (long)addr, (long)len, prot, flags, fd, (long)pgoff);
}

static inline long sys_munmap(void *addr, size_t len) { return sys2(SYS_munmap, (long)addr, (long)len); }

static inline long sys_socket(int domain, int type, int proto) { return sys3(SYS_socket, domain, type, proto); }
static inline long sys_bind(int fd, const void *sa, int len) { return sys3(SYS_bind, fd, (long)sa, len); }
static inline long sys_listen(int fd, int backlog) { return sys2(SYS_listen, fd, backlog); }
static inline long sys_accept4(int fd, void *sa, s32 *len, int flags) { return sys4(SYS_accept4, fd, (long)sa, (long)len, flags); }
static inline long sys_setsockopt(int fd, int level, int opt, const void *val, int len)
{
    return sys5(SYS_setsockopt, fd, level, opt, (long)val, len);
}
static inline long sys_sendto(int fd, const void *buf, size_t n, int flags, const void *sa, int salen)
{
    return sys6(SYS_sendto, fd, (long)buf, (long)n, flags, (long)sa, salen);
}
static inline long sys_recv(int fd, void *buf, size_t n, int flags)
{
    return sys6(SYS_recvfrom, fd, (long)buf, (long)n, flags, 0, 0);
}
static inline long sys_shutdown(int fd, int how) { return sys2(SYS_shutdown, fd, how); }
static inline long sys_poll(struct pollfd *fds, unsigned n, int timeout_ms) { return sys3(SYS_poll, (long)fds, n, timeout_ms); }
static inline long sys_ioctl(int fd, unsigned long req, void *arg) { return sys3(SYS_ioctl, fd, (long)req, (long)arg); }
static inline long sys_sysinfo(struct sysinfo *si) { return sys1(SYS_sysinfo, (long)si); }
static inline long sys_getdents64(int fd, void *buf, size_t n) { return sys3(SYS_getdents64, fd, (long)buf, (long)n); }
static inline void sys_sync(void) { sys0(SYS_sync); }
static inline long sys_reboot(u32 cmd) { return sys4(SYS_reboot, (long)LINUX_REBOOT_MAGIC1, LINUX_REBOOT_MAGIC2, (long)cmd, 0); }

/* Monotonic time in microseconds. */
static inline u64 now_us(void)
{
    struct kernel_timespec ts;
    sys2(SYS_clock_gettime64, CLOCK_MONOTONIC, (long)&ts);
    return (u64)ts.tv_sec * 1000000u + (u32)ts.tv_nsec / 1000u;
}

static inline void sleep_us(u32 us)
{
    struct kernel_timespec ts;
    ts.tv_sec = us / 1000000u;
    ts.tv_nsec = (s64)(us % 1000000u) * 1000;
    while (sys4(SYS_clock_nanosleep_time64, CLOCK_MONOTONIC, 0, (long)&ts, (long)&ts) == -EINTR) {}
}

/* ------------------------------------------------------------ string.h */

/* Defined in util.c; gcc may also emit calls to these by itself. */
void *memcpy(void *d, const void *s, size_t n);
void *memmove(void *d, const void *s, size_t n);
void *memset(void *d, int c, size_t n);
int memcmp(const void *a, const void *b, size_t n);
size_t strlen(const char *s);

#endif
