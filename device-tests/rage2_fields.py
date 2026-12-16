"""RAGE II+DVD: how wide the coordinate and scissor fields are, and whether each engine scissors.

Next RAGE II+DVD round, item 1. The VT/3D RAGE guide (RRG-G02700) and the RAGE PRO and Derivatives
guide (PRG-215R3) give X and the horizontal scissors as signed 13-bit, Y and the vertical ones as
signed 15-bit; only the later RAGE LT PRO guide has 14 bits across. The macrun replay already showed
the 3D engine's horizontal scissors are 13 bits on this card and Y is 15-bit signed, its rows wrapping
through VRAM (yosemite-slop atirage/rage2dvd-86box.md). Open, and what 86Box (master ed0ff7fb6) does:

  - the 2D engine's horizontal scissors: 86Box 14 bits on the GT-B (after the LT PRO guide's
    DP_SET_GUI_ENGINE, which opens them with SC_RIGHT 0x1FFF); 13 bits would clip that to -1
  - the front-end scaler: 86Box scissors it at 14 bits and also drops x < 0 and y < 0 whatever the
    scissors say, and masks its DST_HEIGHT to 13 bits (15 everywhere else). Midway TouchMaster II
    writes SC_LEFT_RIGHT 0x1FFF3FFF and draws through the scaler, 86Box's reason for 14 bits
  - 86Box's 3D cuts the scissors to 0..pitch-1, so its 3D never draws before a row's start or past its
    end into the next row; the card's Y already wraps, X is unmeasured
  - TRAIL_X (DST_BRES_LNTH 28:16, loaded when bit 31 is set): 86Box 13-bit signed
  - register readback: 86Box stores DST_Y_X and the scissors as written, unmasked
  - DST_X_Y (0x2E8) and DST_WIDTH_HEIGHT (0x2EC): VT-B registers 86Box gives the GT-B too
  - GUI_STAT's scissor flags: 86Box compares DST_X/DST_Y with the scissors "at all times", but puts the
    flags at bits 8-11 for a byte read of 0x339 and at bits 4-7 for the GT-B's dword read

Everything is log-only (t.result); tools/rage2_fields_report.py RESULTS turns a run into tables and fits
the width models. Tests, cheapest and least risky first:

  rage2_field_readback   write all ones, 0xAAAAAAAA, 0x55555555 to one coordinate/scissor register
                         (DST_BRES_LNTH with bit 31 set and bit 15 clear: no line, no trapezoid), read
                         them all back each time; nothing can draw (write mask 0, ROP D, 3D off)
  rage2_gui_stat_flags   DST_Y_X inside, on and outside a 100..199 square scissor: GUI_STAT as dword,
                         words and bytes. Which bits are the flags, and whether they follow DST at all
                         without a draw
  rage2_scissor_compare  if they do, the widths without drawing: DST and scissor values either side of
                         0x1000/0x2000/0x4000/0x8000 against each other, GUI_STAT after each pair;
                         packed and single registers, DST_Y_X_ALIAS, DST_X_Y
  rage2_scissor_2d/_3d/_scaler
                         a 16 x 16 rectangle at (0, 0) through each engine with one scissor at those
                         values (the others 0..15); the drawn count gives the effective scissor
                         directly. "control" must draw 256 or that engine's set-up is wrong
  rage2_coord_2d/_3d/_scaler
                         where a rectangle lands at X/Y/width/height values past the field widths:
                         wraps, negative coordinates with the scissor at -16 (do they draw before the
                         row start?), X past the pitch, DST_X_Y/DST_WIDTH_HEIGHT (2D)
  rage2_trail_x          3D trapezoids from X 0 to TRAIL_X values past 13 bits, and one with bit 31
                         clear (does TRAIL_X keep the previous trapezoid's value?)

Surfaces: ARGB1555, 64 pixels a row, at 2 MB; rows -20..59 (10 KB) cleared before each draw and read
back after it. The scaler's source is 256 x 256 white at 3 MB. A draw that doesn't go idle gets an
engine reset before anything reads VRAM, then the rig is rebooted if that didn't clear it.
"""
import importlib.util
import os
import zlib

from pcipoke.testing import test


def _sibling(name):
    path = os.path.join(os.path.dirname(os.path.abspath(__file__)), name + ".py")
    spec = importlib.util.spec_from_file_location(f"pcipoke_dt_{name}", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


M = _sibling("_mach64")
lr, tb, yx = M.lr, M.tb, M.yx

SURF = 0x200000
PITCH = 64                      # pixels, 16 bpp
ROW0, NROWS = -20, 80           # the window read back, in rows of SURF
WINDOW = SURF + ROW0 * PITCH * 2
COLOUR = 0x7FFF
SCRATCH = 0x380000              # DST_OFF_PITCH while registers are written that might start something


def setup(t):
    """Engine reset only (no VRAM access): also what the runner reruns after a hang."""
    init = t.boot.get(t.device.name, {}).get("gu_init") if t.device else None
    if init and init["ok"]:
        M.Card(t).engine_reset()


def _harmless(w):
    """Nothing a stray draw could change: 3D off, write mask 0, ROP D, a scratch destination."""
    M.base_state(w)
    w.regs_(((M.DST_OFF_PITCH, M.off_pitch(SCRATCH, PITCH)), (M.DP_PIX_WIDTH, M.PIX_2D_16),
             (M.DP_MIX, 0x00030003), (M.DP_SRC, 0x00000100), (M.DP_WRITE_MASK, 0), (M.GUI_TRAJ_CNTL, 3)))


# ---------------------------------------------------------------- register readback

WRITTEN = {n: getattr(M, n) for n in ("DST_X", "DST_Y", "DST_Y_X", "DST_Y_X_ALIAS", "DST_X_Y", "SC_LEFT",
                                      "SC_RIGHT", "SC_LEFT_RIGHT", "SC_TOP", "SC_BOTTOM", "SC_TOP_BOTTOM",
                                      "DST_BRES_LNTH")}
SNAPSHOT = dict(WRITTEN, **{n: getattr(M, n) for n in ("DST_WIDTH", "DST_HEIGHT", "DST_HEIGHT_WIDTH",
                                                       "DST_X_WIDTH", "DST_WIDTH_HEIGHT", "LEAD_BRES_LNTH",
                                                       "GUI_STAT")})
PATTERNS = (0xFFFFFFFF, 0xAAAAAAAA, 0x55555555)
LNTH_PATTERNS = (0xFFFF7FFF, 0xAAAA2AAA, 0xD5555555)     # bit 31 (no line) set, bit 15 (trapezoid) clear
LNTH_ZERO = 0x80000000


def _snapshot(card, w):
    w.drain()
    return {n: w.b.read(card.regs + off) for n, off in SNAPSHOT.items()}


@test(requires=M.RAGE2DVD, cases=list(WRITTEN))
def rage2_field_readback(t, case):
    """Zero the coordinate and scissor registers (and the one under test), then write each pattern to
    it, reading SNAPSHOT after each write. Logs the snapshots: stored bits, aliases, sign extension."""
    card = M.Card(t)
    card.engine_reset()
    reg = WRITTEN[case]
    patterns = LNTH_PATTERNS if reg == M.DST_BRES_LNTH else PATTERNS

    def build(w):
        _harmless(w)
        zero = [(M.DST_Y_X, 0), (M.SC_LEFT_RIGHT, 0), (M.SC_TOP_BOTTOM, 0), (M.DST_BRES_LNTH, LNTH_ZERO)]
        if reg not in (M.DST_Y_X, M.SC_LEFT_RIGHT, M.SC_TOP_BOTTOM, M.DST_BRES_LNTH):
            zero.append((reg, 0))
        w.regs_(zero)
        snaps = [("zeroed", _snapshot(card, w))]
        for p in patterns:
            w.reg(reg, p)
            snaps.append((f"{p:#010x}", _snapshot(card, w)))
        return snaps

    snaps, stuck = card.run(build)
    if stuck is not None:
        return
    for label, snap in snaps:
        t.result(f"after {label}", {n: r.value for n, r in snap.items()}, written=case,
                 value_written=None if label == "zeroed" else int(label, 16))


# ---------------------------------------------------------------- GUI_STAT's scissor flags

FLAG_SCISSOR = (lr(100, 199), tb(100, 199))
FLAG_POSITIONS = [("inside", 150, 150), ("left", 50, 150), ("right", 250, 150), ("above", 150, 50),
                  ("below", 150, 250), ("above_left", 50, 50), ("below_right", 250, 250),
                  ("on_left", 100, 150), ("on_right", 199, 150), ("on_top", 150, 100), ("on_bottom", 150, 199),
                  ("left_by_1", 99, 150), ("right_by_1", 200, 150), ("above_by_1", 150, 99),
                  ("below_by_1", 150, 200)]


@test(requires=M.RAGE2DVD)
def rage2_gui_stat_flags(t):
    """Scissor 100..199 both ways; DST_Y_X moved to each position (no draw), FIFO drained, GUI_STAT
    read as a dword, both words and all four bytes. Then the same with the engine's DST moved by a
    real 1x1 fill (write mask 0) to the outside positions, in case the flags only update on a draw."""
    card = M.Card(t)
    card.engine_reset()

    def build(w):
        _harmless(w)
        w.regs_(((M.SC_LEFT_RIGHT, FLAG_SCISSOR[0]), (M.SC_TOP_BOTTOM, FLAG_SCISSOR[1])))
        out = []
        for name, x, y in FLAG_POSITIONS:
            w.reg(M.DST_Y_X, yx(x, y))
            w.drain()
            g = card.regs + M.GUI_STAT
            out.append((name, x, y, w.b.read(g, 4), [w.b.read(g + i, 2) for i in (0, 2)],
                        [w.b.read(g + i, 1) for i in range(4)]))
        return out

    rows, stuck = card.run(build)
    if stuck is not None:
        return
    for name, x, y, d, words, bytes_ in rows:
        t.result(f"no draw: {name}", d.value, x=x, y=y, words=[r.value for r in words],
                 bytes=[r.value for r in bytes_])

    # after a draw: a 1x1 fill at each position, nothing written (mask 0, ROP D)
    def build_drawn(w):
        out = []
        for name, x, y in FLAG_POSITIONS[:5]:
            _harmless(w)
            w.regs_(((M.SC_LEFT_RIGHT, FLAG_SCISSOR[0]), (M.SC_TOP_BOTTOM, FLAG_SCISSOR[1]),
                     (M.DST_Y_X, yx(x, y)), (M.DST_HEIGHT_WIDTH, lr(1, 1))))
            w.drain()
            out.append((name, x, y, w.b.read(card.regs + M.GUI_STAT), w.b.read(card.regs + M.DST_Y_X)))
        return out

    rows, stuck = card.run(build_drawn)
    if stuck is not None:
        return
    for name, x, y, d, dst in rows:
        t.result(f"after a 1x1 fill: {name}", d.value, x=x, y=y, dst_y_x_after=dst.value)


# ---------------------------------------------------------------- the comparator sweep

VALS = [0x0000, 0x0001, 0x0FFF, 0x1000, 0x1001, 0x1FFF, 0x2000, 0x2001, 0x3FFF, 0x4000, 0x4001, 0x7FFF,
        0x8000, 0x8001, 0xFFFF]
WIDE = VALS + [0x10000, 0x12000, 0xFFFFFFFF]

# name: (DST register, DST value from v, scissor register, scissor value from s, fixed writes, values)
SWEEPS = {
    "x_right": (M.DST_Y_X, lambda v: yx(v, 16), M.SC_LEFT_RIGHT, lambda s: lr(0, s),
                [(M.SC_TOP_BOTTOM, tb(0, 32))], VALS),
    "x_left": (M.DST_Y_X, lambda v: yx(v, 16), M.SC_LEFT_RIGHT, lambda s: lr(s, 0x0FFF),
               [(M.SC_TOP_BOTTOM, tb(0, 32))], VALS),
    "y_bottom": (M.DST_Y_X, lambda v: yx(16, v), M.SC_TOP_BOTTOM, lambda s: tb(0, s),
                 [(M.SC_LEFT_RIGHT, lr(0, 32))], VALS),
    "y_top": (M.DST_Y_X, lambda v: yx(16, v), M.SC_TOP_BOTTOM, lambda s: tb(s, 0x3FFF),
              [(M.SC_LEFT_RIGHT, lr(0, 32))], VALS),
    "x_right_single": (M.DST_X, lambda v: v, M.SC_RIGHT, lambda s: s,
                       [(M.DST_Y_X, yx(0, 16)), (M.SC_LEFT, 0), (M.SC_TOP_BOTTOM, tb(0, 32))], WIDE),
    "x_left_single": (M.DST_X, lambda v: v, M.SC_LEFT, lambda s: s,
                      [(M.DST_Y_X, yx(0, 16)), (M.SC_RIGHT, 0x0FFF), (M.SC_TOP_BOTTOM, tb(0, 32))], WIDE),
    "y_bottom_single": (M.DST_Y, lambda v: v, M.SC_BOTTOM, lambda s: s,
                        [(M.DST_Y_X, yx(16, 0)), (M.SC_TOP, 0), (M.SC_LEFT_RIGHT, lr(0, 32))], WIDE),
    "y_top_single": (M.DST_Y, lambda v: v, M.SC_TOP, lambda s: s,
                     [(M.DST_Y_X, yx(16, 0)), (M.SC_BOTTOM, 0x3FFF), (M.SC_LEFT_RIGHT, lr(0, 32))], WIDE),
    "x_right_alias": (M.DST_Y_X_ALIAS, lambda v: yx(v, 16), M.SC_LEFT_RIGHT, lambda s: lr(0, s),
                      [(M.SC_TOP_BOTTOM, tb(0, 32))], VALS),
    "x_right_xy": (M.DST_X_Y, lambda v: (16 << 16) | v, M.SC_LEFT_RIGHT, lambda s: lr(0, s),
                   [(M.SC_TOP_BOTTOM, tb(0, 32))], VALS),
}


@test(requires=M.RAGE2DVD, cases=list(SWEEPS))
def rage2_scissor_compare(t, case):
    """For every (DST value, scissor value) pair: write both, drain, read GUI_STAT. No draws. Logs the
    matrix (rows: DST values, columns: scissor values); meaningful only if rage2_gui_stat_flags shows
    the flags following DST without a draw."""
    card = M.Card(t)
    card.engine_reset()
    dst_reg, dst_fn, sc_reg, sc_fn, fixed, values = SWEEPS[case]

    def build(w):
        _harmless(w)
        w.regs_(fixed)
        grid = []
        for v in values:
            row = []
            for s in values:
                w.reg(dst_reg, dst_fn(v))
                w.reg(sc_reg, sc_fn(s))
                w.drain()
                row.append(w.b.read(card.regs + M.GUI_STAT))
            grid.append(row)
        return grid

    grid, stuck = card.run(build)
    if stuck is not None:
        return
    t.result("gui_stat", [[r.value for r in row] for row in grid], values=values,
             dst_register=M.NAMES[dst_reg], sc_register=M.NAMES[sc_reg])


# ---------------------------------------------------------------- drawing

def _draw(t, engine, x, y, width, height, sc_lr, sc_tb, **inputs):
    """Clear the window, draw one rectangle through engine ("2d", "3d" or "scaler"), read the window
    back; log the inputs, the pixels drawn, GUI_STAT straight after the start and the registers after.
    x, y, width, height are raw fields; for 3D the trapezoid runs from lead x to trail x + width."""
    card = M.Card(t)
    card.engine_reset()

    def prep(w):
        M.base_state(w)
        M.clear(w, WINDOW, NROWS * PITCH * 2)
        if engine == "scaler":
            M.scaler_source(w)
        w.drain()

    def draw(w):
        if engine == "2d":
            M.fill(w, SURF, PITCH, M.PIX_2D_16, sc_lr, sc_tb, x, y, width, height, COLOUR)
        elif engine == "3d":
            M.trap_state(w, SURF, PITCH, sc_lr, sc_tb)
            M.trapezoid(w, x, y, x + width, height)
        else:
            M.scaler(w, SURF, PITCH, sc_lr, sc_tb, x, y, width, height)
        return w.b.read(card.regs + M.GUI_STAT)

    t.result("setup", dict(engine=engine, x=x, y=y, width=width, height=height, sc_left_right=sc_lr,
                           sc_top_bottom=sc_tb, surface=SURF, pitch_px=PITCH, row0=ROW0, **inputs))
    _, stuck = card.run(prep)
    if stuck is not None:
        return
    _finish(t, card, card.run(draw))


# The packed registers (DST_Y_X, DST_HEIGHT_WIDTH, the scissor pairs) read 0 on the card (run
# 20261216-090050): read the halves.
AFTER = ("DST_X", "DST_Y", "DST_WIDTH", "DST_HEIGHT", "DST_BRES_LNTH", "DST_BRES_ERR", "TRAIL_BRES_ERR", "GUI_STAT",
         "FIFO_STAT")


def _finish(t, card, ran):
    started, stuck = ran
    if stuck is None:
        t.result("GUI_STAT after the start", started.value)
        stuck = card.settle()
    regs, _ = card.run(lambda w: {n: w.b.read(card.regs + getattr(M, n)) for n in AFTER})
    t.result("registers after", {n: r.value for n, r in regs.items()})
    data = t.rig.read_block(card.ap + WINDOW, NROWS * PITCH * 2, 4)
    runs, count, values = M.runs16(data, PITCH, ROW0)
    t.result("drawn", {"pixels": count, "bbox": M.bbox(runs), "runs": runs[:64], "values": values},
             more_runs=max(0, len(runs) - 64), stuck=stuck)
    t.save("window.zlib", zlib.compress(data, 6))


# Scissor cases: one rectangle at (0, 0) 16 x 16; one scissor varied, the others 0 and 15.
RIGHTS = [0x0007, 0x0FFF, 0x1000, 0x1001, 0x1FFF, 0x2000, 0x2001, 0x3FFF, 0x4000, 0x7FFF, 0x8000, 0xFFFF]
LEFTS = [0x0008, 0x1008, 0x1FF8, 0x2008, 0x3FF8, 0x4008, 0x8008, 0xFFF8]
BOTTOMS = [0x0007, 0x3FFF, 0x4000, 0x4001, 0x7FFF, 0x8000, 0x8001, 0xFFFF]
TOPS = [0x0008, 0x4008, 0x7FF8, 0x8008, 0xFFF8]
SCISSORS = dict(
    [("control", (lr(0, 15), tb(0, 15)))]
    + [(f"right_{v:04x}", (lr(0, v), tb(0, 15))) for v in RIGHTS]
    + [(f"left_{v:04x}", (lr(v, 15), tb(0, 15))) for v in LEFTS]
    + [(f"bottom_{v:04x}", (lr(0, 15), tb(0, v))) for v in BOTTOMS]
    + [(f"top_{v:04x}", (lr(0, 15), tb(v, 15))) for v in TOPS]
    + [("touchmaster", (0x1FFF3FFF, tb(0, 15)))])        # Midway TouchMaster II's SC_LEFT_RIGHT


def _scissor_test(engine):
    def run(t, case):
        sc_lr, sc_tb = SCISSORS[case]
        _draw(t, engine, 0, 0, 16, 16, sc_lr, sc_tb, case=case)
    run.__doc__ = (f"A 16 x 16 rectangle at (0, 0) through the {engine} engine under each scissor case; "
                   "logs what was drawn.")
    test(run, requires=M.RAGE2DVD, cases=list(SCISSORS), name=f"rage2_scissor_{engine}")


# Coordinate cases: (x, y, width, height, SC_LEFT_RIGHT, SC_TOP_BOTTOM), raw fields.
OPEN = (lr(0, 63), tb(0, 15))
COORDS = {
    "x_wrap13": (0x2005, 2, 4, 1) + OPEN,                    # 13 bits: at 5
    "x_wrap14": (0x4005, 2, 4, 1) + OPEN,                    # 13 or 14 bits: at 5
    "x_neg": (0x1FFB, 2, 10, 1) + OPEN,                      # signed 13: -5..4, columns 0..4 drawn
    "x_neg_open": (0x1FFB, 2, 10, 1, lr(0x3FF0, 63), tb(0, 15)),     # SC_LEFT -16: -5..-1 at row 1's end?
    "x_past_pitch": (60, 2, 10, 1, lr(0, 0x0FFF), tb(0, 15)),        # 64..69 into row 3?
    "y_wrap15": (2, 0x8005, 4, 1) + OPEN,                    # 15 bits: row 5
    "y_neg": (2, 0x7FFB, 4, 10) + OPEN,                      # signed 15: rows -5..4, 0..4 drawn
    "y_neg_open": (2, 0x7FFB, 4, 10, lr(0, 63), tb(0x7FF0, 15)),     # SC_TOP -16: rows -5..-1 too?
    "w_2008": (0, 2, 0x2008, 1) + OPEN,                      # 13-bit width (3D: TRAIL_X): 8 columns
    "h_2008": (2, 0, 4, 0x2008, lr(0, 63), tb(0, 40)),       # 13-bit height: 8 rows, else 41 (scissor)
    "h_4008": (2, 0, 4, 0x4008, lr(0, 63), tb(0, 40)),       # 14-bit height: 8 rows, 15-bit: 41
}


def _coord_test(engine):
    cases = list(COORDS) + (["via_x_y"] if engine == "2d" else [])

    def run(t, case):
        if case == "via_x_y":
            _via_x_y(t)
            return
        x, y, w, h, sc_lr, sc_tb = COORDS[case]
        _draw(t, engine, x, y, w, h, sc_lr, sc_tb, case=case)
    run.__doc__ = f"Rectangles through the {engine} engine at coordinates past the field widths."
    test(run, requires=M.RAGE2DVD, cases=cases, name=f"rage2_coord_{engine}")


def _via_x_y(t):
    """A 2D fill started through DST_X_Y (0x2E8, X 15:0 and Y 31:16 in 86Box) and DST_WIDTH_HEIGHT
    (0x2EC, width 15:0, height 31:16): 4 x 2 at (3, 2) if the GT-B has them as 86Box does; 2 x 4 at
    (2, 3) if they're laid out as DST_Y_X/DST_HEIGHT_WIDTH; nothing if they don't exist."""
    card = M.Card(t)
    card.engine_reset()

    def prep(w):
        M.base_state(w)
        M.clear(w, WINDOW, NROWS * PITCH * 2)
        w.drain()

    def draw(w):
        w.regs_(((M.DST_OFF_PITCH, M.off_pitch(SURF, PITCH)), (M.DP_PIX_WIDTH, M.PIX_2D_16),
                 (M.DP_MIX, 0x00070007), (M.DP_SRC, 0x100), (M.DP_FRGD_CLR, COLOUR), (M.DP_WRITE_MASK, 0xFFFFFFFF),
                 (M.SC_LEFT_RIGHT, OPEN[0]), (M.SC_TOP_BOTTOM, OPEN[1]), (M.GUI_TRAJ_CNTL, 3),
                 (M.DST_Y_X, yx(40, 10)), (M.DST_X_Y, (2 << 16) | 3), (M.DST_WIDTH_HEIGHT, (2 << 16) | 4)))
        return w.b.read(card.regs + M.GUI_STAT)

    t.result("setup", dict(engine="2d", case="via_x_y", dst_y_x_before=yx(40, 10), dst_x_y=(2 << 16) | 3,
                           dst_width_height=(2 << 16) | 4, surface=SURF, pitch_px=PITCH, row0=ROW0))
    _, stuck = card.run(prep)
    if stuck is not None:
        return
    _finish(t, card, card.run(draw))


# Registered here so the run goes readback, flags, sweep, scissors, coordinates, then TRAIL_X.
for _engine in ("2d", "3d", "scaler"):
    _scissor_test(_engine)
for _engine in ("2d", "3d", "scaler"):
    _coord_test(_engine)


TRAILS = [0x0010, 0x003F, 0x0FFF, 0x1000, 0x1010, 0x1FF0, 0x2010, 0x3FF0, 0x4010]


@test(requires=M.RAGE2DVD, cases=[f"trail_{v:04x}" for v in TRAILS] + ["keep"])
def rage2_trail_x(t, case):
    """3D trapezoids from lead X 0 to TRAIL_X (DST_BRES_LNTH 30:16 with bit 31 set), rows 2..5,
    scissor 0..63 x 0..15. "keep": rows 2..3 to TRAIL_X 0x10, then rows 6..7 with bit 31 clear and
    0x30 in the field: drawn to 0x10 (kept) or 0x30 (loaded anyway)?"""
    if case != "keep":
        trail = int(case.split("_")[1], 16)
        _draw(t, "3d", 0, 2, trail, 4, *OPEN, case=case, trail_x=trail)
        return
    card = M.Card(t)
    card.engine_reset()

    def prep(w):
        M.base_state(w)
        M.clear(w, WINDOW, NROWS * PITCH * 2)
        w.drain()

    def draw(w):
        M.trap_state(w, SURF, PITCH, *OPEN)
        M.trapezoid(w, 0, 2, 0x10, 2)
        w.drain()
        M.trapezoid(w, 0, 6, 0x30, 2, load_trail=False)
        return w.b.read(card.regs + M.GUI_STAT)

    t.result("setup", dict(engine="3d", case="keep", first=dict(lead=0, y=2, trail=0x10, rows=2),
                           second=dict(lead=0, y=6, trail_field=0x30, rows=2, load_trail=False),
                           surface=SURF, pitch_px=PITCH, row0=ROW0))
    _, stuck = card.run(prep)
    if stuck is not None:
        return
    _finish(t, card, card.run(draw))


