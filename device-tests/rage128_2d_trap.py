"""Rage 128 GL 2D engine, engine probe plan step 1h (reduced): trapezoids.

No shipped driver programs the trapezoid registers: XFree86's r128 trapezoid
fill is compiled out ("Trapezoids don't work"), and none of ATI's NT4
(4.3.3261) and XP (6.13.10.5004) drivers, Mac OS 9's RAVE engine and ATI
Graphics Accelerator 5.6.5, the card's ROM driver or Tiger's kext, GA plugin
and GL bundle write them (the ROM driver only zeroes DST_X_SUB/DST_Y_SUB in its
engine set-up). So this suite only records what the engine does with a few
simple trapezoids, as documentation; the walker matters again later as the
probable rasteriser behind the 3D setup engine.

Everything here is log-only (t.result, nothing to check against): the
registers read back and the pixels drawn go to results.jsonl for analysis.

Run 20261215-091255 (all 34 cases ran; tools/r128_trap_png.py draws the
images and checks them against the reading below, which reproduces all of
them and the registers after, except after the second trapezoid of "two",
whose registers were those of its last row):
  - LEAD_BRES_ERR/INC/DEC are write-only views of DST_BRES_ERR/INC/DEC;
    TRAIL_BRES_* keep 20 bits; DST_X/DST_Y/TRAIL_X are 14.4 registers whose
    _SUB forms keep 18 bits, an integer write setting the fraction to 8.
    LEAD_BRES_LNTH(_SUB) draws and reads 0; DST_BRES_LNTH reads the rows
    drawn. BRES_DST_ERR_DEC loads DST_BRES_DEC's low 20 bits; the other T12
    registers change nothing read here; all four read 0.
  - Edges start at pixel (X_SUB - 8) >> 4 and step before the first row
    while their error is >= 0 (> 0 with BRES_SIGN), adding DEC. Rows: centres
    in [y, y + h) going down, [y - h, y) going up. Each row draws lead to
    trail inclusive (or trail to lead filling right to left), nothing if
    crossed; then each edge adds INC and steps while its error is >= 0 (> 0
    with BRES_SIGN). Only the ratios of ERR/INC/DEC matter.

Programming model, from the register headers and XFree86's disabled
R128SubsequentSolidFillTrap (xf86-video-r128 r128_accel.c, R128_TRAPEZOIDS 0):
  - LEAD_BRES_ERR/INC/DEC 0x1600-0x1608 and TRAIL_BRES_ERR/INC/DEC
    0x160C-0x1614: the two edges' Bresenham terms. TRAIL_X 0x1618 and
    TRAIL_X_SUB 0x1620 (1/16 pixel) the trailing edge's start X; the leading
    edge starts at DST_X/DST_Y, or DST_X_SUB 0x15A4/DST_Y_SUB 0x15A8.
  - LEAD_BRES_LNTH 0x161C / LEAD_BRES_LNTH_SUB 0x1624 (1/16 row): the height;
    XFree86 writes LEAD_BRES_LNTH_SUB last, so it probably starts the draw.
  - DP_CNTL: bit 0 lead edge left to right, bit 1 top to bottom, bit 6
    trail edge left to right, bit 7 fill left to right, bit 8 BRES_SIGN.
  - XFree86's comment: the non-_SUB position registers set the sub-pixel
    part to 0.5 (0x08).
  - Linux's aty128.h also lists a packed set at 0x1780-0x1794
    (BRES_DST_ERR_DEC, TRAIL_BRES_T12_ERR_DEC, TRAIL_BRES_T12_INC, DP_T12_CNTL,
    DST_BRES_T1_LNTH, DST_BRES_T2_LNTH), probably a triangle as two
    trapezoids. Only read back here; the two LNTH registers are never written.

Edges are set up as the mach64's 3D HAL does (atirage notes): per row, add
INC, then step X (DEC added) while the error is positive; an edge going dx
columns over dy rows gets ERR = -dy, INC = |dx|, DEC = -dy, times a scale.
Cases with scale 1 and 16 tell whether the terms are in whole or 1/16
pixels. All other choices (which pixels each edge owns, the zero-error tie,
row count) are what the run is for.

Surfaces are 128x64 pixels, 32 bpp, at VRAM offset 0, prefilled with random
bytes and read back before drawing (see rage128_2d_line.py), with the main
scissor on the surface so a runaway walk stays inside it (if the scissor
applies). Each draw waits for idle with a timeout; a stuck engine is soft
reset before anything touches VRAM, and the rig rebooted if that fails.

  r128_trap_regs  write each trapezoid register (and DST_X/DST_Y) with all
                  ones and two random values, nothing else drawn, and read
                  every trapezoid register back each time: masks, aliases,
                  integer vs _SUB views
  r128_trap_draw  18 small cases: vertical edges through the integer and
                  _SUB registers (whole, half and odd fractions), fill
                  directions, crossed and equal edges,
                  bottom to top, no start write, the lead terms in DST_BRES_*,
                  sloped edges at both scales, 45-degree ties with BRES_SIGN
                  clear and set, and two trapezoids in a row sharing the lead
                  edge. Logs per row the changed columns, the registers after,
                  and GUI_STAT read straight after the start write.
"""
import importlib.util
import os

from pcipoke import AgentError, RigLost
from pcipoke.testing import test


def _sibling(name):
    path = os.path.join(os.path.dirname(os.path.abspath(__file__)), name + ".py")
    spec = importlib.util.spec_from_file_location(f"pcipoke_dt_{name}", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


R = _sibling("_rage128")

RAGE128_GL = dict(vendor=0x1002, device=0x5245)
PITCH_PX = 128
ROWS = 64
BPP = 4
DTYPE = 6                               # argb8888
IDLE_TIMEOUT_US = 100_000

# Trapezoid registers (r128_reg.h, Linux aty128.h)
DST_X_SUB = 0x15A4
DST_Y_SUB = 0x15A8
LEAD_BRES_ERR = 0x1600
LEAD_BRES_INC = 0x1604
LEAD_BRES_DEC = 0x1608
TRAIL_BRES_ERR = 0x160C
TRAIL_BRES_INC = 0x1610
TRAIL_BRES_DEC = 0x1614
TRAIL_X = 0x1618
LEAD_BRES_LNTH = 0x161C
TRAIL_X_SUB = 0x1620
LEAD_BRES_LNTH_SUB = 0x1624
BRES_DST_ERR_DEC = 0x1780
TRAIL_BRES_T12_ERR_DEC = 0x1784
TRAIL_BRES_T12_INC = 0x1788
DP_T12_CNTL = 0x178C
DST_BRES_T1_LNTH = 0x1790               # read only here: probably starts a draw
DST_BRES_T2_LNTH = 0x1794

# DP_CNTL bits (aty128.h)
TRAIL_X_LEFT_TO_RIGHT = 1 << 6
TRAP_FILL_LEFT_TO_RIGHT = 1 << 7

# Read after every write or draw. Reads don't start anything.
SNAPSHOT = {
    "DST_X": R.DST_X, "DST_Y": R.DST_Y, "DST_X_SUB": DST_X_SUB, "DST_Y_SUB": DST_Y_SUB,
    "LEAD_BRES_ERR": LEAD_BRES_ERR, "LEAD_BRES_INC": LEAD_BRES_INC, "LEAD_BRES_DEC": LEAD_BRES_DEC,
    "TRAIL_BRES_ERR": TRAIL_BRES_ERR, "TRAIL_BRES_INC": TRAIL_BRES_INC, "TRAIL_BRES_DEC": TRAIL_BRES_DEC,
    "TRAIL_X": TRAIL_X, "TRAIL_X_SUB": TRAIL_X_SUB,
    "LEAD_BRES_LNTH": LEAD_BRES_LNTH, "LEAD_BRES_LNTH_SUB": LEAD_BRES_LNTH_SUB,
    "DST_BRES_ERR": R.DST_BRES_ERR, "DST_BRES_INC": R.DST_BRES_INC, "DST_BRES_DEC": R.DST_BRES_DEC,
    "DST_BRES_LNTH": R.DST_BRES_LNTH, "DP_CNTL": R.DP_CNTL,
    "BRES_DST_ERR_DEC": BRES_DST_ERR_DEC, "TRAIL_BRES_T12_ERR_DEC": TRAIL_BRES_T12_ERR_DEC,
    "TRAIL_BRES_T12_INC": TRAIL_BRES_T12_INC, "DP_T12_CNTL": DP_T12_CNTL,
    "DST_BRES_T1_LNTH": DST_BRES_T1_LNTH, "DST_BRES_T2_LNTH": DST_BRES_T2_LNTH,
}

# Written one at a time in r128_trap_regs. Not the LNTH registers, which
# (probably) draw.
PLAIN = ("DST_X", "DST_Y", "DST_X_SUB", "DST_Y_SUB", "LEAD_BRES_ERR", "LEAD_BRES_INC", "LEAD_BRES_DEC",
         "TRAIL_BRES_ERR", "TRAIL_BRES_INC", "TRAIL_BRES_DEC", "TRAIL_X", "TRAIL_X_SUB",
         "BRES_DST_ERR_DEC", "TRAIL_BRES_T12_ERR_DEC", "TRAIL_BRES_T12_INC", "DP_T12_CNTL")

# Nothing a stray draw could change: ROP D (0xAA), write mask 0, main scissor
# one pixel at (0, 0).
HARMLESS = [
    (R.DP_GUI_MASTER_CNTL, R.gmc(DTYPE, rop=0xAA, flags=R.GMC_CLR_CMP_CNTL_DIS | R.GMC_AUX_CLIP_DIS
                                | R.GMC_DST_CLIPPING)),
    (R.SC_TOP_LEFT, 0),
    (R.SC_BOTTOM_RIGHT, 0),
    (R.DP_WRITE_MASK, 0),
]


def setup(t):
    if R.init_ok(t):
        R.Rage128(t.rig, t.device).engine_reset()


def _snapshot(card, b):
    return {n: b.read32(card.regs + reg) for n, reg in SNAPSHOT.items()}


def _values(snap):
    return {n: r.value for n, r in snap.items()}


def _idle_or_reset(t, card):
    """Wait for idle. A stuck engine gets a soft reset (registers only, no
    VRAM access before it); if that doesn't clear it, reboot the rig.
    Returns GUI_STAT at the timeout, or None if the engine went idle."""
    try:
        with t.rig.batch() as b:
            card.wait_idle(b, IDLE_TIMEOUT_US)
        return None
    except AgentError as e:
        if e.name != "TIMEOUT":
            raise
        stuck = e.detail
    print(f"      {t.case}: engine still busy (GUI_STAT {stuck:#010x})", end="")
    try:
        card.engine_reset()
        print("; the soft reset cleared it")
        t.result("stuck", stuck, cleared="soft reset")
        return stuck
    except AgentError as e:
        if e.name != "TIMEOUT":
            raise
    print("; the soft reset didn't: rebooting the rig")
    t.result("stuck", stuck, cleared=None)
    t.rig.reboot()
    raise RigLost("rebooted the rig: the engine stayed busy after a trapezoid and a soft reset")


# ------------------------------------------------------------ register readback

@test(requires=RAGE128_GL, cases=list(PLAIN), seed=1)
def r128_trap_regs(t, case):
    """Zero every register in PLAIN, then write all ones and two random values
    to one of them, reading SNAPSHOT after each write (with HARMLESS state,
    waiting for idle in between). Logs the snapshots; the register is left at
    0 and the default 2D state restored."""
    card = R.card_for(t)
    reg = SNAPSHOT[case]
    values = [0xFFFFFFFF, t.rng.getrandbits(32), t.rng.getrandbits(32)]
    zero = [(SNAPSHOT[n], 0) for n in PLAIN]
    snaps = []
    with t.rig.batch() as b:
        card.queue_writes(b, HARMLESS + zero)
        card.wait_idle(b)
        snaps.append(_snapshot(card, b))
        for v in values:
            card.queue_writes(b, [(reg, v)])
            card.wait_idle(b)
            snaps.append(_snapshot(card, b))
    if _idle_or_reset(t, card) is None:
        with t.rig.batch() as b:
            card.queue_writes(b, zero + card.default_state(DTYPE, PITCH_PX, 0))
            card.wait_idle(b)
    t.result("after zeroing", _values(snaps[0]))
    for v, s in zip(values, snaps[1:]):
        t.result(f"after writing {v:#010x}", _values(s), written=v, register=case)


# ------------------------------------------------------------ drawing

class Trap:
    """One trapezoid's register writes.

    x, y: lead start; trail_x: trail start; rows: height (whole pixels, or
    1/16 when sub). Positions in 1/16 pixel when sub=True (written to the
    _SUB registers), else whole pixels (DST_Y_X, TRAIL_X, LEAD_BRES_LNTH).
    lead/trail: (err, inc, dec) as written. cntl: DP_CNTL bits.
    lead_regs: "lead" writes LEAD_BRES_*, "dst" writes DST_BRES_* (and zeroes
    LEAD_BRES_*). start=False leaves out the LNTH write. setup=False writes
    only DP_CNTL (unless cntl is None), the trail terms, TRAIL_X and the
    LNTH: a second trapezoid carrying on from the first one's lead edge, as
    the mach64 HAL draws a triangle's lower half."""

    def __init__(self, x, y, trail_x, rows, lead=(0, 0, -1), trail=(0, 0, -1),
                 cntl=R.DST_X_LEFT_TO_RIGHT | R.DST_Y_TOP_TO_BOTTOM | TRAIL_X_LEFT_TO_RIGHT
                 | TRAP_FILL_LEFT_TO_RIGHT, sub=False, lead_regs="lead", start=True, setup=True):
        self.x, self.y, self.trail_x, self.rows = x, y, trail_x, rows
        self.lead, self.trail, self.cntl = lead, trail, cntl
        self.sub, self.lead_regs, self.start, self.setup = sub, lead_regs, start, setup

    def writes(self):
        """In XFree86's order: DP_CNTL, the lead start, the trail terms and
        start, the lead terms, then the height."""
        w = []
        if self.cntl is not None:
            w.append((R.DP_CNTL, self.cntl))
        if self.setup:
            if self.sub:
                w += [(DST_Y_SUB, self.y), (DST_X_SUB, self.x)]
            else:
                w.append((R.DST_Y_X, (self.y & 0xFFFF) << 16 | (self.x & 0xFFFF)))
        w += [(TRAIL_BRES_ERR, self.trail[0]), (TRAIL_BRES_INC, self.trail[1]), (TRAIL_BRES_DEC, self.trail[2]),
              (TRAIL_X_SUB if self.sub else TRAIL_X, self.trail_x)]
        if self.setup:
            if self.lead_regs == "dst":
                w += [(LEAD_BRES_ERR, 0), (LEAD_BRES_INC, 0), (LEAD_BRES_DEC, 0),
                      (R.DST_BRES_ERR, self.lead[0]), (R.DST_BRES_INC, self.lead[1]), (R.DST_BRES_DEC, self.lead[2])]
            else:
                w += [(LEAD_BRES_ERR, self.lead[0]), (LEAD_BRES_INC, self.lead[1]), (LEAD_BRES_DEC, self.lead[2])]
        if self.start:
            w.append((LEAD_BRES_LNTH_SUB if self.sub else LEAD_BRES_LNTH, self.rows))
        return [(reg, v & 0xFFFFFFFF) for reg, v in w]

    def describe(self):
        return dict(x=self.x, y=self.y, trail_x=self.trail_x, rows=self.rows, sub=self.sub,
                    lead=[v & 0xFFFFFFFF for v in self.lead], trail=[v & 0xFFFFFFFF for v in self.trail],
                    cntl=self.cntl, lead_regs=self.lead_regs, start=self.start, setup=self.setup)


def edge(dx, dy, scale=1):
    """(err, inc, dec) for an edge moving |dx| columns over dy rows, as the
    mach64 HAL sets it up (ERR = -dy, INC = |dx|, DEC = -dy), times scale."""
    return (-dy * scale, abs(dx) * scale, -dy * scale)


DOWN = R.DST_Y_TOP_TO_BOTTOM
LEAD_R = R.DST_X_LEFT_TO_RIGHT
TRAIL_R = TRAIL_X_LEFT_TO_RIGHT
FILL_R = TRAP_FILL_LEFT_TO_RIGHT
SIGN = R.BRES_SIGN
STD = LEAD_R | DOWN | TRAIL_R | FILL_R

# name: [Trap, ...]. Vertical edges (INC 0) isolate which columns each edge
# owns and how many rows a height draws; sloped ones the edge walk.
CASES = {
    "rect-int": [Trap(20, 8, 60, 16)],
    "rect-sub": [Trap(20 << 4, 8 << 4, 60 << 4, 16 << 4, sub=True)],
    "rect-sub-half": [Trap(20 << 4 | 8, 8 << 4 | 8, 60 << 4 | 8, 16 << 4, sub=True)],
    "rect-sub-frac": [Trap(20 << 4 | 3, 8 << 4 | 12, 60 << 4 | 13, 15 << 4 | 6, sub=True)],
    "rect-r2l": [Trap(60, 8, 20, 16, cntl=DOWN)],
    "rect-crossed": [Trap(60, 8, 20, 16)],
    "rect-equal": [Trap(40, 8, 40, 16)],
    "rect-up": [Trap(20, 40, 60, 16, cntl=LEAD_R | TRAIL_R | FILL_R)],
    "no-start": [Trap(20, 8, 60, 16, start=False)],
    "steep-x1": [Trap(20, 8, 90, 16, lead=edge(4, 16))],
    "steep-x16": [Trap(20, 8, 90, 16, lead=edge(4, 16, 16))],
    "steep-dst-bres": [Trap(20, 8, 90, 16, lead=edge(4, 16), lead_regs="dst")],
    "shallow-x1": [Trap(10, 8, 120, 16, lead=edge(48, 16))],
    "shallow-x16": [Trap(10, 8, 120, 16, lead=edge(48, 16, 16))],
    "both-sloped": [Trap(60, 8, 70, 24, lead=edge(12, 24), trail=edge(24, 24), cntl=DOWN | TRAIL_R | FILL_R)],
    "diag": [Trap(20, 8, 90, 16, lead=edge(16, 16))],
    "diag-sign": [Trap(20, 8, 90, 16, lead=edge(16, 16), cntl=STD | SIGN)],
    # a triangle (40,4) (76,16) (52,28) as two trapezoids: the lead edge
    # (40,4)-(52,28) is set up once, the trail edge is rewritten for the
    # lower half and turns left there
    "two": [Trap(40, 4, 40, 12, lead=edge(12, 24), trail=edge(36, 12)),
            Trap(None, None, 76, 12, trail=edge(24, 12), cntl=LEAD_R | DOWN | FILL_R, setup=False)],
}


def _runs(prefill, actual, colour):
    """Changed pixels per row: {y: "x0-x1,x2-x3"}, and how many changed
    pixels aren't the fill colour."""
    rows, odd = {}, 0
    pix = (colour & 0xFFFFFFFF).to_bytes(4, "little")
    pitch = PITCH_PX * BPP
    for y in range(ROWS):
        runs, start = [], None
        for x in range(PITCH_PX + 1):
            o = y * pitch + x * BPP
            changed = x < PITCH_PX and prefill[o:o + BPP] != actual[o:o + BPP]
            if changed and actual[o:o + BPP] != pix:
                odd += 1
            if changed and start is None:
                start = x
            elif not changed and start is not None:
                runs.append(f"{start}-{x - 1}" if x - 1 > start else f"{start}")
                start = None
        if runs:
            rows[y] = ",".join(runs)
    return rows, odd


@test(requires=RAGE128_GL, cases=list(CASES), seed=1)
def r128_trap_draw(t, case):
    """Draw CASES[case] on a prefilled 128x64 surface in a random colour (solid
    brush, PATCOPY, main scissor on the surface). Logs per trapezoid GUI_STAT
    straight after its last write and SNAPSHOT after it finishes, then the
    changed columns per row of the whole image (and the image itself, as a
    recorded picture)."""
    card = R.card_for(t)
    traps = CASES[case]
    pitch = PITCH_PX * BPP
    prefill = bytes(t.rng.getrandbits(8) for _ in range(pitch * ROWS))
    colour = R.random_colour(t.rng, BPP)
    t.rig.write_block(card.vram, prefill, 4)
    back = t.rig.read_block(card.vram, len(prefill), 4)
    if back != prefill:
        raise RuntimeError("VRAM didn't hold the prefill")
    state = card.default_state(DTYPE, PITCH_PX, 0) + [
        (R.DP_GUI_MASTER_CNTL, R.gmc(DTYPE, flags=R.GMC_DEFAULT_FLAGS | R.GMC_DST_CLIPPING)),
        (R.SC_TOP_LEFT, 0),
        (R.SC_BOTTOM_RIGHT, (ROWS - 1) << 16 | (PITCH_PX - 1)),
        (R.DP_BRUSH_FRGD_CLR, colour),
    ] + [(SNAPSHOT[n], 0) for n in PLAIN if n not in ("DP_T12_CNTL",)]
    t.result("traps", [tr.describe() for tr in traps], colour=colour)
    stuck = None
    for k, tr in enumerate(traps):
        with t.rig.batch() as b:
            card.queue_writes(b, (state if k == 0 else []) + tr.writes())
            right_after = b.read32(card.regs + R.GUI_STAT)
        stuck = _idle_or_reset(t, card)
        with t.rig.batch() as b:
            snap = _snapshot(card, b)
        t.result(f"trapezoid {k}", _values(snap), gui_stat_right_after=right_after.value)
        if stuck is not None:
            break
    card.flush_pixel_cache()
    t.stream_note("image", format="argb8888", pitch=pitch)
    actual = t.rig.read_block(card.vram, len(prefill), 4)
    rows, odd = _runs(prefill, actual, colour)
    t.result("rows", {str(y): r for y, r in rows.items()}, not_fill_colour=odd)
    t.save("image.bin", actual)
