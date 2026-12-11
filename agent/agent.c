/* pcipoke agent: a small TCP server that pokes PCI cards for a remote client.
 *
 * Runs on the test machine (Linux, from a ramdisk). Freestanding: no libc,
 * raw syscalls only (sys.h). The wire protocol is generated from
 * protocol.toml into proto.h. Everything machine-specific is in the
 * platform's plat_ functions (agent.h): this file only speaks the protocol.
 *
 * Usage: pcipoke-agent [-p port] [-b] [-i ifname] [-W]
 *   -p port    TCP port (default from the protocol spec)
 *   -b         send multicast presence beacons while idle
 *   -i ifname  interface for beacons (default eth0)
 *   -W         don't open /dev/watchdog
 *
 * The fake platform (PLATFORM=fake agent/build.sh -> pcipoke-agent-fake) has
 * 64 MB of anonymous memory instead of /dev/mem, a fake PCI device and port
 * space, and exits on REBOOT: for testing the client without hardware.
 */
#include "agent.h"

#define AGENT_VERSION 1

#define CHUNK 65536u                    /* streaming chunk for BLK_RD/BLK_WR */
#define STALL_US 10000000ull            /* drop a client that stops mid-message for 10 s */
#define ERR_REPLY_SIZE (PP_HEADER_SIZE + PP_ERROR_REP_SIZE)

/* ------------------------------------------------------------ state */

static struct {
    /* options */
    int beacon, use_wd;
    u16 port;
    const char *ifname;
    /* resources */
    int wdfd, beacon_fd, listen_fd;
    u64 last_kick;
    /* identity */
    u8 boot_id[16];
    u32 instance;
    u32 resv_base, resv_size;
} g;

static u8 reqbuf[PP_MAX_BUFFERED + 16];
static u8 repbuf[PP_MAX_BUFFERED + 64];
static u8 iobuf[CHUNK];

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
void fatal(const char *fmt, ...)
{
    va_list ap;
    va_start(ap, fmt);
    vlog(LOG_FATAL, fmt, ap);
    va_end(ap);
    if (g.listen_fd >= 0)
        sys_close(g.listen_fd);
    if (g.beacon_fd >= 0)
        sys_close(g.beacon_fd);
    plat_shutdown();
    log_info("agent halted");
    for (;;) {
        sleep_us(1000000);
        wd_kick();
    }
}

/* ------------------------------------------------------------ physical memory */

static int width_ok(u8 w) { return w == 1 || w == 2 || w == 4; }

/* Move one width-sized unit between a byte buffer and a value in the CPU's
   own byte order (what mmio_rd_raw/mmio_wr_raw use), keeping the bytes in
   address order on either kind of CPU. */
static void put_unit(u8 *dst, u8 width, u32 v)
{
    u8 b = (u8)v;
    u16 h = (u16)v;
    switch (width) {
    case 1: *dst = b; break;
    case 2: memcpy(dst, &h, 2); break;
    default: memcpy(dst, &v, 4); break;
    }
}

static u32 get_unit(const u8 *src, u8 width)
{
    u16 h;
    u32 v;
    switch (width) {
    case 1: return *src;
    case 2: memcpy(&h, src, 2); return h;
    default: memcpy(&v, src, 4); return v;
    }
}

/* Copy n bytes of physical memory at addr into dst with width-sized reads,
   keeping the bytes in address order. */
static int phys_read_block(u8 *dst, u32 addr, u32 n, u8 width, u32 *err)
{
    while (n) {
        u32 avail;
        volatile u8 *p = plat_phys_ptr(addr, &avail, err);
        if (!p)
            return -1;
        u32 k = n < avail ? n : avail;
        for (u32 i = 0; i < k; i += width) {
            put_unit(dst + i, width, mmio_rd_raw(p + i, width));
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
        volatile u8 *p = plat_phys_ptr(addr, &avail, err);
        if (!p)
            return -1;
        u32 k = n < avail ? n : avail;
        for (u32 i = 0; i < k; i += width) {
            mmio_wr_raw(p + i, width, get_unit(src + i, width));
        }
        src += k;
        addr += k;
        n -= k;
    }
    return 0;
}

/* ------------------------------------------------------------ startup information */

/* Parse the kernel's "xxxxxxxx-xxxx-xxxx-xxxx-xxxxxxxxxxxx" boot id. */
int parse_boot_id(const char *text, u8 out[16])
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
    const char *path = PLAT_INSTANCE_FILE;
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
    r.flags = (PLAT_FAKE ? 1u : 0) | (g.wdfd >= 0 ? 2u : 0)
            | (PLAT_HAS_PORT_IO && (plat_caps() & PLAT_CAP_PORT_IO) ? 4u : 0);
    int n = plat_list_devices(devs, MAX_DEVS);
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
#define NEED_CAP(c) do { if (!(plat_caps() & (c))) return put_err(out, PP_ERR_NO_IOPL, 0); } while (0)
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
#if PLAT_HAS_CFG
        memcpy(&r, p, sizeof r);
        NEED_CAP(PLAT_CAP_CFG);
        if (!width_ok(r.width) || r.offset >= 256 || (r.offset & (r.width - 1u)))
            return put_err(out, PP_ERR_BAD_ARG, 0);
        return put_value(out, PP_CMD_CFG_RD, plat_cfg_read(r.bdf, r.offset, r.width));
#else
        (void)r;
        return put_err(out, PP_ERR_NO_IOPL, 0);
#endif
    }

    case PP_CMD_CFG_WR: {
        struct pp_cfg_wr_req r;
        NEED_LEN(sizeof r);
#if PLAT_HAS_CFG
        memcpy(&r, p, sizeof r);
        NEED_CAP(PLAT_CAP_CFG);
        if (!width_ok(r.width) || r.offset >= 256 || (r.offset & (r.width - 1u)))
            return put_err(out, PP_ERR_BAD_ARG, 0);
        plat_cfg_write(r.bdf, r.offset, r.width, r.value);
        return put_hdr(out, PP_CMD_CFG_WR, 0);
#else
        (void)r;
        return put_err(out, PP_ERR_NO_IOPL, 0);
#endif
    }

    case PP_CMD_RD: {
        struct pp_rd_req r;
        u32 avail;
        NEED_LEN(sizeof r);
        memcpy(&r, p, sizeof r);
        if (!width_ok(r.width) || (r.addr & (r.width - 1u)))
            return put_err(out, PP_ERR_BAD_ARG, 0);
        volatile u8 *m = plat_phys_ptr(r.addr, &avail, &err);
        if (!m)
            return put_err(out, PP_ERR_MAP, err);
        return put_value(out, PP_CMD_RD, mmio_rd(m, r.width));
    }

    case PP_CMD_WR: {
        struct pp_wr_req r;
        u32 avail;
        NEED_LEN(sizeof r);
        memcpy(&r, p, sizeof r);
        if (!width_ok(r.width) || (r.addr & (r.width - 1u)))
            return put_err(out, PP_ERR_BAD_ARG, 0);
        volatile u8 *m = plat_phys_ptr(r.addr, &avail, &err);
        if (!m)
            return put_err(out, PP_ERR_MAP, err);
        mmio_wr(m, r.width, r.value);
        return put_hdr(out, PP_CMD_WR, 0);
    }

    case PP_CMD_IN: {
        struct pp_in_req r;
        NEED_LEN(sizeof r);
#if PLAT_HAS_PORT_IO
        memcpy(&r, p, sizeof r);
        NEED_CAP(PLAT_CAP_PORT_IO);
        if (!width_ok(r.width) || (u32)r.port + r.width > 0x10000u)
            return put_err(out, PP_ERR_BAD_ARG, 0);
        return put_value(out, PP_CMD_IN, plat_port_in(r.port, r.width));
#else
        (void)r;
        return put_err(out, PP_ERR_NO_IOPL, 0);
#endif
    }

    case PP_CMD_OUT: {
        struct pp_out_req r;
        NEED_LEN(sizeof r);
#if PLAT_HAS_PORT_IO
        memcpy(&r, p, sizeof r);
        NEED_CAP(PLAT_CAP_PORT_IO);
        if (!width_ok(r.width) || (u32)r.port + r.width > 0x10000u)
            return put_err(out, PP_ERR_BAD_ARG, 0);
        plat_port_out(r.port, r.width, r.value);
        return put_hdr(out, PP_CMD_OUT, 0);
#else
        (void)r;
        return put_err(out, PP_ERR_NO_IOPL, 0);
#endif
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
        volatile u8 *m = plat_phys_ptr(r.addr, &avail, &err);
        if (!m)
            return put_err(out, PP_ERR_MAP, err);
        u64 start = now_us();
        for (;;) {
            u32 v = mmio_rd(m, r.width);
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
#undef NEED_CAP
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
        if (!plat_phys_ptr(r.addr, &avail, &err))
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
    u16 e = plat_reboot_check(r.mode);
    if (e)
        return send_error(fd, e, e == PP_ERR_BAD_ARG ? r.mode : 0);
    u8 hdr[PP_HEADER_SIZE];
    send_all(fd, hdr, put_hdr(hdr, PP_CMD_REBOOT, 0));
    sys_shutdown(fd, SHUT_RDWR);
    sleep_us(200000);                   /* let the acknowledgement leave */
    plat_reboot(r.mode);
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
    fatal("bad argument %s; usage: pcipoke-agent [-p port] [-b] [-i ifname] [-W]", arg);
}

#ifndef PCIPOKE_NO_MAIN
void start_c(long *sp)
{
    int argc = (int)sp[0];
    char **argv = (char **)(sp + 1);

    g.port = PP_TCP_PORT;
    g.ifname = "eth0";
    g.use_wd = 1;
    g.wdfd = g.beacon_fd = g.listen_fd = -1;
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
        } else {
            usage(a);
        }
    }

    plat_init();
    if (g.use_wd && !PLAT_FAKE) {
        long fd = sys_open("/dev/watchdog", O_WRONLY | O_CLOEXEC, 0);
        if (IS_ERR(fd)) {
            log_warn("no watchdog (errno %u)", (u32)-fd);
        } else {
            g.wdfd = (int)fd;
            g.last_kick = 0;
            wd_kick();
        }
    }
    load_boot_id();
    bump_instance();
    plat_dma_region(&g.resv_base, &g.resv_size);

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

    log_info("agent %u, protocol %u, platform %s (%s), instance %u, port %u%s%s%s", (u32)AGENT_VERSION,
         (u32)PP_PROTO_VERSION, PLAT_NAME, ARCH_NAME, g.instance, (u32)g.port,
         PLAT_FAKE ? ", FAKE MODE" : "",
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
#endif /* PCIPOKE_NO_MAIN */
