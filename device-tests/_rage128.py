"""Rage 128 GL helpers shared by the device tests: register names, GUI engine
bring-up (soft reset, default state), FIFO/idle waits, pixel cache flushes,
and solid fills through direct register writes.

Not a test file (the runner skips names starting with "_"); tests load it with
their load_sibling("_rage128"), since the runner doesn't put the test directory
on sys.path.

Register names and offsets follow ATI's RAGE 128 VR/GL Register Reference
Manual where it has them and MAME's atirage128 (src/devices/bus/pci/rage128.cpp
on yosemite-slop) and r128_reg.h otherwise. The bring-up sequence is the one
XFree86's r128 driver uses (R128EngineReset, R128EngineInit, R128WaitForIdle).

The command FIFO holds 64 entries (GUI_STAT GUI_FIFOCNT reads 0x40 when empty).
Nothing here relies on what happens when it overflows: every group of writes
to the FIFO'd registers (0x1400 and up) is preceded by a wait for an empty
FIFO and an idle engine, and groups are kept to FIFO_GROUP writes.
"""

# ------------------------------------------------------------ registers

CLOCK_CNTL_INDEX = 0x0008       # PLL_ADDR 5:0, PLL_WR_EN 7, PPLL_DIV_SEL 9:8 (byte 1)
CLOCK_CNTL_DATA = 0x000C
GEN_RESET_CNTL = 0x00F0
PC_NGUI_CTLSTAT = 0x0184

DST_OFFSET = 0x1404
DST_PITCH = 0x1408
DST_X = 0x141C
DST_Y = 0x1420
SC_LEFT = 0x1640
SC_RIGHT = 0x1644
SC_TOP = 0x1648
SC_BOTTOM = 0x164C
DST_PITCH_OFFSET = 0x142C
SRC_PITCH_OFFSET = 0x1428
SRC_Y_X = 0x1434
DST_Y_X = 0x1438
DST_HEIGHT_WIDTH = 0x143C
DP_GUI_MASTER_CNTL = 0x146C
BRUSH_SCALE = 0x1470
BRUSH_Y_X = 0x1474
DP_BRUSH_BKGD_CLR = 0x1478
DP_BRUSH_FRGD_CLR = 0x147C
BRUSH_DATA0 = 0x1480            # BRUSH_DATA0-63 at 0x1480-0x157C
DST_WIDTH_HEIGHT = 0x1598
SRC_OFFSET = 0x15AC
SRC_PITCH = 0x15B0
CLR_CMP_CNTL = 0x15C0
CLR_CMP_CLR_SRC = 0x15C4
CLR_CMP_CLR_DST = 0x15C8
CLR_CMP_MASK = 0x15CC
DP_SRC_FRGD_CLR = 0x15D8
DP_SRC_BKGD_CLR = 0x15DC
DST_BRES_ERR = 0x1628
DST_BRES_INC = 0x162C
DST_BRES_DEC = 0x1630
DST_BRES_LNTH = 0x1634          # writing it draws the line
DST_BRES_LNTH_SUB = 0x1638
AUX_SC_CNTL = 0x1660
DP_CNTL = 0x16C0
DP_DATATYPE = 0x16C4
DP_MIX = 0x16C8
DP_WRITE_MASK = 0x16CC
DP_CNTL_XDIR_YDIR_YMAJOR = 0x16D0   # DP_CNTL bits 0, 1, 2 at 31, 15, 2
DEFAULT_OFFSET = 0x16E0
DEFAULT_PITCH = 0x16E4
DEFAULT_SC_BOTTOM_RIGHT = 0x16E8
SC_TOP_LEFT = 0x16EC
SC_BOTTOM_RIGHT = 0x16F0
SRC_SC_BOTTOM_RIGHT = 0x16F4
SRC_SC_RIGHT = 0x1654
SRC_SC_BOTTOM = 0x165C
GUI_STAT = 0x1740
HOST_DATA0 = 0x17C0             # HOST_DATA0-7 at 0x17C0-0x17DC
HOST_DATA7 = 0x17DC
HOST_DATA_LAST = 0x17E0
SCALE_3D_CNTL = 0x1A00

NAMES = {globals()[n]: n for n in (
    "CLOCK_CNTL_INDEX", "CLOCK_CNTL_DATA", "GEN_RESET_CNTL", "PC_NGUI_CTLSTAT", "DST_OFFSET", "DST_PITCH",
    "DST_X", "DST_Y", "SC_LEFT", "SC_RIGHT", "SC_TOP", "SC_BOTTOM",
    "DST_PITCH_OFFSET", "SRC_PITCH_OFFSET", "SRC_Y_X", "DST_Y_X", "DST_HEIGHT_WIDTH", "DP_GUI_MASTER_CNTL",
    "BRUSH_SCALE", "BRUSH_Y_X", "BRUSH_DATA0",
    "DP_BRUSH_BKGD_CLR", "DP_BRUSH_FRGD_CLR", "DST_WIDTH_HEIGHT", "SRC_OFFSET", "SRC_PITCH",
    "SRC_SC_BOTTOM_RIGHT", "SRC_SC_RIGHT", "SRC_SC_BOTTOM", "CLR_CMP_CNTL", "CLR_CMP_CLR_SRC",
    "CLR_CMP_CLR_DST", "CLR_CMP_MASK", "DP_SRC_FRGD_CLR", "DP_SRC_BKGD_CLR", "DST_BRES_ERR", "DST_BRES_INC",
    "DST_BRES_DEC", "DST_BRES_LNTH", "DST_BRES_LNTH_SUB", "DP_CNTL_XDIR_YDIR_YMAJOR", "AUX_SC_CNTL",
    "DP_CNTL", "DP_DATATYPE", "DP_MIX", "DP_WRITE_MASK", "DEFAULT_OFFSET",
    "DEFAULT_PITCH", "DEFAULT_SC_BOTTOM_RIGHT", "SC_TOP_LEFT", "SC_BOTTOM_RIGHT", "GUI_STAT", "HOST_DATA0",
    "HOST_DATA7", "HOST_DATA_LAST", "SCALE_3D_CNTL")}
NAMES.update({HOST_DATA0 + 4 * i: f"HOST_DATA{i}" for i in range(1, 7)})

# For tools/compare.py: names per (vendor, device) and BAR. BAR2 holds the
# register file twice (apertures 0 and 1, compare.py also tries offset & 0x1fff);
# BAR1 mirrors its first 256 bytes.
REGISTER_NAMES = {(0x1002, 0x5245): {2: NAMES, 1: {k: v for k, v in NAMES.items() if k < 0x100}}}

# For tools/compare.py: bits not compared between the card and a MAME replay,
# because they depend on timing. PC_NGUI_CTLSTAT 31:24 are status bits (BUSY,
# and DIRTY, bit 24, which the card sometimes still shows when the pixel cache
# is read just after a fill, run 20261209-081054); the replay can't reproduce
# when, and MAME echoes the status bits the flush writes back.
COMPARE_IGNORE = {(0x1002, 0x5245): {2: {PC_NGUI_CTLSTAT: 0xFF000000}}}

# PLL registers (through CLOCK_CNTL_INDEX/DATA)
PLL_MCLK_CNTL = 0x0F
PLL_WR_EN = 0x80
MCLK_FORCE_GCP = 1 << 16        # r128_reg.h: force the GUI/CP clock on
MCLK_FORCE_PIPE3D_CP = 1 << 17  # r128_reg.h: force the 3D pipe/CP clock on

# bits
SOFT_RESET_GUI = 1 << 0         # GEN_RESET_CNTL
PC_FLUSH_ALL = 0xFF             # PC_NGUI_CTLSTAT FLUSH_GUI/RI_GUI/FLUSH_NONGUI/RI_NONGUI
PC_BUSY = 1 << 31
GUI_ACTIVE = 1 << 31            # GUI_STAT
GUI_FIFOCNT = 0xFFF
FIFO_EMPTY = 0x40               # free entries in an empty FIFO
FIFO_GROUP = 48                 # most FIFO'd writes queued between waits

DST_X_LEFT_TO_RIGHT = 1 << 0    # DP_CNTL
DST_Y_TOP_TO_BOTTOM = 1 << 1
DST_Y_MAJOR = 1 << 2            # lines
DST_LAST_PEL = 1 << 5           # lines: draw the last pixel
BRES_SIGN = 1 << 8
POLY_LINE = 1 << 15
LINE_X_DIR = 1 << 31            # DP_CNTL_XDIR_YDIR_YMAJOR
LINE_Y_DIR = 1 << 15
LINE_Y_MAJOR = 1 << 2

# DP_GUI_MASTER_CNTL
GMC_SRC_PITCH_OFFSET_CNTL = 1 << 0  # 0: SRC pitch/offset loaded from DEFAULT_*
GMC_DST_PITCH_OFFSET_CNTL = 1 << 1  # 0: DST pitch/offset loaded from DEFAULT_*
GMC_SRC_CLIPPING = 1 << 2           # 0: source scissor from DEFAULT_SC_BOTTOM_RIGHT
GMC_DST_CLIPPING = 1 << 3           # 0: destination scissor from defaults
GMC_CLR_CMP_CNTL_DIS = 1 << 28
GMC_AUX_CLIP_DIS = 1 << 29
GMC_WR_MSK_DIS = 1 << 30
GMC_LD_BRUSH_Y_X = 1 << 31

# brush types (DP_GUI_MASTER_CNTL 7:4 / DP_DATATYPE 11:8); odd mono types leave
# background pixels alone (FG_LA), even ones draw them in DP_BRUSH_BKGD_CLR.
# WxH is width x height: 1x8 is a column (one pixel per row), 8x1 a row
# (rage128_2d_brush.py, run 20261209-090950; the manual doesn't list 2, 3, 11).
BRUSH_8X8_MONO_FG_BG, BRUSH_8X8_MONO_FG_LA = 0, 1
BRUSH_8X1_MONO_FG_BG, BRUSH_8X1_MONO_FG_LA = 2, 3
BRUSH_1X8_MONO_FG_BG, BRUSH_1X8_MONO_FG_LA = 4, 5
BRUSH_32X1_MONO_FG_BG, BRUSH_32X1_MONO_FG_LA = 6, 7
BRUSH_32X32_MONO_FG_BG, BRUSH_32X32_MONO_FG_LA = 8, 9
BRUSH_8X8_COLOR, BRUSH_8X1_COLOR, BRUSH_1X8_COLOR = 10, 11, 12
BRUSH_SOLID_COLOR = 13
BRUSH_14 = 14                   # unassigned; see brush_pixel()
BRUSH_NONE = 15                 # "reserved for the PM4 parser" (manual); as 14 on the card
GMC_BYTE_PIX_ORDER = 1 << 14    # mono data LSB first (DP_DATATYPE bit 30)
SRC_DATATYPE_MONO_FG_BG = 0         # GMC SRC_DATATYPE 13:12 / DP_DATATYPE 17:16
SRC_DATATYPE_MONO_FG_LA = 1         # clear bits leave the pixel alone
SRC_DATATYPE_COLOR = 3
SRC_SOURCE_MEMORY = 2               # DP_SRC_SOURCE
SRC_SOURCE_HOST_DATA = 3
SRC_SOURCE_HOST_DATA_BYTE_ALIGNED = 4   # mono rows start on a fresh byte (MAME)
HOST_BIG_ENDIAN_EN = 1 << 29        # DP_DATATYPE
ROP_PATCOPY = 0xF0
ROP_SRCCOPY = 0xCC

DEFAULT_SC_MAX = 0x1FFF1FFF         # bottom 0x1fff, right 0x1fff
GMC_DEFAULT_FLAGS = GMC_CLR_CMP_CNTL_DIS | GMC_AUX_CLIP_DIS | GMC_WR_MSK_DIS

# CLR_CMP_CNTL: CLR_CMP_FCN_SRC 2:0, CLR_CMP_FCN_DST 10:8, CLR_CMP_SRC 25:24,
# as measured on the card (rage128_2d_fill.py, runs 20261209-084912 and
# -085527). CLR_CMP_SRC chooses the tests, like the Radeon's field: 0 the
# destination function only, 1 the source function only, 2 both, 3 none (every
# pixel drawn). The source function tests the memory source pixel at
# SRC_X/SRC_Y, which a fill reads too even when its ROP doesn't use the source.
# Function codes: 0 draws always, 1 never, 4 where the value equals the
# compare colour, 5 where it differs; 2, 3, 6 and 7 draw always as a source
# function but never as a destination function. Comparisons cover the pixel's
# bits only.
CMP_ALWAYS, CMP_NEVER, CMP_EQ, CMP_NE = 0, 1, 4, 5
CLR_CMP_SRC_DEST, CLR_CMP_SRC_SOURCE, CLR_CMP_SRC_BOTH = 0 << 24, 1 << 24, 2 << 24

# Destination datatypes the 2D engine draws (manual: 7-15 are 3D only;
# 24 bpp (5) pitches are programmed differently and are left for later)
DATATYPES = {
    2: ("8bpp", 1),
    3: ("argb1555", 2),
    4: ("rgb565", 2),
    6: ("argb8888", 4),
}
DATATYPE_BY_NAME = {name: (code, bpp) for code, (name, bpp) in DATATYPES.items()}
# 24 bpp: pitches in units of 8 bytes, not 8 pixels (MAME, after XFree86's
# r128); only rage128_2d_host.py uses it so far
DATATYPE_RGB888 = 5


def gmc(dst_datatype, brush=BRUSH_SOLID_COLOR, src_datatype=SRC_DATATYPE_COLOR, rop=ROP_PATCOPY,
        source=SRC_SOURCE_MEMORY, flags=GMC_DEFAULT_FLAGS):
    """A DP_GUI_MASTER_CNTL value. Defaults: solid colour brush, PATCOPY,
    memory source (unused by PATCOPY; what Mac OS 9 paints with), colour
    compare, aux scissors and write mask switched off, pitch/offset and
    scissors loaded from the DEFAULT_* registers."""
    return ((brush & 0xF) << 4 | (dst_datatype & 0xF) << 8 | (src_datatype & 3) << 12
            | (rop & 0xFF) << 16 | (source & 7) << 24 | flags)


def dp_datatype(dst_datatype, brush=BRUSH_SOLID_COLOR, src_datatype=SRC_DATATYPE_COLOR):
    """DP_DATATYPE with the same fields as gmc(), host data little-endian."""
    return (dst_datatype & 0xF) | (brush & 0xF) << 8 | (src_datatype & 3) << 16


def aperture_swap(value, mode):
    """MAME's aperture_swap(): 1 swaps the bytes of each 16-bit half, 2 reverses
    all four bytes, anything else leaves the value alone."""
    if mode == 1:
        return ((value & 0x00FF00FF) << 8) | ((value >> 8) & 0x00FF00FF)
    if mode == 2:
        return int.from_bytes(value.to_bytes(4, "little"), "big")
    return value


def load_sibling(anchor, name):
    """Import device-tests/<name>.py next to the file anchor (pass __file__)."""
    import importlib.util
    import os
    path = os.path.join(os.path.dirname(os.path.abspath(anchor)), name + ".py")
    spec = importlib.util.spec_from_file_location(f"pcipoke_dt_{name}", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


# ------------------------------------------------------------ the card

from pcipoke import AgentError  # noqa: E402

class Rage128:
    """One Rage 128 card on the rig: register and VRAM access, engine helpers.

    Methods taking b queue onto a pcipoke Batch; the others run at once."""

    def __init__(self, rig, dev):
        self.rig, self.dev = rig, dev
        self.regs = dev.bar(2).start
        self.vram = dev.bar(0).start
        self.vram_size = 16 << 20     # CONFIG_MEMSIZE after the Open Firmware init

    # ---------------------------------------------------- plain access

    def r(self, reg):
        return self.rig.read32(self.regs + reg)

    def w(self, reg, value):
        self.rig.write32(self.regs + reg, value & 0xFFFFFFFF)

    def pll_r(self, index):
        old = self.rig.read8(self.regs + CLOCK_CNTL_INDEX)
        self.rig.write8(self.regs + CLOCK_CNTL_INDEX, index & 0x3F)
        value = self.rig.read32(self.regs + CLOCK_CNTL_DATA)
        self.rig.write8(self.regs + CLOCK_CNTL_INDEX, old)
        return value

    def pll_w(self, index, value):
        old = self.rig.read8(self.regs + CLOCK_CNTL_INDEX)
        self.rig.write8(self.regs + CLOCK_CNTL_INDEX, (index & 0x3F) | PLL_WR_EN)
        self.rig.write32(self.regs + CLOCK_CNTL_DATA, value & 0xFFFFFFFF)
        self.rig.write8(self.regs + CLOCK_CNTL_INDEX, old)

    # ---------------------------------------------------- waits

    def wait_idle(self, b, timeout_us=200_000):
        """Queue a wait for an empty command FIFO and an idle engine."""
        return b.poll(self.regs + GUI_STAT, GUI_ACTIVE | GUI_FIFOCNT, FIFO_EMPTY, timeout_us)

    def wait_fifo_empty(self, b, timeout_us=200_000):
        """Queue a wait for an empty command FIFO, busy or not: during a host
        data transfer the engine stays busy until its data is in, so
        wait_idle() would time out there."""
        return b.poll(self.regs + GUI_STAT, GUI_FIFOCNT, FIFO_EMPTY, timeout_us)

    def queue_writes(self, b, writes):
        """Queue (register, value) writes, waiting for an empty FIFO first and
        after every FIFO_GROUP of them. Ends without a final wait."""
        for i, (reg, value) in enumerate(writes):
            if i % FIFO_GROUP == 0:
                self.wait_idle(b)
            b.write32(self.regs + reg, value & 0xFFFFFFFF)

    def flush_pixel_cache(self, timeout_us=100_000):
        """Flush the pixel cache so the linear aperture sees what the engine
        drew (r128 R128EngineFlush / DRM do_pixcache_flush: read-modify-write
        of PC_NGUI_CTLSTAT, then wait for BUSY to clear)."""
        value = self.r(PC_NGUI_CTLSTAT)
        with self.rig.batch() as b:
            b.write32(self.regs + PC_NGUI_CTLSTAT, (value & ~0xFF) | PC_FLUSH_ALL)
            done = b.poll(self.regs + PC_NGUI_CTLSTAT, PC_BUSY, 0, timeout_us)
        return done.value

    def finish(self):
        """Wait for the engine to finish, then flush the pixel cache."""
        with self.rig.batch() as b:
            stat = self.wait_idle(b)
        self.flush_pixel_cache()
        return stat.value

    # ---------------------------------------------------- bring-up

    def engine_reset(self, idle_timeout_us=100_000):
        """GUI soft reset as XFree86's R128EngineReset does it: flush the pixel
        cache, force the GUI and 3D clocks on (MCLK_CNTL FORCE_GCP and
        FORCE_PIPE3D_CP), pulse GEN_RESET_CNTL SOFT_RESET_GUI with a read-back
        after each write, restore MCLK_CNTL, CLOCK_CNTL_INDEX and
        GEN_RESET_CNTL, then wait for idle (raising AgentError TIMEOUT if the
        engine is still busy). Returns what it saw.

        The pixel cache flush only happens if the engine goes idle first: one
        that is stuck (a host data transfer waiting for data) never finishes a
        flush either (PC_NGUI_CTLSTAT stays 0xA0000000, run 20261209-125506),
        so then it goes straight to the reset. Only non-GUI registers are
        touched before the reset: on that run a VRAM write through the linear
        aperture while the engine waited for host data hung the rig's bus."""
        seen = {}
        try:
            with self.rig.batch() as b:
                seen["gui_stat_before"] = self.wait_idle(b, idle_timeout_us)
            seen["gui_stat_before"] = seen["gui_stat_before"].value
            seen["pc_flush"] = self.flush_pixel_cache()
        except AgentError as e:
            if e.name != "TIMEOUT":
                raise
            seen["gui_stat_before"] = e.detail
            seen["stuck"] = True
        index = self.rig.read8(self.regs + CLOCK_CNTL_INDEX)
        mclk = self.pll_r(PLL_MCLK_CNTL)
        gen = self.r(GEN_RESET_CNTL)
        seen.update(clock_cntl_index=index, mclk_cntl=mclk, gen_reset_cntl=gen)
        self.pll_w(PLL_MCLK_CNTL, mclk | MCLK_FORCE_GCP | MCLK_FORCE_PIPE3D_CP)
        self.w(GEN_RESET_CNTL, gen | SOFT_RESET_GUI)
        seen["gen_in_reset"] = self.r(GEN_RESET_CNTL)
        self.w(GEN_RESET_CNTL, gen & ~SOFT_RESET_GUI)
        seen["gen_out_of_reset"] = self.r(GEN_RESET_CNTL)
        self.pll_w(PLL_MCLK_CNTL, mclk)
        self.rig.write8(self.regs + CLOCK_CNTL_INDEX, index)
        self.w(GEN_RESET_CNTL, gen)
        with self.rig.batch() as b:
            stat = self.wait_idle(b)
            b.write32(self.regs + SCALE_3D_CNTL, 0)
            self.wait_idle(b)
        seen["gui_stat"] = stat.value
        return seen

    def default_state(self, dst_datatype, pitch_px=1024, offset=0):
        """(register, value) writes for a known 2D state, after XFree86's
        R128EngineInit: DEFAULT_OFFSET/PITCH (pitch in units of 8 pixels),
        default and main scissors wide open, aux scissors and colour compare
        off, write mask all ones, left-to-right/top-to-bottom, solid PATCOPY
        GMC for the datatype (which loads the defaults; DST_PITCH written 0
        first, since its bits 18:17 multiply the destination pitch and only a
        DST_PITCH write changes them), Bresenham registers
        zero, brush and source colours white on black."""
        return [
            (DEFAULT_OFFSET, offset),
            (DEFAULT_PITCH, pitch_px // 8),
            (DEFAULT_SC_BOTTOM_RIGHT, DEFAULT_SC_MAX),
            (AUX_SC_CNTL, 0),
            (SC_TOP_LEFT, 0),
            (SC_BOTTOM_RIGHT, DEFAULT_SC_MAX),
            (CLR_CMP_CNTL, 0),
            (CLR_CMP_MASK, 0xFFFFFFFF),
            (DST_PITCH, 0),     # clears bits 18:17 (pitch multiplier), which nothing else touches
            (DP_GUI_MASTER_CNTL, gmc(dst_datatype)),
            (DP_DATATYPE, dp_datatype(dst_datatype)),
            (DST_BRES_ERR, 0),
            (DST_BRES_INC, 0),
            (DST_BRES_DEC, 0),
            (DP_BRUSH_FRGD_CLR, 0xFFFFFFFF),
            (DP_BRUSH_BKGD_CLR, 0),
            (DP_SRC_FRGD_CLR, 0xFFFFFFFF),
            (DP_SRC_BKGD_CLR, 0),
            (DP_WRITE_MASK, 0xFFFFFFFF),
            (DP_CNTL, DST_X_LEFT_TO_RIGHT | DST_Y_TOP_TO_BOTTOM),
        ]

    @staticmethod
    def solid_fill(dst_datatype, x, y, w, h, colour, trigger=DST_WIDTH_HEIGHT, rop=ROP_PATCOPY,
                   gmc_flags=GMC_DEFAULT_FLAGS, after_gmc=(), write_mask=0xFFFFFFFF,
                   direction=DST_X_LEFT_TO_RIGHT | DST_Y_TOP_TO_BOTTOM, src=None, brush=BRUSH_SOLID_COLOR):
        """(register, value) writes for one rectangle with a solid brush, as
        XFree86's R128SubsequentSolidFillRect: GMC (gmc_flags; the default
        loads pitch, offset and scissors from DEFAULT_* and switches compare,
        aux scissors and write mask off), after_gmc (state the GMC would
        otherwise reset, e.g. scissors or colour compare), brush colour, write
        mask, direction (DP_CNTL), SRC_Y_X if src=(x, y) is given (the ROP then
        reads a memory source), DST_Y_X, then the size register that starts it
        (DST_WIDTH_HEIGHT, w << 16 | h, or DST_HEIGHT_WIDTH, h << 16 | w).
        brush selects another brush type (its data and colours go in after_gmc;
        colour is still written to DP_BRUSH_FRGD_CLR)."""
        size = (w << 16 | h) if trigger == DST_WIDTH_HEIGHT else (h << 16 | w)
        writes = [(DP_GUI_MASTER_CNTL, gmc(dst_datatype, brush=brush, rop=rop, flags=gmc_flags))]
        writes += list(after_gmc)
        writes += [
            (DP_BRUSH_FRGD_CLR, colour),
            (DP_WRITE_MASK, write_mask),
            (DP_CNTL, direction),
        ]
        if src is not None:
            writes.append((SRC_Y_X, (src[1] & 0xFFFF) << 16 | (src[0] & 0xFFFF)))
        writes += [
            (DST_Y_X, (y & 0xFFFF) << 16 | (x & 0xFFFF)),
            (trigger, size),
        ]
        return writes


# ------------------------------------------------------------ models

def model_fill(image, base, pitch_bytes, bpp, x, y, w, h, colour):
    """Draw a solid rectangle into image (bytes of VRAM starting at VRAM
    address base), little-endian pixels, the colour's low bpp bytes."""
    pixel = (colour & ((1 << (8 * bpp)) - 1)).to_bytes(bpp, "little")
    row = pixel * w
    for yy in range(y, y + h):
        start = yy * pitch_bytes + x * bpp - base
        if 0 <= start and start + len(row) <= len(image):
            image[start:start + len(row)] = row
    return image


def rop3(rop, p, s, d, bits=32):
    """ROP3 bitwise: bit (P << 2 | S << 1 | D) of the code gives each result bit."""
    r = 0
    for i in range(8):
        if (rop >> i) & 1:
            r |= (p if i & 4 else ~p) & (s if i & 2 else ~s) & (d if i & 1 else ~d)
    return r & ((1 << bits) - 1)


def compare_pass(cntl, mask, clr_src, clr_dst, src, dst, bpp=4):
    """The card's colour compare (see CLR_CMP_CNTL above): whether the pixel
    is written. src is the source pixel, dst the destination pixel."""
    pm = (1 << (8 * bpp)) - 1
    mask &= pm

    def test(fn, value, ref, other):
        if fn == CMP_ALWAYS:
            return True
        if fn == CMP_EQ:
            return (value & mask) == (ref & mask)
        if fn == CMP_NE:
            return (value & mask) != (ref & mask)
        return False if fn == CMP_NEVER else other

    which = (cntl >> 24) & 3
    src_ok = test(cntl & 7, src, clr_src, True)
    dst_ok = test((cntl >> 8) & 7, dst, clr_dst, False)
    return (dst_ok, src_ok, src_ok and dst_ok, True)[which]


def brush_pixel(brush, data, origin, x, y, lsb_first, fg, bg, bpp, rect_left=0):
    """The card's brush (rage128_2d_brush.py, run 20261209-090950): the brush
    colour at screen pixel (x, y), or None where a "leave alone" brush doesn't
    draw. data is BRUSH_DATA0-63 as 64 dwords; origin is BRUSH_Y_X, X in bits
    4:0 and Y in bits 12:8 (bits 20:16 are ignored). Patterns are aligned to
    the screen plus the origin. Mono bits go MSB or LSB first within each
    byte (BYTE_PIX_ORDER), also for the 32-pixel brushes: pixel i of a dword
    is byte i >> 3, bit 7 - (i & 7) MSB first, bit i LSB first. rect_left
    is the rectangle's left edge, which only codes 14 and 15 depend on."""
    bx, by = origin & 0x1F, (origin >> 8) & 0x1F

    def byte_bit(byte, i):
        return (byte >> i) & 1 if lsb_first else (byte >> (7 - i)) & 1

    def dword_bit(d, i):
        return (d >> i) & 1 if lsb_first else (d >> ((i & ~7) | (7 - (i & 7)))) & 1

    def colour(index):
        c = 0
        for i in range(bpp):
            o = index * bpp + i
            c |= ((data[o >> 2] >> ((o & 3) * 8)) & 0xFF) << (8 * i)
        return c

    row8, col8 = (y + by) & 7, (x + bx) & 7
    if brush == BRUSH_SOLID_COLOR:
        return fg
    if brush == BRUSH_8X8_COLOR:
        return colour(row8 * 8 + col8)
    if brush == BRUSH_8X1_COLOR:
        return colour(col8)
    if brush == BRUSH_1X8_COLOR:
        return colour(row8)
    if brush in (BRUSH_14, BRUSH_NONE):
        # Measured at 32 bpp with origin 0 (runs 20261209-090950, -091625):
        # the dword-per-row data for the screen row, ORed with the 8x8 colour
        # pixel in that row counted from the rectangle's left edge, as if two
        # decoders drove the bus at once. How the origin applies is unknown.
        return (data[row8] | colour(row8 * 8 + ((x - rect_left) & 7))) & ((1 << (8 * bpp)) - 1)
    if brush in (BRUSH_8X8_MONO_FG_BG, BRUSH_8X8_MONO_FG_LA):
        bit = byte_bit((data[row8 >> 2] >> ((row8 & 3) * 8)) & 0xFF, col8)
    elif brush in (BRUSH_8X1_MONO_FG_BG, BRUSH_8X1_MONO_FG_LA):
        bit = byte_bit(data[0] & 0xFF, col8)
    elif brush in (BRUSH_1X8_MONO_FG_BG, BRUSH_1X8_MONO_FG_LA):
        bit = byte_bit(data[0] & 0xFF, row8)
    elif brush in (BRUSH_32X1_MONO_FG_BG, BRUSH_32X1_MONO_FG_LA):
        bit = dword_bit(data[0], (x + bx) & 31)
    else:                               # 32x32
        bit = dword_bit(data[(y + by) & 31], (x + bx) & 31)
    if bit:
        return fg
    return None if brush & 1 else bg


class Surface:
    """A bytearray of VRAM rows seen as pixels: little-endian, bpp bytes each."""

    def __init__(self, data, pitch_bytes, bpp):
        self.data, self.pitch, self.bpp = bytearray(data), pitch_bytes, bpp
        self.mask = (1 << (8 * bpp)) - 1

    def get(self, x, y):
        o = y * self.pitch + x * self.bpp
        return int.from_bytes(self.data[o:o + self.bpp], "little")

    def set(self, x, y, value):
        o = y * self.pitch + x * self.bpp
        self.data[o:o + self.bpp] = (value & self.mask).to_bytes(self.bpp, "little")

    def diff_box(self, actual):
        """Differing pixels against actual bytes: (count, left, top, right, bottom)."""
        n, box = 0, None
        for i in range(0, min(len(self.data), len(actual)), self.bpp):
            if self.data[i:i + self.bpp] != actual[i:i + self.bpp]:
                n += 1
                y, x = divmod(i, self.pitch)
                x //= self.bpp
                box = (x, y, x, y) if box is None else (min(box[0], x), min(box[1], y),
                                                        max(box[2], x), max(box[3], y))
        return (n,) + (box or ())


def find_all(data, needle, limit=8):
    """Offsets of non-overlapping copies of needle in data (at most limit)."""
    hits, at = [], data.find(needle)
    while at >= 0 and len(hits) < limit:
        hits.append(at)
        at = data.find(needle, at + len(needle))
    return hits


# ------------------------------------------------------------ test helpers
# For tests drawing on a small surface at VRAM offset 0 (rage128_2d_brush.py):
# t is the test context, card a Rage128.

def init_ok(t):
    init = t.boot.get(t.device.name, {}).get("r128_init") if t.device else None
    return bool(init and init["ok"])


def card_for(t):
    """The Rage128 under test; skips the case unless _boot.py's init checked out."""
    if not init_ok(t):
        t.skip("_boot.py's Rage 128 init didn't run or didn't check out")
    return Rage128(t.rig, t.device)


def random_colour(rng, bpp):
    """A random colour whose pixel bytes aren't all equal."""
    while True:
        c = rng.getrandbits(32)
        b = (c & ((1 << (8 * bpp)) - 1)).to_bytes(bpp, "little")
        if bpp == 1 or len(set(b)) > 1:
            return c


def draw_on_surface(t, card, name, prefill, writes, pitch_px, undefined=None):
    """Write prefill at offset 0, run default_state() for datatype name plus
    writes, wait and flush, then read the prefilled range back (marked as an
    image in a recording). undefined=(x, y, w, h) marks pixels whose result
    isn't defined, which tools/compare.py then leaves out."""
    dtype, bpp = DATATYPE_BY_NAME[name]
    t.rig.write_block(card.vram, prefill, 4)
    with t.rig.batch() as b:
        card.queue_writes(b, card.default_state(dtype, pitch_px, 0) + writes)
    card.finish()
    extra = {"undefined": ",".join(str(v) for v in undefined)} if undefined else {}
    t.stream_note("image", format=name, pitch=pitch_px * bpp, **extra)
    return t.rig.read_block(card.vram, len(prefill), 4)


def pitch_bytes(units, bpp):
    """Bytes per row for a pitch register value (8-pixel units): on the card
    rounded down to a multiple of 16 bytes, for source, destination and
    DEFAULT_PITCH alike (rage128_2d_blit.py, runs 20261209-092320 and -092905:
    3, 5 and 7 units at 8 bpp; 48 and 96 bytes at 16 and 32 bpp are kept)."""
    return (units * 8 * bpp) & ~15


def check_pixels(t, expected, actual, inputs, rect=None):
    """Compare a Surface with the bytes read back; note where they differ."""
    if t.check("pixels", expected=bytes(expected.data), actual=actual, inputs=inputs):
        return True
    n, *box = expected.diff_box(actual)
    where = f", within x {box[0]}-{box[2]}, y {box[1]}-{box[3]}" if box else ""
    t.note(f"{n} pixels differ{where}"
           + (f" (rectangle x {rect[0]}-{rect[2]}, y {rect[1]}-{rect[3]})" if rect else ""))
    return False
