"""Rage 128 GL card facts: PCI resources, configuration registers, the config
space mirror, the two register apertures in BAR2, the I/O BAR and the linear
apertures' byte swappers.

Expected values come from ATI's RAGE 128 VR/GL Register Reference Manual
(RRG-G04100-C) where it says something, otherwise from what MAME's atirage128
device does; each test says which, and where MAME is known to differ. A
failure is a fact to carry back into MAME (or the manual was wrong).

Results on the real card (2026-12-08) are folded in: expectations that the
hardware settled say "hardware" and keep MAME's differing behaviour in the
docstring, so they stay as regression checks.

Everything changed is put back. Register accesses stay in the non-GUI part of
the register file (below 0x1000, and its copy at +0x2000); the tests that
touch VRAM skip unless _boot.py's Rage 128 init went through.
"""
from pcipoke.rig import swap32
from pcipoke.testing import test

RAGE128_GL = dict(vendor=0x1002, device=0x5245)

MM_INDEX, MM_DATA = 0x00, 0x04
BIOS_SCRATCH = (0x10, 0x14, 0x18, 0x1C)     # BIOS_0..3_SCRATCH: no hardware function
CONFIG_CNTL = 0x0E0
CONFIG_APER_0_BASE, CONFIG_APER_1_BASE, CONFIG_APER_SIZE = 0x100, 0x104, 0x108
CONFIG_REG_1_BASE, CONFIG_REG_APER_SIZE = 0x10C, 0x110
PCI_MIRROR = 0xF00
REG_APERTURE_1 = 0x2000                     # BAR2 offset of register aperture 1 (manual)
LINEAR_APERTURE_1 = 0x0200_0000             # BAR0 offset of linear aperture 1
APER_REG_ENDIAN = 1 << 4                    # CONFIG_CNTL: 32-bit swap in register aperture 1
CMD_BUS_MASTER = 1 << 2


def _regs(t):
    return t.device.bar(2).start


def _vram(t):
    return t.device.bar(0).start


def _require_init_ok(t):
    init = t.boot.get(t.device.name, {}).get("r128_init")
    if not init or not init["ok"]:
        t.skip("_boot.py's Rage 128 init didn't run or didn't check out")


def _swap16s(v):
    """Bytes swapped within each 16-bit half (CONFIG_CNTL endian mode 1)."""
    return ((v & 0x00FF00FF) << 8) | ((v >> 8) & 0x00FF00FF)


PCI_ID = 0x52451002                         # 0xF00 read plain: tells whether register swapping is on


def _restore_config_cntl(t, value):
    """Write CONFIG_CNTL back even if APER_REG_ENDIAN is set. Then every BAR2
    access is byte-swapped, so the value must go out pre-swapped: written
    plain it would arrive swapped, which clears bit 4 but can set others
    (the first hardware run did that)."""
    r = _regs(t)
    swapping = t.rig.read32(r + PCI_MIRROR) == swap32(PCI_ID)
    t.rig.write32(r + CONFIG_CNTL, swap32(value) if swapping else value)
    if t.rig.read32(r + PCI_MIRROR) != PCI_ID or t.rig.read32(r + CONFIG_CNTL) != value:
        raise RuntimeError(f"couldn't restore CONFIG_CNTL to {value:#010x}; reboot the rig")


class _Saved:
    """Saves registers on entry and writes them back on exit, even after a
    failure. CONFIG_CNTL goes back first, so that the rest are written unswapped."""

    def __init__(self, t, *offsets):
        self.t, self.offsets = t, offsets

    def __enter__(self):
        self.values = {o: self.t.rig.read32(_regs(self.t) + o) for o in self.offsets}
        return self

    def __exit__(self, *exc):
        if CONFIG_CNTL in self.values:
            _restore_config_cntl(self.t, self.values[CONFIG_CNTL])
        for o, v in self.values.items():
            if o != CONFIG_CNTL:
                self.t.rig.write32(_regs(self.t) + o, v)
        return False


# ------------------------------------------------------------ PCI

@test(requires=RAGE128_GL)
def r128_bar_layout(t):
    """BAR0 64 MB prefetchable memory, BAR1 256 bytes I/O, BAR2 16 KB memory,
    ROM 128 KB (manual). MAME decodes BAR2 as 32 KB."""
    bar0, bar1, bar2, rom = (t.device.bar(i) for i in (0, 1, 2, 6))
    t.check("BAR0 size", expected=64 << 20, actual=bar0.size)
    t.check("BAR0 prefetchable memory", expected=True, actual=bar0.is_mem and bar0.prefetchable)
    t.check("BAR1 size", expected=256, actual=bar1.size)
    t.check("BAR1 is I/O", expected=True, actual=bar1.is_io)
    t.check("BAR2 size", expected=16 << 10, actual=bar2.size)
    t.check("BAR2 non-prefetchable memory", expected=True, actual=bar2.is_mem and not bar2.prefetchable)
    t.check("ROM size", expected=128 << 10, actual=rom.size)


@test(requires=RAGE128_GL)
def r128_pci_header(t):
    """Capability pointer 0x5C on the PCI part; the power management capability
    there is the last in the list and supports D1 but not D2 (manual: D0/D1/D3).
    MAME reports D2 as well. Status (error bits masked off): capabilities list,
    fast back-to-back, medium DEVSEL, MAME's 0x0290. Subsystem: MAME's b530:0408,
    taken from a Power Mac G4's ioreg; on the rig no Mac firmware has run."""
    bdf = t.device.bdf
    t.check("capability pointer", expected=0x5C, actual=t.rig.cfg_read(bdf, 0x34, 1))
    pm = t.rig.cfg_read(bdf, 0x5C)
    t.note(f"PM capability dword {pm:#010x}")
    t.check("PM capability ID", expected=0x01, actual=pm & 0xFF)
    t.check("PM next pointer", expected=0x00, actual=(pm >> 8) & 0xFF)
    t.check("PM D1 support", expected=1, actual=(pm >> 25) & 1)
    t.check("PM D2 support", expected=0, actual=(pm >> 26) & 1)
    t.check("status", expected=0x0290, actual=t.rig.cfg_read(bdf, 0x06, 2), mask=0x06F0)
    t.check("subsystem vendor", expected=0xB530, actual=t.device.subsys_vendor)
    t.check("subsystem ID", expected=0x0408, actual=t.device.subsys_id)


@test(requires=RAGE128_GL)
def r128_config_mirror(t):
    """MMIO 0xF00-0xFFF shows configuration space 0x00-0xFF dword for dword
    (manual). Status error bits are left out of the comparison."""
    for off in range(0, 0x100, 4):
        cfg = t.rig.cfg_read(t.device.bdf, off)
        mirror = t.rig.read32(_regs(t) + PCI_MIRROR + off)
        t.check(f"config {off:#04x}", expected=cfg, actual=mirror, mask=0x06FFFFFF if off == 4 else None)


@test(requires=RAGE128_GL)
def r128_config_mirror_widths(t):
    """Byte and halfword reads of the config mirror give the dword's lanes
    (manual: display/config registers take 8, 16 and 32-bit accesses)."""
    base = _regs(t) + PCI_MIRROR
    dword = t.rig.read32(base)
    for i in range(4):
        t.check(f"byte {i}", expected=(dword >> (8 * i)) & 0xFF, actual=t.rig.read8(base + i))
    for i in (0, 2):
        t.check(f"halfword {i}", expected=(dword >> (8 * i)) & 0xFFFF, actual=t.rig.read16(base + i))


@test(requires=RAGE128_GL)
def r128_config_mirror_writes(t):
    """The mirror is read-only, command register included (manual; hardware).
    MAME lets command register writes through 0xF04 (Mac OS X writes bus master
    enable there), which the real card ignores. Were bus mastering switched on,
    it would only be for a moment with the engine idle."""
    bdf = t.device.bdf
    command = t.rig.cfg_read(bdf, 0x04, 2)
    line = t.rig.cfg_read(bdf, 0x3C, 1)
    try:
        t.rig.write16(_regs(t) + PCI_MIRROR + 0x04, command | CMD_BUS_MASTER)
        t.check("command written through 0xF04", expected=command,
                actual=t.rig.cfg_read(bdf, 0x04, 2))
        t.rig.write8(_regs(t) + PCI_MIRROR + 0x3C, line ^ 0xFF)
        t.check("interrupt line written through 0xF3C", expected=line, actual=t.rig.cfg_read(bdf, 0x3C, 1))
    finally:
        t.rig.cfg_write(bdf, 0x04, command, 2)
        t.rig.cfg_write(bdf, 0x3C, line, 1)


# ------------------------------------------------------------ configuration registers

@test(requires=RAGE128_GL)
def r128_aperture_config_regs(t):
    """CONFIG_APER_0_BASE = BAR0, CONFIG_APER_1_BASE = BAR0 + 32 MB,
    CONFIG_APER_SIZE = 32 MB, CONFIG_REG_1_BASE = BAR2 + 0x2000 (bit 13 hardwired),
    CONFIG_REG_APER_SIZE = 0x2000 (manual). MAME returns BAR2 and 0x4000 for
    the last two."""
    r = _regs(t)
    vram = t.device.bar(0).start
    t.check("CONFIG_APER_0_BASE", expected=vram, actual=t.rig.read32(r + CONFIG_APER_0_BASE))
    t.check("CONFIG_APER_1_BASE", expected=vram + LINEAR_APERTURE_1, actual=t.rig.read32(r + CONFIG_APER_1_BASE))
    t.check("CONFIG_APER_SIZE", expected=0x0200_0000, actual=t.rig.read32(r + CONFIG_APER_SIZE))
    t.check("CONFIG_REG_1_BASE", expected=r + REG_APERTURE_1, actual=t.rig.read32(r + CONFIG_REG_1_BASE))
    t.check("CONFIG_REG_APER_SIZE", expected=0x2000, actual=t.rig.read32(r + CONFIG_REG_APER_SIZE))


# ------------------------------------------------------------ register apertures

@test(requires=RAGE128_GL, seed=1)
def r128_reg_aperture1_plain(t):
    """With APER_REG_ENDIAN clear, BAR2 + 0x2000 is a second copy of the
    register file: the config mirror reads the same, and scratch registers
    written through either copy read back through the other (manual).
    MAME has no copy at 0x2000 (it repeats the registers at 0x4000)."""
    r = _regs(t)
    with _Saved(t, CONFIG_CNTL, *BIOS_SCRATCH) as saved:
        t.rig.write32(r + CONFIG_CNTL, saved.values[CONFIG_CNTL] & ~APER_REG_ENDIAN)
        t.check("0xF00 via aperture 1", expected=t.rig.read32(r + PCI_MIRROR),
                actual=t.rig.read32(r + REG_APERTURE_1 + PCI_MIRROR))
        for i, off in enumerate(BIOS_SCRATCH):
            v = t.rng.getrandbits(32)
            src, dst = (r, r + REG_APERTURE_1) if i % 2 == 0 else (r + REG_APERTURE_1, r)
            t.rig.write32(src + off, v)
            t.check(f"scratch {off:#04x} {'0->1' if i % 2 == 0 else '1->0'}", expected=v,
                    actual=t.rig.read32(dst + off))


@test(requires=RAGE128_GL)
def r128_reg_aperture1_swap(t):
    """APER_REG_ENDIAN (CONFIG_CNTL bit 4) byte-swaps every 32-bit register
    access: both register apertures in BAR2 and the I/O BAR, not just aperture
    1 as the manual reads (hardware). Byte reads see the swapped dword's lanes
    (hardware). MM_INDEX written through a swapped path is stored swapped too,
    so it has to be written pre-swapped. MAME ignores the bit."""
    r, io = _regs(t), t.device.bar(1).start
    a1 = r + REG_APERTURE_1
    swapped = swap32(PCI_ID)
    with _Saved(t, CONFIG_CNTL, MM_INDEX, BIOS_SCRATCH[0]) as saved:
        t.rig.write32(r + CONFIG_CNTL, saved.values[CONFIG_CNTL] | APER_REG_ENDIAN)
        t.check("0xF00 via aperture 0", expected=swapped, actual=t.rig.read32(r + PCI_MIRROR))
        t.check("0xF00 via aperture 1", expected=swapped, actual=t.rig.read32(a1 + PCI_MIRROR))
        t.check("0xF00 byte 0 via aperture 1", expected=swapped & 0xFF, actual=t.rig.read8(a1 + PCI_MIRROR))
        t.rig.write32(a1 + BIOS_SCRATCH[0], 0x11223344)
        t.check("scratch via aperture 1 -> aperture 0", expected=0x11223344, actual=t.rig.read32(r + BIOS_SCRATCH[0]))
        t.check("scratch via I/O BAR", expected=0x11223344, actual=t.rig.io_read(io + BIOS_SCRATCH[0], 4))
        t.rig.io_write(io + MM_INDEX, swap32(PCI_MIRROR), 4)
        t.check("0xF00 via I/O MM_DATA", expected=swapped, actual=t.rig.io_read(io + MM_DATA, 4))
    t.check("0xF00 via aperture 0 after restore", expected=PCI_ID, actual=t.rig.read32(r + PCI_MIRROR))
    t.check("0xF00 via aperture 1 after restore", expected=PCI_ID, actual=t.rig.read32(a1 + PCI_MIRROR))


# ------------------------------------------------------------ I/O BAR and MM_INDEX

@test(requires=RAGE128_GL, seed=1)
def r128_io_bar(t):
    """BAR1 is the first 256 bytes of the register file, with byte access, and
    MM_INDEX/MM_DATA through it reach registers beyond that (manual)."""
    r, io = _regs(t), t.device.bar(1).start
    with _Saved(t, MM_INDEX, BIOS_SCRATCH[1]):
        v = t.rng.getrandbits(32)
        t.rig.io_write(io + BIOS_SCRATCH[1], v, 4)
        t.check("scratch written via I/O", expected=v, actual=t.rig.read32(r + BIOS_SCRATCH[1]))
        t.check("scratch byte 2 via I/O", expected=(v >> 16) & 0xFF, actual=t.rig.io_read(io + BIOS_SCRATCH[1] + 2, 1))
        for reg, what in ((PCI_MIRROR, "0xF00"), (CONFIG_REG_APER_SIZE, "CONFIG_REG_APER_SIZE")):
            t.rig.io_write(io + MM_INDEX, reg, 4)
            t.check(f"{what} via I/O MM_DATA", expected=t.rig.read32(r + reg), actual=t.rig.io_read(io + MM_DATA, 4))


@test(requires=RAGE128_GL, seed=1)
def r128_mm_data_vram(t):
    """MM_INDEX bit 31 points MM_DATA at the linear aperture (manual): VRAM
    written through BAR0 reads back through MM_DATA and the other way round.
    No swapping set."""
    _require_init_ok(t)
    r, base, off = _regs(t), _vram(t), 0x00C0_0000
    with _Saved(t, MM_INDEX, CONFIG_CNTL) as saved:
        t.rig.write32(r + CONFIG_CNTL, saved.values[CONFIG_CNTL] & ~0xF)
        a, b = t.rng.getrandbits(32), t.rng.getrandbits(32)
        t.rig.write32(base + off, a)
        t.rig.write32(r + MM_INDEX, 0x8000_0000 | off)
        t.check("BAR0 -> MM_DATA", expected=a, actual=t.rig.read32(r + MM_DATA))
        t.rig.write32(r + MM_INDEX, 0x8000_0000 | (off + 4))
        t.rig.write32(r + MM_DATA, b)
        t.check("MM_DATA -> BAR0", expected=b, actual=t.rig.read32(base + off + 4))


@test(requires=RAGE128_GL)
def r128_mm_index_decode(t):
    """With bit 31 clear, MM_INDEX picks a register by its low 13 bits only:
    the index wraps at the 8 KB register file, so 0x2F00, 0x4F00 and
    0x00100F00 read the config mirror and 0x000F0000 reads MM_INDEX itself
    (hardware). MAME wraps at 16 KB (so 0x2F00 reads 0 there)."""
    r = _regs(t)
    with _Saved(t, MM_INDEX):
        for index, expected in ((0x2F00, PCI_ID), (0x4F00, PCI_ID), (0x000F0000, 0x000F0000), (0x0010_0F00, PCI_ID)):
            t.rig.write32(r + MM_INDEX, index)
            got = t.rig.read32(r + MM_DATA)
            t.note(f"MM_INDEX {index:#010x}: MM_DATA {got:#010x}")
            t.check(f"MM_DATA with MM_INDEX {index:#010x}", expected=expected, actual=got)


# ------------------------------------------------------------ linear aperture swappers

SWAP_CASES = [("aper1", 0), ("aper1", 1), ("aper1", 2), ("aper0", 1), ("aper0", 2), ("mm_data", 2)]


@test(requires=RAGE128_GL, cases=SWAP_CASES, seed=1)
def r128_linear_aperture_swap(t, case):
    """CONFIG_CNTL APER_0_ENDIAN (1:0) and APER_1_ENDIAN (3:2): 0 none,
    1 bytes swapped in each 16-bit half, 2 32-bit swap (manual; hardware).
    Mode 3 turns both on at once: see r128_aperture_mode3. Data is
    written plain through the other aperture (mode 0) and read through the
    swapping one, then written through the swapping one and read plain.
    "mm_data" sets aperture 0 to mode 2 and goes through MM_INDEX bit 31: reads
    come back swapped but writes land unswapped (hardware, two runs). MAME
    swaps both ways there."""
    _require_init_ok(t)
    path, mode = case
    r, base, off = _regs(t), _vram(t), 0x00C0_1000 + 0x100 * SWAP_CASES.index(case)
    swap = {0: lambda v: v, 1: _swap16s, 2: swap32}[mode]
    write_swap = (lambda v: v) if path == "mm_data" else swap
    a, b = t.rng.getrandbits(32), t.rng.getrandbits(32)
    with _Saved(t, MM_INDEX, CONFIG_CNTL) as saved:
        cntl = saved.values[CONFIG_CNTL] & ~0xF
        if path == "aper1":
            t.rig.write32(r + CONFIG_CNTL, cntl | (mode << 2))
            plain, swapped = base + off, base + LINEAR_APERTURE_1 + off
        else:
            t.rig.write32(r + CONFIG_CNTL, cntl | mode)
            plain, swapped = base + LINEAR_APERTURE_1 + off, base + off
        t.rig.write32(plain, a)
        t.rig.write32(plain + 4, 0)
        if path == "mm_data":
            t.rig.write32(r + MM_INDEX, 0x8000_0000 | off)
            got = t.rig.read32(r + MM_DATA)
            t.rig.write32(r + MM_INDEX, 0x8000_0000 | (off + 4))
            t.rig.write32(r + MM_DATA, b)
        else:
            got = t.rig.read32(swapped)
            t.rig.write32(swapped + 4, b)
        t.check(f"read through mode {mode}", expected=swap(a), actual=got, inputs=dict(a=a))
        t.check(f"write through mode {mode}", expected=write_swap(b), actual=t.rig.read32(plain + 4), inputs=dict(b=b))


def _mode3_lanes(data, enables):
    """Linear aperture endian mode 3: both swappers at once, their outputs ORed.
    Mode 1 moves byte n to lane n ^ 1 and mode 2 moves it to lane 3 - n, so
    lane d gets byte d ^ 1 OR byte 3 - d, and is written if either of those
    bytes was. Returns (value, set of lanes written)."""
    src = [(data >> (8 * n)) & 0xFF if n in enables else 0 for n in range(4)]
    value = 0
    written = set()
    for d in range(4):
        value |= (src[d ^ 1] | src[3 - d]) << (8 * d)
        if (d ^ 1) in enables or (3 - d) in enables:
            written.add(d)
    return value, written


@test(requires=RAGE128_GL, seed=1)
def r128_aperture_mode3(t):
    """Linear aperture endian mode 3 (undocumented) enables the 16-bit and the
    32-bit swapper together and ORs their outputs: lane d is byte d ^ 1 OR
    byte 3 - d, for reads, for writes, and for the byte enables of partial
    writes (hardware: every value from two runs fits). Partial writes go into
    dwords filled with 0x5A, so lanes that aren't written keep 0x5A. The card
    ORs in whatever is on the byte lanes outside the access too, and on the rig
    that's usually zero but not always (0xbbc2 to lanes 0-1 once stored
    0xf2fff2ff), so for partial writes the written lanes are only checked for
    the bits that must be set. MAME treats mode 3 as no swap."""
    _require_init_ok(t)
    r, base = _regs(t), _vram(t)
    off, zone = 0x00D0_0000, 0x00D0_1000
    plain = [t.rng.getrandbits(32) for _ in range(16)]
    t.rig.write_block(base + off, b"".join(v.to_bytes(4, "little") for v in plain), 4)
    t.rig.write_block(base + zone, bytes(256), 4)
    t.rig.write_block(base + zone + 256, b"\x5a" * 256, 4)
    full = [(4 * i, t.rng.getrandbits(32)) for i in range(8)]
    partial = [(256 + 16 * i + lane, t.rng.getrandbits(8 * w), w)
               for i, (lane, w) in enumerate([(0, 2), (2, 2), (0, 1), (1, 1), (2, 1), (3, 1)])]
    with _Saved(t, CONFIG_CNTL) as saved:
        t.rig.write32(r + CONFIG_CNTL, (saved.values[CONFIG_CNTL] & ~0xF) | (3 << 2))
        reads = [t.rig.read32(base + LINEAR_APERTURE_1 + off + 4 * i) for i in range(len(plain))]
        for o, v in full:
            t.rig.write32(base + LINEAR_APERTURE_1 + zone + o, v)
        for o, v, w in partial:
            t.rig.write(base + LINEAR_APERTURE_1 + zone + o, v, w)
    after = t.rig.read_block(base + zone, 512, 4)

    for i, (v, got) in enumerate(zip(plain, reads)):
        t.check(f"read {i}", expected=_mode3_lanes(v, {0, 1, 2, 3})[0], actual=got, inputs=dict(plain=v))
    for o, v in full:
        t.check(f"dword write +{o:#05x}", expected=_mode3_lanes(v, {0, 1, 2, 3})[0],
                actual=int.from_bytes(after[o:o + 4], "little"), inputs=dict(value=v))
    for o, v, w in partial:
        lane = o & 3
        value, written = _mode3_lanes(v << (8 * lane), set(range(lane, lane + w)))
        expected = sum(((value >> (8 * d)) & 0xFF if d in written else 0x5A) << (8 * d) for d in range(4))
        lanes = sum(0xFF << (8 * d) for d in written)
        dw = o & ~3
        got = int.from_bytes(after[dw:dw + 4], "little")
        # written lanes: the expected bits must be set, stray lane data may add more
        t.check(f"{8 * w}-bit write to lane {lane}", expected=expected,
                actual=(got & ~lanes) | (got & expected & lanes), inputs=dict(value=v, stored=got))
