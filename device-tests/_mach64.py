"""Shared helpers for mach64 GT-B (RAGE II+DVD, RAGE IIC) engine tests: register offsets, FIFO-paced writes,
engine reset and recovery, and the three ways of drawing a rectangle (2D fill, 3D trapezoid, front-end
scaler). Not a test file (the leading underscore keeps the runner from loading it); test files load it
with _sibling("_mach64").

Register names are recalled from atyfb / Xorg atiregs.h and 86Box's vid_ati_mach64_3d.c; the 3D and
scaler set-ups follow the Mac OS RAVE driver's streams (macrun) and 86Box's model, and are marked where
they're a guess.
"""
import struct
import zlib

from pcipoke import AgentError, RigLost

# The mach64 GT-B cards these tests run on, for @test(requires=...). A test common to both lists
# RAGE2; one that only applies to one model uses that model's own filter.
RAGE2DVD_ID, RAGE2C_PCI_ID = 0x4755, 0x4756           # RAGE II+DVD (GU), RAGE IIC PCI (GV)
RAGE2 = dict(vendor=0x1002, device=(RAGE2DVD_ID, RAGE2C_PCI_ID))
RAGE2DVD = dict(vendor=0x1002, device=RAGE2DVD_ID)
RAGE2C_PCI = dict(vendor=0x1002, device=RAGE2C_PCI_ID)
MIN_VRAM = 4 << 20                  # the tests put surfaces and textures up to 4 MB
REGS = 0x7FFC00                     # block 0 in the aperture (BAR0)

# ---------------------------------------------------------------- registers (byte offsets in block 0)
BUS_CNTL, GEN_TEST_CNTL = 0x0A0, 0x0D0
CLOCK_CNTL = 0x090                  # byte 0: VCLK select 1:0; byte 1: PLL index 7:2, write enable 1; byte 2: data
DST_OFF_PITCH, DST_X, DST_Y, DST_Y_X = 0x100, 0x104, 0x108, 0x10C
DST_WIDTH, DST_HEIGHT, DST_HEIGHT_WIDTH, DST_X_WIDTH = 0x110, 0x114, 0x118, 0x11C     # writes start fills
DST_BRES_LNTH, DST_BRES_ERR, DST_BRES_INC, DST_BRES_DEC, DST_CNTL = 0x120, 0x124, 0x128, 0x12C, 0x130
DST_Y_X_ALIAS = 0x134               # GT: the 3D driver's DST_Y_X
TRAIL_BRES_ERR, TRAIL_BRES_INC, TRAIL_BRES_DEC, LEAD_BRES_LNTH = 0x138, 0x13C, 0x140, 0x144
Z_OFF_PITCH, Z_CNTL = 0x148, 0x14C
SRC_OFF_PITCH, SRC_WIDTH1, SRC_HEIGHT1, SRC_WIDTH2, SRC_HEIGHT2 = 0x180, 0x190, 0x194, 0x1A8, 0x1AC
SRC_CNTL = 0x1B4
TEX_SIZE_PITCH = 0x370
TEX_0_OFF = 0x1C0                   # TEX_0_OFF..TEX_10_OFF at 0x1C0..0x1E8
SCALE_OFF, SCALE_WIDTH, SCALE_HEIGHT, SCALE_PITCH = 0x1C0, 0x1DC, 0x1E0, 0x1EC    # = TEX_0/7/8_OFF
SCALE_X_INC, SCALE_Y_INC, SCALE_VACC, SCALE_3D_CNTL = 0x1F0, 0x1F4, 0x1F8, 0x1FC
HOST_CNTL, PAT_CNTL = 0x240, 0x288
SC_LEFT, SC_RIGHT, SC_LEFT_RIGHT = 0x2A0, 0x2A4, 0x2A8
SC_TOP, SC_BOTTOM, SC_TOP_BOTTOM = 0x2AC, 0x2B0, 0x2B4
DP_BKGD_CLR = 0x2C0
DP_FRGD_CLR, DP_WRITE_MASK, DP_CHAIN_MASK, DP_PIX_WIDTH, DP_MIX, DP_SRC = 0x2C4, 0x2C8, 0x2CC, 0x2D0, 0x2D4, 0x2D8
DST_X_Y, DST_WIDTH_HEIGHT = 0x2E8, 0x2EC        # VT-B names; 86Box assumes the GT-B has them [?]
CLR_CMP_CNTL, FIFO_STAT, GUI_TRAJ_CNTL, GUI_STAT = 0x308, 0x310, 0x330, 0x338
S_X_INC2, S_Y_INC2, S_XY_INC2, S_XINC_START, S_Y_INC, S_START = 0x340, 0x344, 0x348, 0x34C, 0x350, 0x354
T_X_INC2, T_Y_INC2, T_XY_INC2, T_XINC_START, T_Y_INC, T_START = 0x358, 0x35C, 0x360, 0x364, 0x368, 0x36C
# 86Box: S_Y_INC is also SCALE_Y_PITCH
RED_X_INC, RED_Y_INC, RED_START = 0x3C0, 0x3C4, 0x3C8      # also SCALE_X_INC, -, SCALE_HACC
GREEN_X_INC, GREEN_Y_INC, GREEN_START = 0x3CC, 0x3D0, 0x3D4  # also SCALE_Y_INC
BLUE_X_INC, BLUE_Y_INC, BLUE_START = 0x3D8, 0x3DC, 0x3E0    # also SCALE_XUV_INC, -, SCALE_UV_HACC
Z_X_INC, Z_Y_INC, Z_START = 0x3E4, 0x3E8, 0x3EC
ALPHA_X_INC, ALPHA_Y_INC, ALPHA_START = 0x3F0, 0x3F4, 0x3F8

NAMES = {v: k for k, v in globals().items() if k.isupper() and isinstance(v, int) and 0x0A0 <= v < 0x400}

BUS_HOST_ERR_ACK = 0x00800000
GUI_ENGINE_ENABLE = 0x100
GUI_ACTIVE = 1

# 3D-side registers zeroed before a case (as rage2_macrun.py does): not the initiators, HOST_DATA,
# the scissors and DP registers (set per draw), TEX_PALETTE (a write loads a palette entry).
ZERO_REGS = ([0x124, 0x128, 0x12C, 0x130, 0x134, 0x138, 0x13C, 0x140, 0x148, 0x14C, 0x180, 0x18C, 0x190,
              0x194, 0x1A8, 0x1AC, 0x1B4] + list(range(0x1C0, 0x1E8, 4)) + [0x1FC, 0x300, 0x304, 0x308, 0x330]
             + list(range(0x340, 0x374, 4)) + list(range(0x3C0, 0x3FC, 4)))

# DP_PIX_WIDTH: destination 3:0, source 11:8, host 19:16, scaler/texture source 31:28; 3 = ARGB1555
PIX_2D_16 = 0x00030303
PIX_3D_16 = 0x30030303
PIX_2D_32 = 0x00060606

FIFO_GROUP = 8
FIFO_WAIT_US = 200_000
IDLE_WAIT_US = 200_000


def lr(left, right):
    """SC_LEFT_RIGHT (or any packed pair) from raw 16-bit fields."""
    return ((right & 0xFFFF) << 16) | (left & 0xFFFF)


tb = lr                              # SC_TOP_BOTTOM: top 15:0, bottom 31:16


def yx(x, y):
    """DST_Y_X from raw 16-bit fields: X in the high half, Y in the low half."""
    return ((x & 0xFFFF) << 16) | (y & 0xFFFF)


def off_pitch(offset, pitch_px):
    """DST_OFF_PITCH: pitch in 8-pixel units at 31:22, offset in 8-byte units at 19:0."""
    return ((pitch_px // 8) << 22) | (offset // 8)


class Writer:
    """Register writes into a batch, paced by the FIFO: before every 8 writes, wait for 8 free entries
    (FIFO_STAT bits 15:8 clear), as atyfb does."""

    def __init__(self, b, regs):
        self.b, self.regs, self.pending = b, regs, FIFO_GROUP

    def wait_fifo(self):
        self.b.poll(self.regs + FIFO_STAT, 0xFF00, 0, FIFO_WAIT_US)
        self.pending = 0

    def reg(self, off, value, width=4):
        if self.pending >= FIFO_GROUP:
            self.wait_fifo()
        self.b.write(self.regs + off, value & ((1 << (8 * width)) - 1), width)
        self.pending += 1

    def regs_(self, pairs):
        for off, value in pairs:
            self.reg(off, value)

    def drain(self, timeout_us=IDLE_WAIT_US):
        """Wait until the FIFO is empty and the engine idle (GUI_ACTIVE clear)."""
        self.b.poll(self.regs + GUI_STAT, GUI_ACTIVE, 0, timeout_us)
        self.pending = 0


class Recorder(Writer):
    """A writer, made from another, that also keeps what it writes: log, [(offset, value)]."""

    def __init__(self, w):
        super().__init__(w.b, w.regs)
        self.log = []

    def reg(self, off, value, width=4):
        super().reg(off, value, width)
        self.log.append((off, value & 0xFFFFFFFF))


def ready(t):
    """_boot.py's record of the card's bring-up (card["gu_init"]) if it ran and its VRAM test
    passed, else None. vram_bytes is the size the bring-up found."""
    init = t.boot.get(t.device.name, {}).get("gu_init") if t.device else None
    return init if init and init["ok"] else None


class Card:
    """The card under test (any of RAGE2): BAR0's aperture and register block."""

    def __init__(self, t):
        init = ready(t)
        if not init:
            t.skip("_boot.py's card init didn't run or its VRAM test failed")
        if init["vram_bytes"] < MIN_VRAM:
            t.skip(f"{init['vram_bytes'] >> 20} MB of VRAM; these tests need {MIN_VRAM >> 20} MB")
        self.t, self.rig = t, t.rig
        self.ap = t.device.bar(0).start
        self.regs = self.ap + REGS

    def r(self, off, width=4):
        return self.rig.read(self.regs + off, width)

    def engine_reset(self):
        """GEN_TEST_CNTL bit 8 off and on, GUI_STAT/FIFO_STAT cleared, host errors acknowledged (as the
        Mac OS driver does). Registers only: safe while the engine is stuck."""
        gen = self.rig.read32(self.regs + GEN_TEST_CNTL)
        with self.rig.batch() as b:
            b.write(self.regs + GEN_TEST_CNTL, gen & ~GUI_ENGINE_ENABLE, 4)
            b.write(self.regs + GEN_TEST_CNTL, gen | GUI_ENGINE_ENABLE, 4)
            b.write(self.regs + GUI_STAT, 0, 4)
            b.write(self.regs + FIFO_STAT, 0, 4)
        bus = self.rig.read32(self.regs + BUS_CNTL)
        self.rig.write32(self.regs + BUS_CNTL, bus | BUS_HOST_ERR_ACK)

    def run(self, build):
        """Queue build(w) in a batch and run it. Returns (results of build, None) or (None, GUI_STAT)
        if a FIFO or idle wait timed out, the engine then reset (see settle)."""
        try:
            with self.rig.batch() as b:
                out = build(Writer(b, self.regs))
            return out, None
        except AgentError as e:
            if e.name != "TIMEOUT":
                raise
            return None, self._recover(e.detail)

    def settle(self, timeout_us=IDLE_WAIT_US):
        """Wait for idle. Returns None, or GUI_STAT at the timeout after recovering (see _recover)."""
        return self.run(lambda w: w.drain(timeout_us))[1]

    def _recover(self, stuck):
        """The engine didn't go idle: engine reset before anything touches VRAM (on the Rage 128 a VRAM
        access then hung the PCI bus); reboot the rig if that doesn't clear it."""
        t = self.t
        print(f"      {t.case}: engine still busy (GUI_STAT {stuck:#010x})", end="")
        self.engine_reset()
        try:
            self.rig.poll(self.regs + GUI_STAT, GUI_ACTIVE, 0, IDLE_WAIT_US)
            print("; an engine reset cleared it")
            t.result("stuck", stuck, cleared="engine reset")
            return stuck
        except AgentError as e:
            if e.name != "TIMEOUT":
                raise
        print("; an engine reset didn't: rebooting the rig")
        t.result("stuck", stuck, cleared=None)
        self.rig.reboot()
        raise RigLost("rebooted the rig: the engine stayed busy after an engine reset")


DAC_W_INDEX, DAC_DATA, DAC_R_INDEX, DAC_CNTL = 0x0C0, 0x0C1, 0x0C3, 0x0C4
DAC_8BIT, DAC_CL8_INDEX = 0x100, 0x800      # DAC_CNTL: 8 bits a channel; CL8 texels index the palette


class ScreenPalette:
    """The DAC's palette, which is also the texture palette, and DAC_CNTL: read at the start of a with block and put back at its
    end, in 8-bit mode (in 6-bit mode the low 2 bits would get lost)."""

    def __init__(self, card):
        self.card = card

    def read(self):
        """768 bytes, as DAC_CNTL has them read."""
        def go(w):
            w.b.write(w.regs + DAC_R_INDEX, 0, 1)
            return [w.b.read(w.regs + DAC_DATA, 1) for _ in range(768)]
        return [v.value for v in self.card.run(go)[0]]

    def load(self, values):
        """768 bytes through the DAC's ports, bit 11 clear."""
        def go(w):
            w.b.write(w.regs + DAC_CNTL, self.cntl & ~DAC_CL8_INDEX | DAC_8BIT, 4)
            w.b.write(w.regs + DAC_W_INDEX, 0, 1)
            for v in values:
                w.b.write(w.regs + DAC_DATA, v, 1)
        self.card.run(go)

    def colours(self, colours):
        self.load([v >> s & 255 for v in colours for s in (16, 8, 0)])

    def __enter__(self):
        self.card.engine_reset()
        self.cntl = self.card.r(DAC_CNTL)
        self.card.rig.write32(self.card.regs + DAC_CNTL, self.cntl & ~DAC_CL8_INDEX | DAC_8BIT)
        self.old = self.read()
        return self

    def __exit__(self, *_):
        self.load(self.old)
        self.card.rig.write32(self.card.regs + DAC_CNTL, self.cntl)


def recorded(card, uploads, draw, surfaces, prep=None):
    """Draw something so that a report can draw it again: uploads, [(VRAM offset, bytes)], then an engine reset (the dither
    carry starts at 0) and draw(w), whose writes are kept; then read surfaces, [(VRAM offset, length)]. Saves writes.zlib,
    uploads.zlib and surfaces.zlib (each in one piece, their places in the "layout" result). prep(w) goes before the reset.
    Returns what draw returned, or None if the engine got stuck."""
    t = card.t
    t.result("layout", dict(uploads=[[at, len(data)] for at, data in uploads], surfaces=[list(s) for s in surfaces]))

    def before(w):
        base_state(w)
        w.drain()
        for at, data in uploads:
            w.b.write_block(card.ap + at, data + bytes(-len(data) % 4), 4)
        if prep:
            prep(w)

    def build(w):
        w = Recorder(w)
        out = draw(w)
        w.drain()
        return w.log, out

    card.engine_reset()
    _, stuck = card.run(before)
    if stuck is None:
        card.engine_reset()
        got, stuck = card.run(build)
    t.result("done", None, stuck=stuck)
    if stuck is not None:
        return None
    log, out = got
    t.save("writes.zlib", zlib.compress(struct.pack(f"<{2 * len(log)}I", *(v for pair in log for v in pair)), 9))
    t.save("uploads.zlib", zlib.compress(b"".join(data for _, data in uploads), 6))
    t.save("surfaces.zlib", zlib.compress(b"".join(t.rig.read_block(card.ap + at, n, 4) for at, n in surfaces), 6))
    return out


def plls(t):
    """All 32 PLL registers, read with the write enable clear."""
    io = t.device.bar(1).start
    old = t.rig.io_read(io + CLOCK_CNTL + 1, 1)
    try:
        with t.rig.batch() as b:
            out = []
            for index in range(32):
                b.io_write(io + CLOCK_CNTL + 1, index << 2 | old & 1, 1)
                out.append(b.io_read(io + CLOCK_CNTL + 2, 1))
    finally:
        t.rig.io_write(io + CLOCK_CNTL + 1, old & ~2, 1)
    return [r.value for r in out]


# ---------------------------------------------------------------- state and drawing

def base_state(w):
    """What every case starts from: the 3D side zeroed, 2D controls as the Mac OS driver leaves them
    (DP_CHAIN_MASK for 16 bpp), no Z, no 3D, no colour compare."""
    for off in ZERO_REGS:
        w.reg(off, 0)
    w.regs_(((SRC_CNTL, 0), (HOST_CNTL, 0), (PAT_CNTL, 0), (DP_CHAIN_MASK, 0x4210), (CLR_CMP_CNTL, 0),
             (Z_CNTL, 0), (SCALE_3D_CNTL, 0), (DP_WRITE_MASK, 0xFFFFFFFF)))


def fill(w, offset, pitch_px, pix, sc_lr, sc_tb, x, y, width, height, colour, mix=0x00070007):
    """2D solid fill (DP_FRGD_CLR, left to right, top to bottom). x, y, width, height are raw fields;
    width and height must leave bit 15 clear (bit 31 of DST_HEIGHT_WIDTH would disable the fill)."""
    assert not (width & 0x8000 or height & 0x8000)
    w.regs_(((SCALE_3D_CNTL, 0), (DST_OFF_PITCH, off_pitch(offset, pitch_px)), (DP_PIX_WIDTH, pix),
             (DP_MIX, mix), (DP_SRC, 0x00000100), (DP_FRGD_CLR, colour), (DP_WRITE_MASK, 0xFFFFFFFF),
             (CLR_CMP_CNTL, 0), (SC_LEFT_RIGHT, sc_lr), (SC_TOP_BOTTOM, sc_tb), (GUI_TRAJ_CNTL, 3),
             (DST_Y_X, yx(x, y)), (DST_HEIGHT_WIDTH, lr(height, width))))


def clear(w, start, nbytes, colour=0):
    """Fill [start, start + nbytes) with colour, 32 bpp rows of 1 KB (nbytes rounded up to 1 KB)."""
    rows = (nbytes + 1023) // 1024
    fill(w, start, 256, PIX_2D_32, lr(0, 255), tb(0, rows - 1), 0, 0, 256, rows, colour)


# 3D: shaded, untextured, white, no Z, no blending; SCALE_3D_CNTL and DP_* as the Mac OS RAVE driver
# writes them for a Gouraud triangle (macrun geom streams): fcn 3 (shade), dither on, pixel expand.
SCALE_3D_SHADE = 0x002902C5
DST_CNTL_TRAP = 0xE823      # X right, Y down, LAST_PEL, BRES_SIGN, TRAIL_X right, fill left to right,
                            # TRAIL_BRES_SIGN: the driver's value for a top-down trapezoid
DRAW_TRAP = 1 << 15
LOAD_TRAIL = 1 << 31        # LINE_DIS on the 2D side


# The rest of the driver's 3D preamble (macrun geom streams, DrawPrivateNew and RenderStart): source
# sizes 1 and SRC_CNTL 0x1024 (SRC_LINEAR_EN among them). Run 20261216-090050 left them at 0 and every
# trapezoid stalled before its first row (GUI_STAT 0x300001, DST_BRES_LNTH unchanged).
SRC_CNTL_3D = 0x1024
PIX_3D_DRIVER = 0x30030203


DST_X_DIR, DST_Y_DIR, DST_LAST_PEL, DST_BRES_SIGN = 0x1, 0x2, 0x20, 0x800
TRAIL_X_DIR, TRAP_FILL_DIR, TRAIL_BRES_SIGN = 0x2000, 0x4000, 0x8000


def trap_state(w, offset, pitch_px, sc_lr, sc_tb):
    w.regs_(((GUI_TRAJ_CNTL, 0), (DP_PIX_WIDTH, PIX_3D_DRIVER), (SRC_WIDTH1, 1), (SRC_HEIGHT1, 1),
             (SRC_WIDTH2, 1), (SRC_HEIGHT2, 1), (DP_BKGD_CLR, 0), (SRC_OFF_PITCH, 0),
             (DST_OFF_PITCH, off_pitch(offset, pitch_px)),
             (SC_LEFT_RIGHT, sc_lr), (SC_TOP_BOTTOM, sc_tb), (DP_FRGD_CLR, 0xFFFFFFFF),
             (DP_WRITE_MASK, 0xFFFF), (DP_MIX, 0x00070003), (DP_SRC, 0x00000503), (0x300, 0), (0x304, 0),
             (CLR_CMP_CNTL, 0), (SCALE_3D_CNTL, SCALE_3D_SHADE), (TEX_SIZE_PITCH, 0), (SCALE_OFF, 0),
             (Z_CNTL, 0), (SRC_CNTL, SRC_CNTL_3D)))


def trapezoid(w, lead_x, y, trail_x, rows, load_trail=True, cntl=DST_CNTL_TRAP):
    """A trapezoid with both edges vertical (ERR -1, INC 0: the error never reaches 0, so neither edge
    ever steps), in the driver's write order. lead_x, y, trail_x are raw fields (trail_x lands in
    DST_BRES_LNTH 30:16); rows is the length field (bit 15 is DRAW_TRAP, so at most 0x7FFF)."""
    assert 0 < rows < 0x8000
    w.regs_(((SRC_HEIGHT1, 0), (DST_BRES_ERR, 0xFFFFFFFF), (DST_BRES_INC, 0), (DST_BRES_DEC, 0xFFFFFFFE),
             (DST_CNTL, cntl), (DST_Y_X_ALIAS, yx(lead_x, y)),
             (RED_X_INC, 0), (RED_Y_INC, 0), (RED_START, 0x00FF0000),
             (GREEN_X_INC, 0), (GREEN_Y_INC, 0), (GREEN_START, 0x007F8000),
             (BLUE_X_INC, 0), (BLUE_Y_INC, 0), (BLUE_START, 0x003FC000),
             (Z_X_INC, 0), (Z_Y_INC, 0), (Z_START, 0),
             (DST_CNTL, cntl), (TRAIL_BRES_ERR, 0xFFFFFFFF), (TRAIL_BRES_INC, 0), (TRAIL_BRES_DEC, 0xFFFFFFFE),
             (DST_BRES_LNTH, (LOAD_TRAIL if load_trail else 0) | ((trail_x & 0x7FFF) << 16) | DRAW_TRAP | rows)))


# Front-end scaler. [?] Programming taken from 86Box's model (a DST_HEIGHT_WIDTH write with
# SCALE_3D_FCN 1, SRC_3D_SEL clear and DP_SRC's foreground source 5 starts it); the increments go to
# both the VT addresses (0x1F0/0x1F4) and the GT aliases (0x3C0/0x3CC) the Mac OS driver writes, the
# pitch to SCALE_PITCH and S_Y_INC. The source is a big white block and the increments tiny, so every
# destination pixel is white however the hardware reads them, unless it doesn't draw at all: the
# scissor cases' "control" tells.
SCALE_FCN_1 = 0x40
SCALER_SRC = 0x300000
SCALER_SRC_PX = 256                 # 256 x 256 ARGB1555
SCALER_INC = 0x40                   # 1/1024 px in 86Box's 8.12-at-bit-4; 1/64 px if 1.0 were 0x1000


def scaler_source(w):
    fill(w, SCALER_SRC, SCALER_SRC_PX, PIX_2D_16, lr(0, SCALER_SRC_PX - 1), tb(0, SCALER_SRC_PX - 1),
         0, 0, SCALER_SRC_PX, SCALER_SRC_PX, 0x7FFF)


def scaler(w, offset, pitch_px, sc_lr, sc_tb, x, y, width, height):
    assert not (width & 0x8000 or height & 0x8000)
    n = SCALER_SRC_PX
    w.regs_(((DST_OFF_PITCH, off_pitch(offset, pitch_px)), (DP_PIX_WIDTH, PIX_3D_16),
             (SC_LEFT_RIGHT, sc_lr), (SC_TOP_BOTTOM, sc_tb), (DP_WRITE_MASK, 0xFFFFFFFF),
             (DP_MIX, 0x00070007), (DP_SRC, 0x00000500), (CLR_CMP_CNTL, 0), (Z_CNTL, 0),
             (SCALE_3D_CNTL, SCALE_FCN_1), (SCALE_OFF, SCALER_SRC), (SCALE_WIDTH, n), (SCALE_HEIGHT, n),
             (SCALE_PITCH, n), (S_Y_INC, n),
             (SCALE_X_INC, SCALER_INC), (SCALE_Y_INC, SCALER_INC), (RED_X_INC, SCALER_INC),
             (GREEN_X_INC, SCALER_INC), (BLUE_X_INC, SCALER_INC), (RED_START, 0), (BLUE_START, 0),
             (SCALE_VACC, 0), (ALPHA_START, 0x00FF0000),
             (GUI_TRAJ_CNTL, 3), (DST_Y_X, yx(x, y)), (DST_HEIGHT_WIDTH, lr(height, width))))


# ---------------------------------------------------------------- reading what was drawn

def runs16(data, pitch_px, row0):
    """Non-zero 16-bit pixels of rows starting at row0, as [row, first column, last column] runs, plus
    the pixel count and the distinct values (at most 8)."""
    px = struct.unpack(f"<{len(data) // 2}H", data)
    out, count, values = [], 0, set()
    for r in range(len(px) // pitch_px):
        row = px[r * pitch_px:(r + 1) * pitch_px]
        start = None
        for c, v in enumerate(row + (0,)):
            if v and start is None:
                start = c
            elif not v and start is not None:
                out.append([row0 + r, start, c - 1])
                start = None
            if v:
                count += 1
                if len(values) < 8:
                    values.add(v)
    return out, count, sorted(values)


def bbox(runs):
    if not runs:
        return None
    return [min(r[1] for r in runs), min(r[0] for r in runs), max(r[2] for r in runs), max(r[0] for r in runs)]
