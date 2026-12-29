"""Rage 128 GL: how long 2D drawing takes (step 4c).

rage128_3d_time.py has the rates of 640x480 clears, copies and the scaler (r128_time_2d). A desktop draws mostly small things, so this asks what each one costs besides its pixels, and what makes the
big ones slower.

  r128_2dt_size    fills and copies from 1x1 to 64x64: what one more of them takes, in one PAINT_MULTI or BITBLT_MULTI packet
  r128_2dt_align   the same at odd places, and copies whose source and destination are out of step
  r128_2dt_big     640x480 with one thing changed: ROPs, brushes, the write mask, the colour compare, direction, tiling, scissors, the scaler's and the gradient's modes
  r128_2dt_text    characters: SMALL_TEXT and HOSTDATA_BLT
  r128_2dt_line    POLYLINE: what one more line takes
  r128_2dt_state   small fills and copies each with their own packet or register writes, with the cache flushes drivers put in between; osx: a window copy as Mac OS X 10.3 sends it
  r128_2dt_bus     long host data, which goes as fast as the bus lets it: how fast is that here?

Everything is logged and nothing judged, except that something was drawn. tools/rage128_2d_time_report.py RUN makes tables.

What run 20261228-101414 says, in engine clocks (five of its cases failed only because an even number of XORs undoes itself):

  - A fill takes a clock for 16 bytes and about 3 a row more, for up to 64 rows, and at least 11. Characters go by that too, or a little less.
  - A copy takes a clock for 7.5 bytes, 7 a row for up to 64 rows and 20 to start. Those rules are within 20% mostly; a 1x64 copy takes 560 to 620 clocks, more than a 32x32 one at 8 bpp.
  - Reading the destination, for a ROP or for blending, costs a clock for 11 bytes more, for fills and copies alike.
  - Pixels that a scissor hides take as long as those it shows, for copies three quarters as long.
  - Free: mono patterns, the write mask, the colour compare, a solid brush with a copy, dithering. A colour pattern costs 22% at 32 bpp and nothing at 8.
  - Odd places, a source out of step, right to left and bottom to top cost 5 to 10%, up to a quarter for small ones.
  - Level lines take 16 clocks and 2 a pixel, the others about 12 and 3.3.
  - PC_GUI_CTLSTAT costs 70 to 85 clocks after a fill and 25 to 35 after a copy, a little less for a flush (3) than for a purge (0x100). FLUSH_7 costs 10 to 40.
  - Host data goes in at 8 MB/s on the rig, by PIO.

The clock is rage128_3d_time.py's: the raster, with the drawing queued behind a WAIT_UNTIL for a line, in PIO mode 1. What has to fit in the FIFO gets a rectangle in front in sixteen lengths, 1/16 line
apart. "clocks each" are the engine's, at 90 MHz. "give or
take" is what one step of the reading comes to: 2 or 3 clocks for 80 small things, about 15 for 8.
"""
import importlib.util
import os

from pcipoke.testing import test


def _sibling(name):
    path = os.path.join(os.path.dirname(os.path.abspath(__file__)), name + ".py")
    spec = importlib.util.spec_from_file_location(f"pcipoke_dt_{name}", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


C = _sibling("_rage128_cce")
M = C.models_from("rage128_3d_time")
R, P, S = M.R, M.P, M.S
REGISTER_NAMES = M.REGISTER_NAMES       # for tools/compare.py
RAGE128_GL = C.RAGE128_GL

WIDTH, HEIGHT, DEPTH, PHASES = M.WIDTH, M.HEIGHT, M.DEPTH, M.PHASES
TO, FROM = M.COLOUR_AT, M.SOURCE_AT
CLOCK = 89.93                           # MHz
WHOLE = (0, 0, WIDTH - 1, HEIGHT - 1)
DTYPE = {8: 2, 16: 4, 32: 6}
PC_GUI_CTLSTAT, FLUSH_7, SCRATCH_REG0 = 0x1748, 0x171C, 0x15E0
SRC_X_Y, DST_X_Y = 0x1590, 0x1594
TILED = 1 << 31                         # in a pitch and offset
FRONT_DWORDS = 8


def setup(t):
    """Nothing: every case starts from the timer's stop()."""


# ------------------------------------------------------------ jobs

def paint(depth, rects, rop=R.ROP_PATCOPY, brush=R.BRUSH_SOLID_COLOR, colours=(0x12345678,), sc=WHOLE, dst=0):
    """PAINT_MULTI; rects: (x, y, w, h). dst: more bits of its pitch and offset."""
    return C.type3(0x9A, P.header(P.gmc_paint(DTYPE[depth], brush, rop), dst=P.pitch_offset(TO, WIDTH) | dst, sc=sc, brush=colours) + [d for x, y, w, h in rects for d in (P.pair(x, y), P.pair(w, h))])


def copy(depth, rects, rop=R.ROP_SRCCOPY, brush=R.BRUSH_NONE, colours=(), sc=WHOLE, dst=0, src=0, source=FROM):
    """BITBLT_MULTI; rects: (source x, y, x, y, w, h)."""
    return C.type3(0x9B, P.header(P.gmc_copy(DTYPE[depth], brush, rop), src=P.pitch_offset(source, WIDTH) | src, dst=P.pitch_offset(TO, WIDTH) | dst, sc=sc, brush=colours)
                   + [d for sx, sy, x, y, w, h in rects for d in (P.pair(sx, sy), P.pair(x, y), P.pair(w, h))])


def places(n, w, h, dx=0):
    """n places for w x h, in rows across the picture."""
    across = max((WIDTH - 16) // (w + 8), 1)
    down = max((HEIGHT - 16) // (h + 4), 1)
    return [(8 + dx + i % across * (w + 8 & ~7 or 8), 8 + i // across % down * (h + 4)) for i in range(n)]


def front(us, line):
    """The rectangle in front: 32 rows of 64 pixels below the picture, and as many more pixels as take 1/16 line each. us: a whole picture's."""
    return lambda i: paint(32, [(0, HEIGHT, 64, 32 + round(i * line / PHASES / us * WIDTH * HEIGHT / 64))], sc=(0, 0, WIDTH - 1, 799))


def measure(t, make, per, fixed, touched=(8, 8), depth=32, most=None, memory=()):
    """One more of what make(n) draws n of: from a short and a long job, with a rectangle in front. per: dwords each; fixed: the job's others. touched: a pixel that has to change."""
    n = depth // 8
    at = TO + (touched[1] * WIDTH + touched[0]) * n
    old = t.rng.randbytes(8 * n)
    most = min((DEPTH - 2 - FRONT_DWORDS - 2 - fixed) // per, most or 1000)
    few = max(most // 4, 1)
    with M.Timer(t, [(FROM, t.rng.randbytes(0x40000)), (at, old), *memory]) as timer:
        us, _ = timer.each(paint(32, [(0, 0, WIDTH, HEIGHT)]))
        lead = front(us, timer.line_us)
        phases = PHASES if most >= 60 else 2 * PHASES           # two whole lines' worth
        short, long = (timer.fine(lead, make(k), phases) for k in (few, most))
    now = t.rig.read_block(timer.card.vram + at, len(old), 4)
    t.check("something was drawn", True, now != old)
    each = (long - short) * timer.line_us / (most - few)
    t.result("time", {"us each": each, "clocks each": each * CLOCK, "how many": [few, most], "lines": [short, long], "give or take, clocks": timer.line_us / phases / (most - few) * CLOCK})


# ------------------------------------------------------------ small ones

SIZES = [(1, 1), (2, 2), (4, 4), (8, 8), (16, 16), (32, 32), (64, 64), (64, 8), (8, 64), (128, 1), (1, 64)]
SIZE_CASES = [f"{k}-{d}-{w}x{h}" for k in ("fill", "copy") for d in (32, 8) for w, h in SIZES] + [f"{k}-16-{w}x{h}" for k in ("fill", "copy") for w, h in ((8, 8), (32, 32), (128, 1))]


def many(kind, depth, w, h, dx=0, sx=0):
    """(make, dwords each, fixed dwords) for measure()."""
    if kind == "fill":
        return lambda n: paint(depth, [(x, y, w, h) for x, y in places(n, w, h, dx)]), 2, 6
    return lambda n: copy(depth, [(x - dx + sx, y, x, y, w, h) for x, y in places(n, w, h, dx)]), 3, 6


@test(requires=RAGE128_GL, cases=SIZE_CASES, seed=1)
def r128_2dt_size(t, case):
    """The case names what, the depth and the size. All start at a multiple of eight pixels."""
    kind, depth, box = case.split("-")
    w, h = map(int, box.split("x"))
    measure(t, *many(kind, int(depth), w, h), depth=int(depth))
    t.result("pixels", w * h)


ALIGNS = [f"{k}-{d}-{w}x{h}-{a}" for k, d, w, h in (("fill", 32, 16, 16), ("fill", 8, 16, 16), ("copy", 32, 16, 16), ("copy", 8, 16, 16), ("copy", 32, 64, 8), ("copy", 8, 64, 8)) for a in (("d1", "d3") if k == "fill" else ("both1", "s1", "d3", "s3"))]


@test(requires=RAGE128_GL, cases=ALIGNS, seed=1)
def r128_2dt_align(t, case):
    """d, s: the destination or the source that many pixels further right; both: the two."""
    kind, depth, box, how = case.split("-")
    w, h = map(int, box.split("x"))
    n = int(how[-1])
    measure(t, *many(kind, int(depth), w, h, dx=0 if how[0] == "s" else n, sx=0 if how[0] == "d" else n), depth=int(depth))
    t.result("pixels", w * h)


# ------------------------------------------------------------ big ones

def registers(depth, sx, sy, x, y, w, h, cntl, source=FROM, late=()):
    """A copy by register writes: for directions, which the packets choose themselves."""
    gmc = P.gmc_copy(DTYPE[depth]) | 3
    return C.type0(R.DP_GUI_MASTER_CNTL, [gmc]) + C.type0(R.SRC_PITCH_OFFSET, [P.pitch_offset(source, WIDTH), P.pitch_offset(TO, WIDTH)]) + C.type0(R.DP_CNTL, [cntl]) \
        + C.type0(SRC_X_Y, [P.pair(sx, sy), P.pair(x, y), P.pair(w, h)])


def scaler(depth, misc=0x500, tex=0x00800000, step=0x10000, datatype=None, cntl=0):
    """SCALING, 640x480. cntl: SCALE_3D_CNTL's own bits."""
    dtype = DTYPE[depth]
    block = [misc, tex, 0x02180840, {2: 7, 4: 4, 6: 6}[dtype] if datatype is None else datatype, FROM, WIDTH // 8, 0, step, step, 0, P.pair(HEIGHT, WIDTH)]
    return C.type0(S.SCALE_3D_CNTL, [cntl | (misc >> 8 & 3) << 6 | misc & 0x07FF7000]) + C.type3(0x96, P.header(P.gmc_copy(dtype), dst=P.pitch_offset(TO, WIDTH), sc=WHOLE) + block)


def gradient(depth, cntl=0, tex=0):
    """640x480 by the interpolators (rage128_2d_gradient.py)."""
    gmc = P.gmc_copy(DTYPE[depth]) | 2 | S.GMC_3D_FCN_EN
    return C.type0(R.DP_GUI_MASTER_CNTL, [gmc]) + C.type0(R.DST_PITCH_OFFSET, [P.pitch_offset(TO, WIDTH)]) + C.type0(S.SCALE_3D_CNTL, [cntl | 0x80]) + C.type0(S.TEX_CNTL_C, [tex]) \
        + C.type0(0x1A40, [0x4000, 0x1000, 0, 0x2000, 0x3000, 0x400000, 0x1000, 0x4000, 0x200000]) + C.type0(R.DST_Y_X, [0]) + C.type0(R.DST_WIDTH_HEIGHT, [P.pair(WIDTH, HEIGHT)])


BOTH = R.DST_X_LEFT_TO_RIGHT | R.DST_Y_TOP_TO_BOTTOM
FULL, SOURCED = [(0, 0, WIDTH, HEIGHT)], [(0, 0, 0, 0, WIDTH, HEIGHT)]
HALF, OUT = (0, 0, WIDTH // 2 - 1, HEIGHT - 1), (0, HEIGHT, WIDTH - 1, HEIGHT + 9)
MONO_BRUSH, COLOUR_BRUSH = 0, 10
BIG = {}
for _d in (32, 8):
    BIG.update({
        f"fill-{_d}": lambda d=_d: paint(d, FULL), f"fill-{_d}-black": lambda d=_d: paint(d, FULL, rop=0), f"fill-{_d}-invert": lambda d=_d: paint(d, FULL, rop=0x55), f"fill-{_d}-xor": lambda d=_d: paint(d, FULL, rop=0x5A),
        f"fill-{_d}-mono-brush": lambda d=_d: paint(d, FULL, brush=MONO_BRUSH, colours=(0x11223344, 0x55667788, 0x0F1E2D3C, 0x4B5A6978)),
        f"fill-{_d}-colour-brush": lambda d=_d: paint(d, FULL, brush=COLOUR_BRUSH, colours=range(P.brush_dwords(COLOUR_BRUSH, d // 8))),
        f"copy-{_d}": lambda d=_d: copy(d, SOURCED), f"copy-{_d}-xor": lambda d=_d: copy(d, SOURCED, rop=0x66), f"copy-{_d}-s1": lambda d=_d: copy(d, [(1, 0, 0, 0, WIDTH - 1, HEIGHT)]),
        f"copy-{_d}-s3": lambda d=_d: copy(d, [(3, 0, 0, 0, WIDTH - 3, HEIGHT)]),
    })
BIG.update({
    "fill-16": lambda: paint(16, FULL), "copy-16": lambda: copy(16, SOURCED),
    "fill-32-tiled": lambda: paint(32, FULL, dst=TILED), "fill-32-half": lambda: paint(32, FULL, sc=HALF), "fill-32-out": lambda: paint(32, FULL, sc=OUT), "fill-32-rows-of-64": lambda: paint(32, [(x, 0, 64, HEIGHT) for x in range(0, WIDTH, 64)]),
    "copy-32-half": lambda: copy(32, SOURCED, sc=HALF), "copy-32-out": lambda: copy(32, SOURCED, sc=OUT), "copy-32-brush": lambda: copy(32, SOURCED, rop=0xC0, brush=R.BRUSH_SOLID_COLOR, colours=(0x00FFFFFF,)),
    "copy-32-tiled": lambda: copy(32, SOURCED, dst=TILED), "copy-32-from-tiled": lambda: copy(32, SOURCED, src=TILED), "copy-32-both-tiled": lambda: copy(32, SOURCED, src=TILED, dst=TILED),
    "copy-32-near": lambda: copy(32, SOURCED, source=0x200000), "copy-32-2k-on": lambda: copy(32, SOURCED, source=FROM + 0x800), "copy-32-registers": lambda: registers(32, 0, 0, 0, 0, WIDTH, HEIGHT, BOTH),
    "copy-32-left": lambda: registers(32, WIDTH - 1, 0, WIDTH - 1, 0, WIDTH, HEIGHT, R.DST_Y_TOP_TO_BOTTOM), "copy-32-up": lambda: registers(32, 0, HEIGHT - 1, 0, HEIGHT - 1, WIDTH, HEIGHT, R.DST_X_LEFT_TO_RIGHT),
    "copy-32-scroll": lambda: registers(32, 0, 16, 0, 0, WIDTH, HEIGHT - 16, BOTH, source=TO), "copy-32-scroll-down": lambda: registers(32, 0, HEIGHT - 17, 0, HEIGHT - 1, WIDTH, HEIGHT - 16, R.DST_X_LEFT_TO_RIGHT, source=TO),
    "copy-32-compare": lambda: C.type3(0x9C, P.header(P.gmc_copy(6), src=P.pitch_offset(FROM, WIDTH), dst=P.pitch_offset(TO, WIDTH), sc=WHOLE) + [R.CLR_CMP_SRC_SOURCE | R.CMP_NE, 0x12345678, 0, 0, 0, P.pair(WIDTH, HEIGHT)]),
    "mask-32-fill": lambda: C.type0(R.DP_WRITE_MASK, [0x00FFFFFF]) + C.type0(R.DST_Y_X, [0]) + C.type0(R.DST_WIDTH_HEIGHT, [P.pair(WIDTH, HEIGHT)]),
    "scale-32": lambda: scaler(32), "scale-32-filter": lambda: scaler(32, misc=0x100), "scale-32-from-565": lambda: scaler(32, datatype=4), "scale-32-yuv-filter": lambda: scaler(32, misc=0x100, datatype=11),
    "scale-32-blend": lambda: scaler(32, misc=0x00540500, tex=0x00800200, cntl=1 << 30), "scale-32-blend-filter": lambda: scaler(32, misc=0x00540100, tex=0x00800200, cntl=1 << 30),
    "scale-32-half-size": lambda: scaler(32, step=0x20000), "gradient-32": lambda: gradient(32), "gradient-16-dither": lambda: gradient(16, cntl=2, tex=0x100),
})
NOTHING = ("fill-32-out", "copy-32-out")
UNDONE = ("xor", "invert")               # an even number of them leaves things as they were


@test(requires=RAGE128_GL, cases=list(BIG), seed=1)
def r128_2dt_big(t, case):
    """640x480. half, out: a scissor cuts it to its left half, or to nothing. rows-of-64: ten rectangles side by side. s1, s3: the source that many pixels further right. near: the source right behind the
    picture; 2k-on: 2 KB further. left, up: right to left, bottom to top. scroll: 16 rows within the picture, up or down. mask: the write mask without alpha."""
    depth = int(case.split("-")[1])
    n = depth // 8
    rows = [(TO + y * WIDTH * n, M.ROW[:WIDTH * n]) for y in (96, 400)]
    with M.Timer(t, rows + [(FROM, t.rng.randbytes(0x40000))]) as timer:
        if case.startswith("mask"):     # a packet's header would put the mask back
            timer.do(paint(32, [(0, 0, 1, 1)]))
        us, how = timer.each(BIG[case]())
        timer.do(C.type0(R.DP_WRITE_MASK, [0xFFFFFFFF]))
    rates = {} if case in NOTHING else {"Mpixels/s": WIDTH * HEIGHT / us, "MB/s": WIDTH * HEIGHT * n / us, "pixels a clock": WIDTH * HEIGHT / us / CLOCK}
    t.result("time", {"us": us, **rates, **how})
    if case not in NOTHING and not case.endswith(UNDONE) and "tiled" not in case and "scroll" not in case:
        now = t.rig.read_block(timer.card.vram + rows[0][0], 256, 4)
        t.check("the row was drawn", True, now != rows[0][1][:256])


# ------------------------------------------------------------ text, lines

GLYPHS = [(6, 9), (8, 16), (16, 16), (32, 32)]


@test(requires=RAGE128_GL, cases=[f"{k}-{d}-{w}x{h}" for k, d in (("text", 32), ("text", 8), ("host", 32), ("opaque", 32), ("opaque", 8)) for w, h in GLYPHS], seed=1)
def r128_2dt_text(t, case):
    """text: SMALL_TEXT, transparent. host, opaque: HOSTDATA_BLT with a bit a pixel, transparent or with a background. Half the bits are set."""
    kind, depth, box = case.split("-")
    w, h = map(int, box.split("x"))
    size = (w * h + 31) // 32
    bits = [0xAAAA5555] * size
    dtype = DTYPE[int(depth)]
    if kind == "text":
        def make(n):
            return C.type3(0x93, P.header(P.gmc_host(dtype, mono="transparent"), dst=P.pitch_offset(TO, WIDTH), sc=WHOLE) + [0x12345678, P.pair(8 + h, 8)] + [d for i in range(n) for d in [h << 24 | w << 16 | h << 8 | (w if i else 0)] + bits])
        per, fixed = size + 1, 7
    else:
        def make(n):
            return C.type3(0x94, P.header(P.gmc_host(dtype, mono="opaque" if kind == "opaque" else "transparent"), dst=P.pitch_offset(TO, WIDTH), sc=WHOLE) + [0x12345678, 0x9ABCDEF0]
                           + [d for x, y in places(n, w, h) for d in P.bitmap(x, y, w, h, bits)])
        per, fixed = size + 3, 7
    measure(t, make, per, fixed, depth=int(depth))
    t.result("pixels", w * h)


LINES = {"level": (1, 0), "upright": (0, 1), "slanted": (1, 1), "steep": (1, 3)}


@test(requires=RAGE128_GL, cases=[f"{s}-{n}" for s in LINES for n in (4, 16, 64)] + ["level-64-dashed", "slanted-64-dashed", "slanted-64-8bpp"], seed=1)
def r128_2dt_line(t, case):
    """The direction and the length in pixels. One POLYLINE there and back again. dashed: with a mono pattern."""
    shape, length, *more = case.split("-")
    far, depth = int(length), 8 if "8bpp" in more else 32
    dx, dy = LINES[shape]
    dx, dy = dx * far // max(dx, dy), dy * far // max(dx, dy)
    brush, colours = (1, [0x12345678, 0x0F0F3355, 0x12345678]) if "dashed" in more else (R.BRUSH_SOLID_COLOR, [0x12345678])
    colours = [0x12345678, 0x0F0F3355, 0x33CC55AA] if "dashed" in more else colours

    def make(n):
        points = [P.pair(8, 8), P.pair(8 + dy, 8 + dx)]
        return C.type3(0x95, P.header(P.gmc_paint(DTYPE[depth], brush), dst=P.pitch_offset(TO, WIDTH), sc=WHOLE, brush=colours) + [points[i & 1] for i in range(n + 1)])
    measure(t, make, 1, 7 + len(colours), depth=depth)
    t.result("pixels", far)


# ------------------------------------------------------------ what's in between

def own(kind, x, y):
    """A 16x16 fill or copy in a packet of its own, with everything in its header."""
    return paint(32, [(x, y, 16, 16)]) if kind == "fill" else copy(32, [(x, y, x, y, 16, 16)])


def bare(kind, x, y):
    """The least: a packet with DP_GUI_MASTER_CNTL and what it needs, or for registers only the place and size."""
    if kind == "fill":
        return C.type3(0x9A, P.header(P.gmc_paint(6), brush=[0x12345678]) + [P.pair(x, y), P.pair(16, 16)])
    return C.type3(0x9B, P.header(P.gmc_copy(6), src=P.pitch_offset(FROM, WIDTH)) + [P.pair(x, y), P.pair(x, y), P.pair(16, 16)])


def osx(x, y, w=16, h=16):
    """A window copy as Mac OS X 10.3's driver sends it, from MAME's log: the 3D context's copies, the copy, a flush, a wait and the fence."""
    dst = P.pitch_offset(TO, WIDTH)
    return C.type0(S.DP_GUI_MASTER_CNTL_C, [0x52CC36FB]) + C.type0(R.SRC_PITCH_OFFSET, [P.pitch_offset(FROM, WIDTH), dst]) + C.type0(S.SC_TOP_LEFT_C, [P.pair(0, 0), P.pair(HEIGHT - 1, WIDTH - 1)]) \
        + C.type0(SRC_X_Y, [P.pair(x, y), P.pair(x, y), P.pair(w, h)]) + C.type0(S.DST_PITCH_OFFSET_C, [dst]) + C.type0(PC_GUI_CTLSTAT, [3]) + C.type0(FLUSH_7, [0]) + C.type0(SCRATCH_REG0, [1])


AFTER = {"": [], "scratch": C.type0(SCRATCH_REG0, [1]), "flush": C.type0(PC_GUI_CTLSTAT, [3]), "purge": C.type0(PC_GUI_CTLSTAT, [0x100]), "wait": C.type0(FLUSH_7, [0]), "flush-wait": C.type0(PC_GUI_CTLSTAT, [3]) + C.type0(FLUSH_7, [0]),
         "purge-wait": C.type0(PC_GUI_CTLSTAT, [0x100]) + C.type0(FLUSH_7, [0]), "scissor": C.type0(R.SC_TOP_LEFT, [0]), "colour": C.type0(R.DP_BRUSH_FRGD_CLR, [0x12345678])}
STATES = [f"{k}-own" for k in ("fill", "copy")] + [f"{k}-bare" for k in ("fill", "copy")] + [f"{k}-bare-{a}" for k in ("fill", "copy") for a in AFTER if a] + ["fill-registers", "copy-registers", "in-turn", "osx"]


@test(requires=RAGE128_GL, cases=STATES, seed=1)
def r128_2dt_state(t, case):
    """16x16 each. own: a packet for each, with pitches, offsets and scissors in its header; bare: without most of that; and what comes after it (flush: PC_GUI_CTLSTAT 3; purge: 0x100; wait: FLUSH_7). registers:
    only the place and size, by type 0 packets. in-turn: a fill, then a copy."""
    kind, *more = case.split("-", 2)
    how = more[0] if more else ""
    after = AFTER.get(more[1] if len(more) > 1 else "", [])
    base = []
    if case == "osx":
        one = osx
    elif how == "own":
        one = lambda x, y: own(kind, x, y)              # noqa: E731
    elif case == "in-turn":
        one = lambda x, y: own("fill" if x // 24 & 1 else "copy", x, y)         # noqa: E731
    elif how == "registers":
        base = own(kind, 8, 8)
        one = (lambda x, y: C.type0(DST_X_Y, [P.pair(x, y), P.pair(16, 16)])) if kind == "fill" else (lambda x, y: C.type0(SRC_X_Y, [P.pair(x, y), P.pair(x, y), P.pair(16, 16)]))
    else:
        one = lambda x, y: bare(kind, x, y) + after     # noqa: E731
    per = max(len(one(8, 8)), len(one(32, 8)))
    measure(t, lambda n: base + [d for x, y in places(n, 16, 16) for d in one(x, y)], per, len(base))


@test(requires=RAGE128_GL, cases=["colour-32", "colour-8", "mono-32", "mono-8"], seed=1)
def r128_2dt_bus(t, case):
    """HOSTDATA_BLT of 64 rows of 64 pixels in colour, or 256 rows of 256 with a bit a pixel: the time, and what that makes for a dword."""
    kind, depth = case.split("-")
    bpp = int(depth)
    w = h = 64 if kind == "colour" else 256
    size = w * h * (bpp if kind == "colour" else 1) // 32
    job = C.type3(0x94, P.header(P.gmc_host(DTYPE[bpp], mono=None if kind == "colour" else "opaque"), dst=P.pitch_offset(TO, WIDTH), sc=WHOLE) + [0x12345678, 0x9ABCDEF0] + P.bitmap(8, 8, w, h, [0xAAAA5555] * size))
    with M.Timer(t) as timer:
        us, how = timer.each(job)
    t.result("time", {"us": us, "us a dword": us / size, "MB/s": 4 * size / us, "Mpixels/s": w * h / us, **how})
