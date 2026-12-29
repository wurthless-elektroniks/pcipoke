"""Rage 128 GL at power-on, its PLLs, its ROM and its interrupts.

An emulator has to come out of reset as the card does, since drivers read some registers before they write
them, and has to raise its interrupts where the card does. Log-only where nothing says what to expect.

  r128_power_dump    every register that can be read safely, just after a reset and before _boot.py's set-up touches
                     the card ("before"), and again after the set-up ("after"), for the registers it leaves alone.
                       reset   the rig reset (which resets the PCI bus), the card as earlier tests left it
                       marked  the same, with values left in as many registers as possible first and the CCE's
                               FREERUN cleared: what a PCI reset doesn't clear
                       cold    after the power was off; skipped unless the set-up was, too. Switch the rig off for
                               half a minute, start it, and then
                               PCIPOKE_CARD_SETUP=0 ./pcipoke-test device-tests/rage128_power.py --only r128_power_dump:cold
  r128_power_rom     the ROM, all 128 KB, twice; the picture is saved
  r128_power_pll     which bits of PPLL_DIV_1 and 2, not in use, keep what's written, and what PLL_WR_EN is for
  r128_power_clock   the line rate with each post divider code and VCLK_SRC_SEL 0
  r128_power_select  another PPLL_DIV_n chosen, one register write at a time, and the line rate after each: which
                     write makes the card change over
  r128_power_freerun PM4_MICRO_CNTL's FREERUN cleared: what sets it again, a GUI soft reset or the rig's
  r128_crtc_status   CRTC_STATUS over a few frames, with the line and frame
  r128_int_cntl      the bits GEN_INT_CNTL and GEN_INT_STATUS keep
  r128_int_when      the line where VBLANK, VSYNC and VLINE come up in GEN_INT_STATUS, all of them disabled
  r128_int_again     acknowledged while the cause is still there: does the bit come back
  r128_int_now       VLINE's line set to the one being displayed
  r128_int_ack       what a write to GEN_INT_STATUS clears, and whether CRTC_STATUS bit 1 is the same latch as VBLANK
  r128_int_idle      GUI_IDLE: when it comes up
  r128_int_other     SNAPSHOT registers, and the status bits nothing above accounts for
  r128_int_line      INTA itself, read from the PC's interrupt controller. It never acknowledges anything there,
                     and is skipped if the PC uses the line for something else

The first reads happen with the memory and pixel clocks off. If one of them hangs the rig, press reset: the run goes
on, and the log says how far it got. The engine's registers (0x1400 and up) are only read once the clocks run.

Left out, since reading them does something or may wait for hardware that isn't there: MM_DATA, VIPH_REG_DATA (0x84),
I2C_DATA, PALETTE_DATA, the microcode's data registers, the VIP host port (0xc00-0xc3f), the CCE's FIFO
(0x1000-0x13ff) and HOST_DATA. Bus mastering stays off throughout.

Runs 20261228-110908, -111407 (cold) and -112108, none of whose reads hung:

  - Below 0x1000 a PCI reset leaves the same values as power-on. Much of the engine's state (brush, colours, scissors,
    write mask) survives it, and is garbage at power-on. CONFIG_CNTL has chip revision 2.
  - The ROM is empty past 0x12800.
  - Post divider 5 gives 33.4 MHz, the PCI clock; VCLK_SRC_SEL 0 an eighth of that. PLL registers 0x20 up repeat 0-0x1f.
  - Another PPLL_DIV_n takes effect once it's written with its update bit set, not when it's selected.
  - A GUI soft reset sets FREERUN, and so does the rig's.
  - CRTC_STATUS bit 2 is set in odd lines, bit 3 in odd frames, from line 0.
  - VBLANK comes up late in the last visible line, VSYNC and VLINE at the end of theirs, enabled or not. Acknowledged,
    they stay clear for the frame. CRTC_STATUS bit 1 is another latch.
  - GUI_IDLE is set as long as the engine is idle, so it can only be acknowledged while it's busy.
  - INTA is GEN_INT_STATUS & GEN_INT_CNTL.
"""
import hashlib
import importlib.util
import os

from pcipoke import AgentError, pci
from pcipoke.testing import test


def _sibling(name):
    path = os.path.join(os.path.dirname(os.path.abspath(__file__)), name + ".py")
    spec = importlib.util.spec_from_file_location(f"pcipoke_dt_{name}", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


C = _sibling("_rage128_cce")
R = C.R
BOOT = _sibling("_boot")
RAGE128_GL = C.RAGE128_GL

GEN_INT_CNTL, GEN_INT_STATUS = 0x0040, 0x0044
CRTC_STATUS = 0x005C                    # bit 0: in vertical blank, bit 1: VBLANK_SAVE
CRTC_V_TOTAL_DISP, CRTC_V_SYNC_STRT_WID = 0x0208, 0x020C
CRTC_VLINE_CRNT_VLINE = 0x0210          # VLINE's line 10:0, the current one 26:16
CRTC_CRNT_FRAME = 0x0214
SNAPSHOT = {"SNAPSHOT_VH_COUNTS": 0x0240, "SNAPSHOT_F_COUNT": 0x0244, "N_VIF_COUNT": 0x0248, "SNAPSHOT_VIF_COUNT": 0x024C}
R.NAMES.update({GEN_INT_CNTL: "GEN_INT_CNTL", GEN_INT_STATUS: "GEN_INT_STATUS", CRTC_STATUS: "CRTC_STATUS",
                CRTC_V_TOTAL_DISP: "CRTC_V_TOTAL_DISP", CRTC_V_SYNC_STRT_WID: "CRTC_V_SYNC_STRT_WID",
                CRTC_VLINE_CRNT_VLINE: "CRTC_VLINE_CRNT_VLINE", CRTC_CRNT_FRAME: "CRTC_CRNT_FRAME"})
R.NAMES.update({reg: name for name, reg in SNAPSHOT.items()})
REGISTER_NAMES = R.REGISTER_NAMES       # for tools/compare.py

VBLANK, VLINE, VSYNC, GUI_IDLE = 1 << 0, 1 << 1, 1 << 2, 1 << 19
ALL = 0xFFFFFFFF
LINE_MASK, FRAME_MASK = 0x07FF0000, 0x1FFFFF
NOWHERE = 2047                          # a line the raster never reaches
FRAME_US = 17_000
SAMPLES = 24
TRIES = 60                              # the rig takes the CPU away for 4 ms at a time, half the time


# ------------------------------------------------------------ after a reset

UNSAFE = {0x04, 0x0C, 0x84, 0x98, 0xB4, 0x7DC, 0x7E0} | set(range(0xC00, 0xC40, 4)) | set(range(0x17C0, 0x17E4, 4))
BEFORE = [(0x000, 0x100), (0x100, 0x200), (0x200, 0x300)]
AFTER = [(a, a + 0x100) for a in range(0x000, 0x1000, 0x100)] + [(a, a + 0x100) for a in range(0x1400, 0x2000, 0x100)]

# Registers that only hold a value, for r128_power_dump:marked. None starts anything.
MARKED = ([0x10 + 4 * i for i in range(8)]                      # BIOS_n_SCRATCH
          + [0x170, 0x210, 0x218, 0x26C, 0x270, 0x4E4, 0x4E8, 0x4EC, 0x4F0, 0x700, 0x70C, 0xB04, 0xB08])
MARKED_GUI = ([0x1404, 0x1408, 0x1428, 0x142C, 0x1470, 0x1474, 0x1478, 0x147C]
              + [0x1480 + 4 * i for i in range(64)]             # BRUSH_DATA0-63
              + [0x15AC, 0x15B0, 0x15C0, 0x15C4, 0x15C8, 0x15CC, 0x15D8, 0x15DC] + C.SCRATCH
              + [0x1628, 0x162C, 0x1630, 0x1640, 0x1644, 0x1648, 0x164C, 0x1654, 0x165C, 0x1660, 0x16C0, 0x16C4,
                 0x16C8, 0x16CC, 0x16E0, 0x16E4, 0x16E8, 0x16EC, 0x16F0, 0x16F4]
              + [0x1C90, 0x1C94, 0x1C98, 0x1CA0, 0x1CA4, 0x1CA8, 0x1CAC, 0x1CB0, 0x1CB4, 0x1CB8, 0x1CBC, 0x1D00, 0x1D04,
                 0x1D08, 0x1D34, 0x1D38, 0x1D3C, 0x1D40, 0x1D44])
MARKED_PLL = [0x05, 0x06]                                       # PPLL_DIV_1 and 2: _boot.py uses 0


def fresh(t):
    """Reset the rig and turn the card's decoding on, but nothing else. The runner does the whole set-up again
    before the next test, since the rig has booted since it last did."""
    bdf = t.device.bdf
    t.rig.reboot()
    t.device = next(d for d in t.rig.info.devices if d.bdf == bdf)
    BOOT.generic_card_setup(t.rig, t.device)


def dump(t, when, ranges):
    """Log the registers, a range at a time so that a hang shows where."""
    regs = t.device.bar(2).start
    values = {}
    for start, end in ranges:
        with t.rig.batch() as b:
            got = [(reg, b.read32(regs + reg)) for reg in range(start, end, 4) if reg not in UNSAFE]
        values.update((reg, r.value) for reg, r in got)
        t.result(f"{when} {start:#06x}", {f"{reg:#06x}": r.value for reg, r in got})
    return values


def dump_pll(t, when):
    regs = t.device.bar(2).start
    old = t.rig.read8(regs + R.CLOCK_CNTL_INDEX)
    got = []
    with t.rig.batch() as b:
        for index in range(0x40):
            b.write8(regs + R.CLOCK_CNTL_INDEX, index)
            got.append(b.read32(regs + R.CLOCK_CNTL_DATA))
        b.write8(regs + R.CLOCK_CNTL_INDEX, old)
    values = [r.value for r in got]
    t.result(f"{when} PLL", {f"{i:#04x}": v for i, v in enumerate(values)})
    return values


def leave_marks(t):
    """Values in every register of MARKED, and what each kept of them."""
    card = R.card_for(t)
    C.stop(t, card)                             # clears FREERUN
    values = {reg: t.rng.getrandbits(32) for reg in MARKED + MARKED_GUI}
    for reg in MARKED:
        card.w(reg, values[reg])
    with t.rig.batch() as b:
        card.queue_writes(b, [(reg, values[reg]) for reg in MARKED_GUI])
        card.wait_idle(b)
    for index in MARKED_PLL:
        card.pll_w(index, 0x0002_0155 + index)
    with t.rig.batch() as b:
        kept = {reg: b.read32(card.regs + reg) for reg in MARKED + MARKED_GUI + [C.PM4_MICRO_CNTL]}
    kept = {reg: r.value for reg, r in kept.items()}
    t.result("marks", {f"{reg:#06x}": v for reg, v in kept.items()})
    return kept, {index: card.pll_r(index) for index in MARKED_PLL}


@test(requires=RAGE128_GL, cases=["reset", "marked", "cold"], seed=1)
def r128_power_dump(t, case):
    marks = plls = None
    if case == "cold":
        if "r128_init" in t.boot.get(t.device.name, {}):
            t.skip("only after a power cycle, without the card's set-up: see the top of the file")
    else:
        if case == "marked":
            marks, plls = leave_marks(t)
        fresh(t)
    config = b"".join(t.rig.cfg_read(t.device.bdf, off).to_bytes(4, "little") for off in range(0, 0x100, 4))
    t.result("before config", config)
    before = dump(t, "before", BEFORE[:2])
    pll = dump_pll(t, "before")
    before.update(dump(t, "before", BEFORE[2:]))
    card = {}
    BOOT.rage128_of_init(t.rig, t.device, card)
    t.result("set-up", card["r128_init"]["ok"])
    if not card["r128_init"]["ok"]:
        t.check("the card came up", True, False)
        return
    after = dump(t, "after", AFTER)
    dump_pll(t, "after")
    if marks:
        now = {**after, **before}
        t.result("kept over the reset", [f"{reg:#06x}" for reg, v in marks.items() if now[reg] == v]
                 + [f"PLL {i:#04x}" for i, v in plls.items() if pll[i] == v])
        t.result("PM4_MICRO_CNTL", {"left as": marks[C.PM4_MICRO_CNTL], "after the reset": now[C.PM4_MICRO_CNTL]})


# ------------------------------------------------------------ the ROM

@test(requires=RAGE128_GL)
def r128_power_rom(t):
    """Reads the same twice, and starts with a ROM's signature."""
    dev, rom = t.device, t.device.bar(6)
    if not rom.assigned:
        t.skip("the ROM has no address")
    old = t.rig.cfg_read(dev.bdf, pci.ROM_BAR)
    t.rig.cfg_write(dev.bdf, pci.ROM_BAR, rom.start & ~0x7FF | 1)
    try:
        data, again = (t.rig.read_block(rom.start, rom.size, 4) for _ in range(2))
    finally:
        t.rig.cfg_write(dev.bdf, pci.ROM_BAR, old)
    t.save("rom.bin", data)
    t.check("second read", data, again)
    t.check("signature", b"\x55\xAA", data[:2])
    t.result("ROM", hashlib.sha1(data).hexdigest(), bytes=len(data), image=data[2] * 512)
    # From the end: what the last 2 KB are full of, and where that begins
    blocks = [data[i:i + 256] for i in range(0, len(data), 256)]
    end = len(blocks)
    while end and len(set(blocks[end - 1])) <= 2:
        end -= 1
    t.result("nothing but one or two values from", 256 * end, values=sorted(set(data[256 * end:])))


# ------------------------------------------------------------ PLLs

DIV_ATOMIC = 1 << 15                    # PPLL_DIV_n, as PPLL_REF_DIV: write to update, reads set until it's done
PLL_REF_DIV, PLL_DIV_0, PLL_VCLK = 0x03, 0x04, 0x08
REFERENCE = 29_498_000
POST = {0: 1, 1: 2, 2: 4, 3: 8, 4: 3, 6: 6, 7: 12}
CLOCK_US = 1_900_000


@test(requires=RAGE128_GL, seed=1)
def r128_power_pll(t):
    card = R.card_for(t)
    for index in MARKED_PLL:
        old = card.pll_r(index)
        kept = {}
        try:
            for value in (0, ALL, *(t.rng.getrandbits(32) for _ in range(3))):
                card.pll_w(index, value)
                kept[f"{value:#010x}"] = card.pll_r(index)
            t.result(f"PLL {index:#04x} kept", kept)
            card.pll_w(index, 0x155)
            t.rig.write8(card.regs + R.CLOCK_CNTL_INDEX, index)          # PLL_WR_EN clear
            t.rig.write32(card.regs + R.CLOCK_CNTL_DATA, 0x2AA)
            t.result(f"PLL {index:#04x} after 0x155, then 0x2aa without PLL_WR_EN", card.pll_r(index))
        finally:
            card.pll_w(index, old & ~DIV_ATOMIC)


def set_div(t, card, n, value):
    """PPLL_DIV_n as the Open Firmware driver sets it: the value, then the same with the update bit."""
    card.pll_w(PLL_DIV_0 + n, value)
    card.pll_w(PLL_DIV_0 + n, value | DIV_ATOMIC)
    t.rig.delay(20_000)
    return card.pll_r(PLL_DIV_0 + n)


def raster(t, card):
    """Lines since frame 0. The frame counter counts in the last line."""
    total = (card.r(CRTC_V_TOTAL_DISP) & 0x7FF) + 1
    while True:
        with t.rig.batch() as b:
            frame, line, again = (b.read32(card.regs + r) for r in (CRTC_CRNT_FRAME, CRTC_VLINE_CRNT_VLINE, CRTC_CRNT_FRAME))
        if frame.value == again.value:
            return (frame.value & FRAME_MASK) * total + ((line.value >> 16 & 0x7FF) + 1) % total


def pixel_clock(t, card, us=CLOCK_US):
    """In Hz. A pause on the rig can only make it too high, so the lowest of three."""
    h_total = 8 * ((card.r(0x200) & 0x1FF) + 1)
    rates = []
    for _ in range(3):
        start = raster(t, card)
        t.rig.delay(us)
        rates.append((raster(t, card) - start) * h_total * 1e6 / us)
    return min(rates), rates


@test(requires=RAGE128_GL, cases=[f"post-{n}" for n in range(8)] + ["source-0"])
def r128_power_clock(t, case):
    """The post dividers are the manual's; code 5 it calls reserved. Everything reads up to 1% high: the rig's delay
    is a little long."""
    card = R.card_for(t)
    kind, n = case.split("-")
    n = int(n)
    ref = card.pll_r(PLL_REF_DIV) & 0x3FF
    old, vclk = card.pll_r(PLL_DIV_0), card.pll_r(PLL_VCLK)
    feedback = 239
    try:
        if kind == "post":
            back = set_div(t, card, 0, n << 16 | feedback)
            expected = REFERENCE * feedback / ref / POST[n] if n in POST else None
        else:
            card.pll_w(PLL_VCLK, vclk & ~3 | n)
            back, expected = card.pll_r(PLL_VCLK), None
        t.rig.delay(50_000)
        clock, rates = pixel_clock(t, card)
    finally:
        card.pll_w(PLL_VCLK, vclk)
        set_div(t, card, 0, old & ~DIV_ATOMIC)
    t.result("pixel clock", clock, rates=rates, vco=REFERENCE * feedback / ref, reads_back=back,
             divider=round(REFERENCE * feedback / ref / clock, 2) if clock else None)
    if expected:
        t.check("pixel clock, kHz", round(expected / 1000), round(clock / 1000), tol=round(expected / 1000 * 0.02))


@test(requires=RAGE128_GL, cases=[1, 2, 3])
def r128_power_select(t, n):
    """PPLL_DIV_SEL is CLOCK_CNTL_INDEX bits 9:8. In run 20261228-110908 changing it alone did nothing."""
    card = R.card_for(t)
    ref = card.pll_r(PLL_REF_DIV)
    old = card.pll_r(PLL_DIV_0 + n)
    feedback = 160 + 20 * n                     # one for each, so that the clock says which is in use
    value = 3 << 16 | feedback
    index = card.regs + R.CLOCK_CNTL_INDEX

    steps = {"DIV_n written": lambda: card.pll_w(PLL_DIV_0 + n, value),
             "selected": lambda: t.rig.write8(index + 1, n),
             "DIV_n's update bit": lambda: card.pll_w(PLL_DIV_0 + n, value | DIV_ATOMIC),
             "REF_DIV's update bit": lambda: card.pll_w(PLL_REF_DIV, ref | DIV_ATOMIC),
             "0 selected again": lambda: t.rig.write8(index + 1, 0),
             "DIV_0's update bit": lambda: card.pll_w(PLL_DIV_0, card.pll_r(PLL_DIV_0) | DIV_ATOMIC),
             "REF_DIV's update bit again": lambda: card.pll_w(PLL_REF_DIV, ref | DIV_ATOMIC)}
    seen = {}
    try:
        for what, write in steps.items():
            write()
            t.rig.delay(50_000)
            clock = pixel_clock(t, card, 400_000)[0]
            seen[what] = {"MHz": round(clock / 1e6, 2), "index": card.r(R.CLOCK_CNTL_INDEX)}
    finally:
        t.rig.write8(index + 1, 0)
        card.pll_w(PLL_DIV_0 + n, old & ~DIV_ATOMIC)
        card.pll_w(PLL_REF_DIV, ref | DIV_ATOMIC)
        set_div(t, card, 0, card.pll_r(PLL_DIV_0) & ~DIV_ATOMIC)
    t.result("pixel clock", seen, by_div_0=25.18, by_div_n=round(REFERENCE * feedback / (ref & 0x3FF) / 8 / 1e6, 2))


@test(requires=RAGE128_GL, cases=["soft-reset", "reset"])
def r128_power_freerun(t, case):
    """Mac OS 9 never writes the register, so something has to have set the bit. "reset" also reads it before
    _boot.py's set-up."""
    card = R.card_for(t)
    C.stop(t, card)
    card.w(C.PM4_MICRO_CNTL, 0)
    seen = {"cleared": card.r(C.PM4_MICRO_CNTL)}
    if case == "soft-reset":
        card.engine_reset()
    else:
        fresh(t)
        seen["after the reset"] = t.rig.read32(t.device.bar(2).start + C.PM4_MICRO_CNTL)
        BOOT.rage128_of_init(t.rig, t.device, {})
    seen["end"] = t.rig.read32(t.device.bar(2).start + C.PM4_MICRO_CNTL)
    t.result("PM4_MICRO_CNTL", seen)
    t.check("FREERUN cleared", 0, seen["cleared"], mask=C.FREERUN)


# ------------------------------------------------------------ interrupts

class Interrupts:
    """GEN_INT_CNTL clear for the length of a case, and VLINE's line put back."""

    def __init__(self, t):
        self.t, self.card = t, R.card_for(t)
        self.regs = self.card.regs
        total = self.card.r(CRTC_V_TOTAL_DISP)
        self.total, self.visible = (total & 0x7FF) + 1, (total >> 16 & 0x7FF) + 1

    def __enter__(self):
        self.vline = self.card.r(CRTC_VLINE_CRNT_VLINE) & 0x7FF
        self.card.w(GEN_INT_CNTL, 0)
        self.card.w(GEN_INT_STATUS, ALL)
        return self

    def __exit__(self, *exc):
        self.card.w(GEN_INT_CNTL, 0)
        self.card.w(CRTC_VLINE_CRNT_VLINE, self.vline)
        self.card.w(GEN_INT_STATUS, ALL)
        return False

    def w(self, b, reg, value, width=4):
        b.write(self.regs + reg, value, width)

    def status(self, b):
        return b.read32(self.regs + GEN_INT_STATUS)

    def line(self, b):
        return b.read32(self.regs + CRTC_VLINE_CRNT_VLINE)

    def wait_line(self, b, line):
        b.poll(self.regs + CRTC_VLINE_CRNT_VLINE, LINE_MASK, line << 16, 3 * FRAME_US)

    def wait_bit(self, b, bit):
        return b.poll(self.regs + GEN_INT_STATUS, bit, bit, 3 * FRAME_US)


def line_of(r):
    return r.value >> 16 & 0x7FF


def batch_or_none(t, queue):
    """Queue with queue(b) and run; None if a wait in it timed out."""
    try:
        with t.rig.batch() as b:
            return queue(b) or True
    except AgentError as e:
        if e.name != "TIMEOUT":
            raise
        return None


@test(requires=RAGE128_GL)
def r128_crtc_status(t):
    """Every bit against the line and frame."""
    card = R.card_for(t)
    looks = []
    for _ in range(4):
        with t.rig.batch() as b:
            for _ in range(500):
                looks.append([b.read32(card.regs + reg) for reg in (CRTC_CRNT_FRAME, CRTC_VLINE_CRNT_VLINE, CRTC_STATUS,
                                                                    CRTC_VLINE_CRNT_VLINE)])
                b.delay(35)
    t.result("frame, line, status", [[f.value, line_of(at), s.value] for f, at, s, end in looks if line_of(at) == line_of(end)])


@test(requires=RAGE128_GL, seed=1)
def r128_int_cntl(t):
    """With nothing pending. Everything is off again a few microseconds later."""
    with Interrupts(t) as i:
        kept = {}
        for value in (0, ALL, *(t.rng.getrandbits(32) for _ in range(3))):
            with t.rig.batch() as b:
                i.w(b, GEN_INT_STATUS, ALL)
                i.w(b, GEN_INT_CNTL, value)
                cntl, status = b.read32(i.regs + GEN_INT_CNTL), i.status(b)
                i.w(b, GEN_INT_CNTL, 0)
            kept[f"{value:#010x}"] = [cntl.value, status.value]
        t.result("written: GEN_INT_CNTL, GEN_INT_STATUS", kept)


EVENTS = {"vblank": VBLANK, "vsync": VSYNC, "vline": VLINE}


@test(requires=RAGE128_GL, cases=["vblank", "vsync"] + [f"vline-{n}" for n in (0, 1, 100, 479, 480, 523, 524, 525, 1000)])
def r128_int_when(t, case):
    """Waits for the bit from some way off, a different one each time, as the rig's pauses are regular. Then reads the
    line. A reading can be late but not early, so the earliest is logged, with how often each came up."""
    name, _, line = case.partition("-")
    bit = EVENTS[name]
    seen, never = {}, 0
    with Interrupts(t) as i:
        if line:
            i.card.w(CRTC_VLINE_CRNT_VLINE, int(line))
        t.result("CRTC", {"V_TOTAL_DISP": i.card.r(CRTC_V_TOTAL_DISP), "V_SYNC_STRT_WID": i.card.r(CRTC_V_SYNC_STRT_WID),
                          "VLINE": i.card.r(CRTC_VLINE_CRNT_VLINE) & 0x7FF})
        near = int(line) if line and int(line) < i.total else i.visible

        def begin(b):
            i.wait_line(b, (near - t.rng.randrange(40, 350)) % i.total)
            i.w(b, GEN_INT_STATUS, ALL)

        def wait(b):
            begin(b)
            early = i.status(b)
            i.wait_bit(b, bit)
            return early, i.line(b)

        while sum(seen.values()) < SAMPLES and never < TRIES:
            got = batch_or_none(t, wait)
            if got is None:
                never += 1
                if never >= 6 and not seen:     # a pause can hide the line it starts at, but not six times
                    break
            elif not got[0].value & bit:
                seen[line_of(got[1])] = seen.get(line_of(got[1]), 0) + 1
            else:
                never += 1
        # GEN_INT_STATUS after two whole frames, for "never"
        i.card.w(GEN_INT_STATUS, ALL)
        t.rig.delay(3 * FRAME_US)
        t.result("status after two frames", i.card.r(GEN_INT_STATUS))
    t.result("line", min(seen, key=lambda at: (at - near + 20) % i.total) if seen else None, seen=seen, timeouts=never)


@test(requires=RAGE128_GL, cases=["vblank", "vsync", "vline"])
def r128_int_again(t, case):
    """The status and line right after acknowledging the bit, and eight more times, 10 us apart; for vblank also
    halfway down the blanking. Kept if no pause got between them."""
    bit = EVENTS[case]
    with Interrupts(t) as i:
        i.card.w(CRTC_VLINE_CRNT_VLINE, 200)

        def looks(b):
            i.wait_line(b, first - t.rng.randrange(40, 200))
            i.w(b, GEN_INT_STATUS, ALL)
            i.wait_bit(b, bit)
            got = [(i.status(b), i.line(b))]
            i.w(b, GEN_INT_STATUS, bit)
            for _ in range(9):
                got.append((i.status(b), i.line(b)))
                b.delay(10)
            if case == "vblank":
                b.delay(500)
                i.w(b, GEN_INT_STATUS, bit)
                got.append((i.status(b), i.line(b)))
            return got

        first = {"vblank": i.visible, "vsync": i.card.r(CRTC_V_SYNC_STRT_WID) & 0x7FF,
                 "vline": 200}[case]
        for _ in range(TRIES):
            got = batch_or_none(t, looks)
            if got and abs(line_of(got[0][1]) - first) <= 2 and 0 <= line_of(got[9][1]) - line_of(got[0][1]) <= 6 \
                    and line_of(got[-1][1]) < i.total - 2:
                t.result("status, line", [[s.value, line_of(at)] for s, at in got])
                return
    t.check("a try without a pause", True, False)


@test(requires=RAGE128_GL)
def r128_int_now(t):
    """Set to the current line, does it come up at once, in the next frame, or not at all?"""
    with Interrupts(t) as i:
        def set_now(b):
            i.w(b, CRTC_VLINE_CRNT_VLINE, NOWHERE)
            i.wait_line(b, 200)
            i.w(b, GEN_INT_STATUS, ALL)
            i.w(b, CRTC_VLINE_CRNT_VLINE, 200)
            at_once, line = i.status(b), i.line(b)
            b.delay(100)
            later, end = i.status(b), i.line(b)
            i.wait_line(b, 150)
            frame = i.status(b)
            i.wait_line(b, 250)
            return at_once, line, later, end, frame, i.status(b)

        for _ in range(TRIES):
            got = batch_or_none(t, set_now)
            if got and line_of(got[1]) == 200 and line_of(got[3]) < 210:
                names = ("at once", None, "a few lines on", None, "next frame, before the line", "next frame, after it")
                t.result("VLINE", {n: bool(r.value & VLINE) for n, r in zip(names, got) if n})
                return
    t.check("a try without a pause", True, False)


# What to write, with VBLANK, VLINE and VSYNC all pending: (register, value, width)
ACKS = {"zero": (GEN_INT_STATUS, 0, 4), "vblank": (GEN_INT_STATUS, VBLANK, 4), "vline": (GEN_INT_STATUS, VLINE, 4),
        "vsync": (GEN_INT_STATUS, VSYNC, 4), "byte-0": (GEN_INT_STATUS, VLINE, 1), "byte-1": (GEN_INT_STATUS + 1, 0xFF, 1),
        "save": (CRTC_STATUS, 2, 4), "save-zero": (CRTC_STATUS, 0, 4), "all": (GEN_INT_STATUS, ALL, 4)}


@test(requires=RAGE128_GL, cases=list(ACKS))
def r128_int_ack(t, case):
    """In the visible part of the frame, so that nothing comes up again meanwhile."""
    reg, value, width = ACKS[case]
    with Interrupts(t) as i:
        i.card.w(CRTC_VLINE_CRNT_VLINE, 100)

        def ack(b):
            i.wait_line(b, 200)
            b.delay(FRAME_US)                   # a whole frame: every bit has come up
            i.wait_line(b, 150)
            before = i.status(b), b.read32(i.regs + CRTC_STATUS)
            i.w(b, reg, value, width)
            return (*before, i.status(b), b.read32(i.regs + CRTC_STATUS), i.line(b))

        for _ in range(TRIES):
            got = batch_or_none(t, ack)
            if got and line_of(got[4]) < 400:
                break
        else:
            t.check("a try without a pause", True, False)
            return
    before, crtc, after, crtc_after, _ = (r.value for r in got)
    t.result("GEN_INT_STATUS, CRTC_STATUS", {"before": [before, crtc], "after": [after, crtc_after]})
    t.check("VBLANK, VLINE and VSYNC pending", 7, before & 7)
    if reg != CRTC_STATUS:
        lane = value << 8 * (reg & 3)
        t.check("after", before & 7 & ~lane, after & 7)


IDLE = ["nothing", "scratch", "small", "big", "cleared-busy", "flush"]


@test(requires=RAGE128_GL, cases=IDLE)
def r128_int_idle(t, case):
    """GUI_IDLE with nothing sent, after register writes, a 1x1 and a 1024x1024 fill, the same acknowledged while
    the engine is busy with it, and a flush of the pixel cache."""
    with Interrupts(t) as i:
        card = i.card
        C.stop(t, card)
        with t.rig.batch() as b:
            card.queue_writes(b, card.default_state(6))
            card.wait_idle(b)
        size = {"small": 1, "big": 1024, "cleared-busy": 1024}.get(case)
        writes = card.solid_fill(6, 0, 0, size, size, 0x12345678) if size else []
        if case == "scratch":
            writes = [(reg, 0) for reg in C.SCRATCH]
        elif case == "flush":
            writes = [(0x1748, 3)]              # PC_GUI_CTLSTAT
        gui = i.regs + R.GUI_STAT
        with t.rig.batch() as b:
            card.wait_idle(b)
            b.delay(100)
            i.w(b, GEN_INT_STATUS, ALL)
            looks = [("acknowledged while idle", i.status(b), b.read32(gui))]
            for reg, value in writes:
                i.w(b, reg, value)
            looks.append(("sent", i.status(b), b.read32(gui)))
            if case == "cleared-busy":
                b.delay(200)
                i.w(b, GEN_INT_STATUS, ALL)
                looks.append(("acknowledged", i.status(b), b.read32(gui)))
            card.wait_idle(b)
            looks.append(("idle", i.status(b), b.read32(gui)))
            b.delay(2000)
            looks.append(("later", i.status(b), b.read32(gui)))
            i.w(b, GEN_INT_STATUS, ALL)
            looks.append(("acknowledged again", i.status(b), b.read32(gui)))
        card.finish()
        t.result("GUI_IDLE, busy", {what: [bool(s.value & GUI_IDLE), bool(g.value & R.GUI_ACTIVE)] for what, s, g in looks})


@test(requires=RAGE128_GL, cases=["snapshot", "soft-reset"])
def r128_int_other(t, case):
    with Interrupts(t) as i:
        if case == "soft-reset":
            i.card.engine_reset()
            t.result("status after a GUI soft reset", i.card.r(GEN_INT_STATUS))
            return
        looks = []
        for write in (None, None, 0, ALL):
            if write is not None:
                for reg in SNAPSHOT.values():
                    i.card.w(reg, write)
            with t.rig.batch() as b:
                looks.append([b.read32(i.regs + reg) for reg in SNAPSHOT.values()] + [i.line(b), i.status(b)])
            t.rig.delay(5000)
        t.result("registers, line and status: twice, then after writing 0 and ones",
                 [[r.value for r in look] for look in looks], registers=list(SNAPSHOT))


# ------------------------------------------------------------ the interrupt line

PIC = (0x20, 0xA0)                      # reading these gives the interrupt request register: Linux leaves it selected
PIC_MASK = (0x21, 0xA1)
PIC_LEVEL = (0x4D0, 0x4D1)


def pic(b, ports):
    return [b.io_read(port, 1) for port in ports]


def word(pair):
    return pair[0].value | pair[1].value << 8


@test(requires=RAGE128_GL, cases=["vblank", "vsync", "vline", "idle"])
def r128_int_line(t, case):
    """INTA should follow GEN_INT_STATUS & GEN_INT_CNTL. Read on the PC's side, where the card's request shows even
    with the interrupt masked. A line something else is using is left alone: nobody would answer the card."""
    irq = t.rig.cfg_read(t.device.bdf, 0x3C, 1)
    with t.rig.batch() as b:
        mask, level = pic(b, PIC_MASK), pic(b, PIC_LEVEL)
    t.result("PC", {"IRQ": irq, "masked": word(mask), "level-triggered": word(level)})
    if not 0 < irq < 16:
        t.skip(f"the PC gave the card no interrupt (line {irq})")
    if not word(mask) >> irq & 1:
        t.skip(f"IRQ {irq} is in use on the PC")
    bit = {"idle": GUI_IDLE}.get(case) or EVENTS[case]
    looks = []
    with Interrupts(t) as i:
        card = i.card
        C.stop(t, card)
        with t.rig.batch() as b:
            card.queue_writes(b, card.default_state(6))
            card.wait_idle(b)

        def look(b, what):
            b.delay(5)
            looks.append((what, i.status(b), pic(b, PIC), b.cfg_read(t.device.bdf, 0x04)))

        def sequence(b):
            looks.clear()
            i.w(b, CRTC_VLINE_CRNT_VLINE, 200)
            i.wait_line(b, 100)
            i.w(b, GEN_INT_STATUS, ALL)
            look(b, "nothing pending")
            i.w(b, GEN_INT_CNTL, bit)
            look(b, "enabled, not pending")
            i.w(b, GEN_INT_CNTL, 0)
            if case == "idle":
                for reg, value in card.solid_fill(6, 0, 0, 16, 16, 0):
                    i.w(b, reg, value)
            i.wait_bit(b, bit)
            b.delay(200)                        # past the line and the sync pulse
            look(b, "pending, not enabled")
            i.w(b, GEN_INT_CNTL, bit)
            look(b, "pending and enabled")
            i.w(b, GEN_INT_CNTL, 0)
            look(b, "disabled")
            i.w(b, GEN_INT_CNTL, bit)
            look(b, "enabled again")
            i.w(b, GEN_INT_STATUS, bit)
            look(b, "acknowledged")
            i.w(b, GEN_INT_CNTL, 0)

        for _ in range(TRIES):
            if batch_or_none(t, sequence):
                break
            i.card.w(GEN_INT_CNTL, 0)
        else:
            t.check("a try without a pause", True, False)
            return
    seen = {what: {"status": s.value, "requested": bool(word(p) >> irq & 1), "requests": word(p),
                   "PCI status": c.value >> 16} for what, s, p, c in looks}
    t.result("steps", seen)
    if any(step["requested"] for step in seen.values()):
        for what, step in seen.items():
            enabled = "enabled" in what.replace("not enabled", "") or what == "acknowledged"
            t.check(what, bool(step["status"] & bit and enabled), step["requested"])
    else:
        t.result("INTA", "never seen on the interrupt controller")
