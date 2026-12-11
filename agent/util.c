/* util.c - mini libc, logging and text parsing for the agent. */
#include "agent.h"

u8 filebuf[16384];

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

int streq(const char *a, const char *b)
{
    while (*a && *a == *b)
        a++, b++;
    return *a == *b;
}

int startswith(const char *s, const char *prefix)
{
    while (*prefix)
        if (*s++ != *prefix++)
            return 0;
    return 1;
}

int startswith_nocase(const char *s, const char *prefix)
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

/* ------------------------------------------------------------ logging */

char *put_u32(char *p, u32 v, unsigned base, int width)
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

static const char *const level_tag[] = { "[INFO] ", "[WARN] ", "[ERROR] ", "[FATAL] " };

void vlog(int level, const char *fmt, va_list ap)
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
    void name(const char *fmt, ...)             \
    {                                           \
        va_list ap;                             \
        va_start(ap, fmt);                      \
        vlog(level, fmt, ap);                   \
        va_end(ap);                             \
    }
DEFINE_LOG(log_info, LOG_INFO)
DEFINE_LOG(log_warn, LOG_WARN)
DEFINE_LOG(log_error, LOG_ERROR)

/* ------------------------------------------------------------ text parsing */

long read_file(const char *path, u8 *buf, u32 cap)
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

int hexval(char c)
{
    if (c >= '0' && c <= '9') return c - '0';
    if (c >= 'a' && c <= 'f') return c - 'a' + 10;
    if (c >= 'A' && c <= 'F') return c - 'A' + 10;
    return -1;
}

u64 parse_hex(const char **sp)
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

u64 parse_memsize(const char **sp)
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

u32 parse_dec(const char *s)
{
    u32 v = 0;
    while (*s >= '0' && *s <= '9')
        v = v * 10 + (u32)(*s++ - '0');
    return v;
}
