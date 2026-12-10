/* Tests for the agent's text parsers (memmap=/iomem, sysfs resource files,
 * device names, boot id). Builds the same freestanding way as the agent:
 *   harness-tests/build_selftest.sh && harness-tests/selftest
 */
#define PCIPOKE_NO_MAIN
#include "../agent/agent.c"

static int failures;

static void ok(int cond, const char *what)
{
    if (!cond)
        failures++;
    log_info("%s %s", cond ? "ok  " : "FAIL", what);
}

/* An i810 box with 64 MB and memmap=8M$24M, as /proc/iomem shows it. */
static const char iomem_reserved[] =
    "00000000-00000fff : Reserved\n"
    "00001000-0009fbff : System RAM\n"
    "0009fc00-0009ffff : Reserved\n"
    "000a0000-000bffff : PCI Bus 0000:00\n"
    "000c0000-000c7fff : Video ROM\n"
    "000f0000-000fffff : Reserved\n"
    "  000f0000-000fffff : System ROM\n"
    "00100000-017fffff : System RAM\n"
    "  01000000-0157a2c1 : Kernel code\n"
    "  0157a2c2-01600fff : Kernel rodata\n"
    "01800000-01ffffff : reserved\n"
    "02000000-03efffff : System RAM\n"
    "03f00000-03ffffff : Reserved\n"
    "e0000000-e7ffffff : 0000:00:01.0\n";

/* Current kernels spell it "Reserved". */
static const char iomem_reserved_cap[] =
    "00001000-0009fbff : System RAM\n"
    "00100000-017fffff : System RAM\n"
    "01800000-01ffffff : Reserved\n"
    "02000000-03efffff : System RAM\n";

/* Range not listed at all. */
static const char iomem_gap[] =
    "00100000-017fffff : System RAM\n"
    "02000000-03efffff : System RAM\n";

/* Same box where the memmap= didn't take effect. */
static const char iomem_plain[] =
    "00001000-0009fbff : System RAM\n"
    "00100000-03efffff : System RAM\n"
    "  01000000-0157a2c1 : Kernel code\n"
    "03f00000-03ffffff : Reserved\n";

static const char resource_text[] =
    "0x00000000e0000000 0x00000000e0ffffff 0x0000000000042208\n"
    "0x000000000000d800 0x000000000000d8ff 0x0000000000040101\n"
    "0x00000000e1000000 0x00000000e1000fff 0x0000000000040200\n"
    "0x0000000000000000 0x0000000000000000 0x0000000000000000\n"
    "0x0000000000000000 0x0000000000000000 0x0000000000000000\n"
    "0x0000000000000000 0x0000000000000000 0x0000000000000000\n"
    "0x00000000000c0000 0x00000000000dffff 0x0000000000046200\n";

void start_c(long *sp)
{
    u32 base = 0, size = 0;
    (void)sp;

    ok(parse_reserved("ip=10.77.0.2::10.77.0.1:255.255.255.0::eth0:off memmap=8M$24M panic=5",
                      iomem_reserved, &base, &size) == RESV_OK
       && base == 0x01800000 && size == 0x00800000, "memmap=8M$24M confirmed by iomem (\"reserved\")");
    ok(parse_reserved("memmap=8M$24M", iomem_reserved_cap, &base, &size) == RESV_OK
       && base == 0x01800000 && size == 0x00800000, "memmap=8M$24M confirmed by iomem (\"Reserved\")");
    base = size = 0;
    ok(parse_reserved("memmap=0x800000$0x1800000", iomem_reserved, &base, &size) == RESV_OK
       && base == 0x01800000 && size == 0x00800000, "memmap= in hex");
    ok(parse_reserved("memmap=4M$26M", iomem_reserved, &base, &size) == RESV_OK
       && base == 0x01a00000 && size == 0x00400000, "range inside a larger reserved entry");
    ok(parse_reserved("memmap=8M$24M", iomem_plain, &base, &size) == RESV_OVERLAPS_RAM,
       "System RAM over the range -> overlaps RAM");
    ok(parse_reserved("memmap=8M$20M", iomem_reserved, &base, &size) == RESV_OVERLAPS_RAM,
       "range partly over System RAM -> overlaps RAM");
    ok(parse_reserved("memmap=8M$24M", iomem_gap, &base, &size) == RESV_NOT_RESERVED,
       "range in no entry at all -> not reserved");
    ok(parse_reserved("quiet panic=5", iomem_reserved, &base, &size) == RESV_NONE, "no memmap= -> none");
    ok(parse_reserved("memmap=64M@0 memmap=8M$24M", iomem_reserved, &base, &size) == RESV_OK,
       "skips memmap= without $");
    ok(parse_reserved("xmemmap=8M$24M", iomem_reserved, &base, &size) == RESV_NONE,
       "ignores memmap= inside another word");
    ok(parse_reserved("memmap=8M$4095M", iomem_reserved, &base, &size) == RESV_ABOVE_4G,
       "range past 4 GB rejected");

    struct pp_pci_dev d;
    memset(&d, 0, sizeof d);
    parse_resources(&d, resource_text);
    ok(d.bars[0].start == 0xe0000000 && d.bars[0].size == 0x01000000 && d.bars[0].flags == 0x42208,
       "resource BAR0: 16 MB prefetchable memory");
    ok(d.bars[1].start == 0xd800 && d.bars[1].size == 0x100 && (d.bars[1].flags & 0x100),
       "resource BAR1: 256 I/O ports");
    ok(d.bars[2].start == 0xe1000000 && d.bars[2].size == 0x1000, "resource BAR2: 4 KB registers");
    ok(d.bars[3].start == 0 && d.bars[3].size == 0, "resource BAR3: unassigned");
    ok(d.bars[6].start == 0xc0000 && d.bars[6].size == 0x20000, "resource ROM");

    u16 bdf = 0;
    ok(parse_bdf_name("0000:01:0a.0", &bdf) == 0 && bdf == 0x0150, "device name 0000:01:0a.0");
    ok(parse_bdf_name("0000:00:1f.3", &bdf) == 0 && bdf == 0x00fb, "device name 0000:00:1f.3");
    ok(parse_bdf_name("0001:00:00.0", &bdf) != 0, "domain 1 rejected");
    ok(parse_bdf_name(".", &bdf) != 0 && parse_bdf_name("..", &bdf) != 0, "dot entries rejected");

    u8 id[16];
    ok(parse_boot_id("09c32b69-55b3-4fc1-8a3b-8c9b0d3a5e33\n", id) == 0 && id[0] == 0x09 && id[15] == 0x33,
       "boot id parsed");
    ok(parse_boot_id("not-a-uuid\n", id) != 0 && id[0] == 0, "bad boot id rejected");

    log_info("%u failure(s)", (u32)failures);
    sys_exit(failures ? 1 : 0);
}

__asm__(".globl _start\n"
        "_start:\n"
        "    mov %esp, %eax\n"
        "    and $-16, %esp\n"
        "    sub $12, %esp\n"
        "    push %eax\n"
        "    call start_c\n"
        "    hlt\n");
