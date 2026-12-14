"""Rage 128 GL 2D engine at 24 bpp (destination datatype 5), the rest of the
register-level 2D engine at that depth.

Known from rage128_2d_host.py r128_host_24bpp (runs 20261209-*): solid fills
and colour host data work, pixels are 3 bytes little-endian, and the pitch
registers count 8-byte units at 24 bpp, not 8 pixels.

Run 20261214-135237 (49/64 against MAME's reading; the expected values below
now follow the card, and reproduce every case of that run):
  - the 16-byte pitch rounding applies (pitch bytes = units * 8 & ~15), for
    the destination, the source and DEFAULT_PITCH alike (= MAME);
  - ROPs and the write mask work on the 24-bit pixel; blits (every
    direction, overlaps, source pitch), lines (incl. a mono line pattern)
    match MAME;
  - **colour compare works per byte**: each byte of the pixel is compared
    with the same byte of the compare colour under the same byte of the
    mask, and written (or not) on its own; the high byte is ignored;
  - **colour brushes take 4 bytes a brush pixel** at 24 bpp (the low 3
    used), as at 32 bpp; mono brushes as at every depth, but **the 32-pixel
    mono brushes (32x1, 32x32) count columns from the rectangle's left edge
    rounded down to 8 pixels**, plus BRUSH_Y_X's X: column = x - (left & ~7)
    + origin X, where every other depth uses x + origin X. Rows (and the
    8-wide brushes, where the rounding vanishes) are screen-aligned;
  - **mono expansion from memory is per byte**: every destination byte
    takes one source bit, in order, starting at bit 3 * SRC_X of the row
    (SRC_PITCH & ~15 bytes apart) and running on past its end, and draws
    that byte of the foreground or background colour (or leaves it, for
    leave-alone); ROPs per byte too. LSB first whatever BYTE_PIX_ORDER says;
  - tiled destinations follow the layout measured at 8/16/32 bpp
    (rage128_2d_tile.py) with the pitch register in 8-byte units (every
    case fits); pixels straddle 64-byte tile columns byte by byte.
The engine seems to run 24 bpp as 8 bpp with three bytes a pixel wherever a
source or a compare is involved. Alternative readings are still logged as
"fits" (pitch; colour brushes 3 or 4 bytes a brush pixel).

The surface is 128 pixels (48 units, 384 bytes) by 64 rows at VRAM offset 0,
prefilled with random bytes and read back before drawing (the pitch probe
uses its own pitch; tiling works at 1-2 MiB).

  r128_24_pitch   fills at DEFAULT_PITCH 2, 3, 5, 9, 24, 25 and 27 units
  r128_24_fill    ROPs over the destination, the write mask, colour compare
  r128_24_brush   every mono brush type, 8x8/8x1/1x8 colour brushes, origins,
                  LSB-first mono
  r128_24_blit    blits in all four directions (overlapping where that
                  matters), ROPs with S, separate source pitch and offset,
                  an odd source pitch
  r128_24_line    solid lines in the four quadrants, both majors, DST_LAST_PEL,
                  a ROP, a mono line pattern
  r128_24_mono    mono expansion from memory (FG/BG, leave-alone, LSB first)
  r128_24_tile    a coordinate image blitted into tiled destinations: pitches
                  of 3, 6, 9, 12, 15, 18 and 24 tiles, a base 2 KiB off
"""
import collections
import importlib.util
import os

from pcipoke.testing import test


def _sibling(name):
    path = os.path.join(os.path.dirname(os.path.abspath(__file__)), name + ".py")
    spec = importlib.util.spec_from_file_location(f"pcipoke_dt_{name}", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


R = _sibling("_rage128")

RAGE128_GL = dict(vendor=0x1002, device=0x5245)
DTYPE, BPP = R.DATATYPE_RGB888, 3
UNITS = 48                              # 384 bytes, 128 pixels
PITCH = UNITS * 8
PX = PITCH // BPP
ROWS = 64
PM = 0xFFFFFF
LTR, TTB = R.DST_X_LEFT_TO_RIGHT, R.DST_Y_TOP_TO_BOTTOM


def setup(t):
    if R.init_ok(t):
        R.Rage128(t.rig, t.device).engine_reset()


def mame_pitch(units):
    return (units * 8) & ~15


def state(units=UNITS, offset=0):
    """default_state() for 24 bpp with DEFAULT_PITCH in 8-byte units."""
    card_state = R.Rage128.default_state(None, DTYPE, 8, offset)
    return [(reg, units if reg == R.DEFAULT_PITCH else v) for reg, v in card_state]


def draw(t, card, prefill, writes, units=UNITS, undefined=None):
    """Write prefill at 0 and read it back, run state() and writes, wait and
    flush, read the block back (an rgb888 image note at the rounded pitch)."""
    t.rig.write_block(card.vram, prefill, 4)
    if t.rig.read_block(card.vram, len(prefill), 4) != prefill:
        raise RuntimeError("VRAM didn't hold the prefill")
    with t.rig.batch() as b:
        card.queue_writes(b, state(units) + writes)
    card.finish()
    extra = {"undefined": ",".join(str(v) for v in undefined)} if undefined else {}
    t.stream_note("image", format="rgb888", pitch=mame_pitch(units), **extra)
    return t.rig.read_block(card.vram, len(prefill), 4)


def prefill_for(rng, pitch=PITCH, rows=ROWS):
    return bytes(rng.getrandbits(8) for _ in range(pitch * rows))


def colour(rng):
    return R.random_colour(rng, BPP)


# ------------------------------------------------------------ pitch

PITCH_CASES = [2, 3, 5, 9, 24, 25, 27]


@test(requires=RAGE128_GL, cases=[f"units{u}" for u in PITCH_CASES], seed=1)
def r128_24_pitch(t, case):
    """A PATCOPY fill 7 pixels wide and 6 high at (2, 3) with DEFAULT_PITCH
    = N units. Expected: MAME (N * 8 bytes rounded down to 16). "fits" logs
    which byte pitch reproduces the card: N*8 (no rounding), N*8 & ~15,
    N*24 (8-pixel units), N*24 & ~15."""
    card = R.card_for(t)
    rng = t.rng
    units = int(case[5:])
    x, y, w, h = 2, 3, 7, 6
    block = max(units * 24, 64) * 12
    prefill = prefill_for(rng, block, 1)
    c = colour(rng)
    writes = card.solid_fill(DTYPE, x, y, w, h, c)
    t.rig.write_block(card.vram, prefill, 4)
    if t.rig.read_block(card.vram, len(prefill), 4) != prefill:
        raise RuntimeError("VRAM didn't hold the prefill")
    with t.rig.batch() as b:
        card.queue_writes(b, state(units) + writes)
    card.finish()
    actual = t.rig.read_block(card.vram, len(prefill), 4)
    readings = {"n*8": units * 8, "n*8&~15": (units * 8) & ~15, "n*24": units * 24,
                "n*24&~15": (units * 24) & ~15}
    fits = []
    for name, p in readings.items():
        if p and R.model_fill(bytearray(prefill), 0, p, BPP, x, y, w, h, c) == actual:
            fits.append(name)
    t.result("fits", fits, units=units)
    expected = R.model_fill(bytearray(prefill), 0, mame_pitch(units), BPP, x, y, w, h, c)
    t.check("pixels", expected=bytes(expected), actual=actual, inputs=dict(units=units, colour=c))


# ------------------------------------------------------------ ROPs, mask, compare

FILL_CASES = ["rop5a", "ropa0", "rop0f", "ropfa", "mask", "mask-hi", "cmp-dst-eq", "cmp-dst-ne", "cmp-hi"]


@test(requires=RAGE128_GL, cases=FILL_CASES, seed=1)
def r128_24_fill(t, case):
    """A solid-brush rectangle with: ropNN (ROP of the brush colour and the
    destination: 0x5A P^D, 0xA0 P&D, 0x0F ~P, 0xFA P|D); mask (DP_WRITE_MASK random); mask-hi (only the mask's high
    byte clear, which a 24-bit pixel shouldn't notice); cmp-dst-eq / -ne
    (destination compare against a colour every third pixel of the prefill
    has); cmp-hi (the same with garbage in the compare colour's and the
    mask's high byte). Expected: the card (compare per byte)."""
    card = R.card_for(t)
    rng = t.rng
    x, y, w, h = rng.randrange(1, 40), rng.randrange(1, 20), rng.randrange(20, 60), rng.randrange(10, 30)
    prefill = bytearray(prefill_for(rng))
    key = colour(rng)
    surf = R.Surface(prefill, PITCH, BPP)
    if case.startswith("cmp"):
        for yy in range(ROWS):
            for xx in range(PX):
                if (xx + yy) % 3 == 0:
                    surf.set(xx, yy, key)
        prefill = bytearray(surf.data)
    c = colour(rng)
    rop, mask, cmp = R.ROP_PATCOPY, 0xFFFFFFFF, None
    flags = R.GMC_DEFAULT_FLAGS
    after = []
    if case.startswith("rop"):
        rop = int(case[3:], 16)
    elif case == "mask":
        mask = rng.getrandbits(32)
    elif case == "mask-hi":
        mask = 0x00FFFFFF
    else:
        fn = R.CMP_EQ if case in ("cmp-dst-eq", "cmp-hi") else R.CMP_NE
        cntl = R.CLR_CMP_SRC_DEST | fn << 8
        cmask, cdst = (0xFFFFFFFF, key) if case != "cmp-hi" else (0xA5FFFFFF, key | 0x5A000000)
        cmp = (cntl, cmask, cdst)
        flags &= ~R.GMC_CLR_CMP_CNTL_DIS
        after = [(R.CLR_CMP_CLR_DST, cdst), (R.CLR_CMP_MASK, cmask), (R.CLR_CMP_CNTL, cntl)]
    if mask != 0xFFFFFFFF:
        flags &= ~R.GMC_WR_MSK_DIS
    writes = card.solid_fill(DTYPE, x, y, w, h, c, rop=rop, gmc_flags=flags, after_gmc=after, write_mask=mask)
    actual = draw(t, card, bytes(prefill), writes)
    expected = R.Surface(prefill, PITCH, BPP)
    for yy in range(y, y + h):
        for xx in range(x, x + w):
            d = expected.get(xx, yy)
            v = R.rop3(rop, c & PM, 0, d, 24)
            v = (v & mask) | (d & ~mask)
            if cmp:                             # per byte (run 20261214-135237)
                for i in range(3):
                    sh = 8 * i
                    if not R.compare_pass(cmp[0], cmp[1] >> sh, 0, cmp[2] >> sh, 0, (d >> sh) & 0xFF, 1):
                        v = (v & ~(0xFF << sh)) | (d & (0xFF << sh))
            expected.set(xx, yy, v)
    R.check_pixels(t, expected, actual, dict(rect=(x, y, w, h), colour=c, rop=rop, mask=mask, cmp=cmp),
                   (x, y, x + w - 1, y + h - 1))


# ------------------------------------------------------------ brushes

BRUSH_CASES = ["mono8x8-fgbg", "mono8x8-fgla", "mono8x8-lsb", "mono8x1-fgbg", "mono8x1-fgla", "mono1x8-fgbg",
               "mono32x1-fgbg", "mono32x1-fgla-lsb", "mono32x32-fgbg", "mono32x32-fgla",
               "col8x8", "col8x8-origin", "col8x1", "col1x8"]
BRUSH_CODES = {"mono8x8": (R.BRUSH_8X8_MONO_FG_BG, R.BRUSH_8X8_MONO_FG_LA),
               "mono8x1": (R.BRUSH_8X1_MONO_FG_BG, R.BRUSH_8X1_MONO_FG_LA),
               "mono1x8": (R.BRUSH_1X8_MONO_FG_BG, R.BRUSH_1X8_MONO_FG_LA),
               "mono32x1": (R.BRUSH_32X1_MONO_FG_BG, R.BRUSH_32X1_MONO_FG_LA),
               "mono32x32": (R.BRUSH_32X32_MONO_FG_BG, R.BRUSH_32X32_MONO_FG_LA),
               "col8x8": (R.BRUSH_8X8_COLOR,), "col8x1": (R.BRUSH_8X1_COLOR,), "col1x8": (R.BRUSH_1X8_COLOR,)}


@test(requires=RAGE128_GL, cases=BRUSH_CASES, seed=1)
def r128_24_brush(t, case):
    """A PATCOPY rectangle with a pattern brush: TYPE[-fgla][-lsb][-origin].
    Mono brushes with random data and an origin not a multiple of 8; colour
    brushes with all 64 BRUSH_DATA dwords random. Expected: the card
    (brush_pixel() with colour brushes at 4 bytes a brush pixel, columns
    from the left edge rounded down to 8). "fits" for colour brushes:
    "3 bytes" (packed) or "4 bytes" (a 32-bit pixel per brush pixel, low 3
    bytes used)."""
    card = R.card_for(t)
    rng = t.rng
    parts = case.split("-")
    codes = BRUSH_CODES[parts[0]]
    brush = codes[1] if "fgla" in parts else codes[0]
    lsb = "lsb" in parts
    if parts[0].startswith("col") and "origin" not in parts:
        origin = 0
    else:
        origin = rng.choice([v for v in range(1, 32) if v & 7]) | rng.choice([v for v in range(1, 32) if v & 7]) << 8
    data = [rng.getrandbits(32) for _ in range(64)]
    x, y = rng.randrange(1, 30), rng.randrange(1, 20)
    w, h = rng.randrange(20, 60), rng.randrange(12, 36)
    fg, bg = colour(rng), colour(rng)
    after = [(R.BRUSH_DATA0 + 4 * i, d) for i, d in enumerate(data)]
    after += [(R.DP_BRUSH_BKGD_CLR, bg), (R.BRUSH_Y_X, origin)]
    flags = R.GMC_DEFAULT_FLAGS | (R.GMC_BYTE_PIX_ORDER if lsb else 0)
    prefill = prefill_for(rng)
    writes = card.solid_fill(DTYPE, x, y, w, h, fg, gmc_flags=flags, after_gmc=after, brush=brush)
    actual = draw(t, card, prefill, writes)

    def model(bpp_read):
        # columns counted from the left edge rounded down to 8 (run 20261214-135237)
        s = R.Surface(prefill, PITCH, BPP)
        for yy in range(y, y + h):
            for xx in range(x, x + w):
                c = R.brush_pixel(brush, data, origin, xx - (x & ~7), yy, lsb, fg, bg, bpp_read, rect_left=x)
                if c is not None:
                    s.set(xx, yy, c)
        return s

    expected = model(4)
    if parts[0].startswith("col"):
        fits = [n for n, b in (("3 bytes", 3), ("4 bytes", 4)) if bytes(model(b).data) == actual]
        t.result("fits", fits)
    R.check_pixels(t, expected, actual, dict(brush=brush, origin=origin, lsb=lsb, rect=(x, y, w, h)),
                   (x, y, x + w - 1, y + h - 1))


# ------------------------------------------------------------ blits

BLIT_CASES = ["apart-dir0", "apart-dir1", "apart-dir2", "apart-dir3", "overlap-r5", "overlap-l5", "overlap-d3",
              "overlap-u3", "rop66", "rop88", "srcpitch", "srcpitch-odd"]


def blit(dst, src, dx, dy, sx, sy, w, h, direction, rop, pat):
    xs = 1 if direction & LTR else -1
    ys = 1 if direction & TTB else -1
    for row in range(h):
        for col in range(w):
            x, y, u, v = dx + col * xs, dy + row * ys, sx + col * xs, sy + row * ys
            dst.set(x, y, R.rop3(rop, pat, src.get(u, v), dst.get(x, y), 24))


@test(requires=RAGE128_GL, cases=BLIT_CASES, seed=1)
def r128_24_blit(t, case):
    """Screen-to-screen blits on the 24 bpp surface. apart-dirN: 23x13 from
    (10, 5) to (60, 30) in direction N (bit 0 left to right, bit 1 top to
    bottom; start at the matching corner). overlap-XN: 23x13 moved N pixels
    right/left/down/up, in the direction that doesn't read what it already
    wrote. ropNN: ROP 0x66 / 0x88 with a pattern colour. srcpitch: the source
    through SRC_PITCH_OFFSET at 0x10000 with 30 units (240 bytes, 80 pixels);
    srcpitch-odd: 31 units (248 bytes, MAME: 240). Expected: MAME."""
    card = R.card_for(t)
    rng = t.rng
    w, h = 23, 13
    rop, pat = R.ROP_SRCCOPY, colour(rng)
    prefill = prefill_for(rng)
    sl, st, dl, dt = 10, 5, 60, 30
    direction = LTR | TTB
    kind = case.split("-")
    src_writes, src_surface = [], None
    if kind[0] == "apart":
        direction = int(kind[1][3:])
    elif kind[0] == "overlap":
        n = int(kind[1][1:])
        ox, oy = {"r": (n, 0), "l": (-n, 0), "d": (0, n), "u": (0, -n)}[kind[1][0]]
        dl, dt = sl + ox, st + oy
        direction = (LTR if ox <= 0 else 0) | (TTB if oy <= 0 else 0)
    elif kind[0].startswith("rop"):
        rop = int(kind[0][3:], 16)
    else:
        sunits = 31 if "odd" in kind else 30
        sp = mame_pitch(sunits)
        src_block = bytes(rng.getrandbits(8) for _ in range(sunits * 8 * 32))
        t.rig.write_block(card.vram + 0x10000, src_block, 4)
        if t.rig.read_block(card.vram + 0x10000, len(src_block), 4) != src_block:
            raise RuntimeError("VRAM didn't hold the source")
        src_surface = R.Surface(src_block, sp, BPP)
        src_writes = [(R.SRC_PITCH_OFFSET, sunits << 21 | 0x10000 >> 5)]
        sl, st = 7, 4
        t.result("source pitch", dict(units=sunits, mame_bytes=sp))
    sx = sl if direction & LTR else sl + w - 1
    sy = st if direction & TTB else st + h - 1
    dx = dl if direction & LTR else dl + w - 1
    dy = dt if direction & TTB else dt + h - 1
    flags = R.GMC_DEFAULT_FLAGS | (R.GMC_SRC_PITCH_OFFSET_CNTL if src_writes else 0)
    writes = card.solid_fill(DTYPE, dx, dy, w, h, pat, rop=rop, gmc_flags=flags, after_gmc=src_writes,
                             direction=direction, src=(sx, sy))
    actual = draw(t, card, prefill, writes)
    expected = R.Surface(prefill, PITCH, BPP)
    blit(expected, src_surface or expected, dx, dy, sx, sy, w, h, direction, rop, pat & PM)
    if src_surface is not None and "odd" in kind:
        alt = R.Surface(prefill, PITCH, BPP)
        blit(alt, R.Surface(src_block, 248, BPP), dx, dy, sx, sy, w, h, direction, rop, pat & PM)
        t.result("fits", [n for n, s in (("240", expected), ("248", alt)) if bytes(s.data) == actual])
    R.check_pixels(t, expected, actual, dict(src=(sx, sy), dst=(dx, dy), w=w, h=h, direction=direction, rop=rop),
                   (dl, dt, dl + w - 1, dt + h - 1))


# ------------------------------------------------------------ lines

def walk(x, y, dx, dy, last_pel=False):
    """ATI's set-up (ERR = -major, INC = 2 minor, DEC = -2 major, LNTH =
    major + 1) walked the card's way (rage128_2d_line.py walk_card())."""
    major, minor = max(abs(dx), abs(dy)), min(abs(dx), abs(dy))
    xs, ys, ymaj = (1 if dx >= 0 else -1), (1 if dy >= 0 else -1), abs(dy) > abs(dx)
    e, inc, dec, n = -major, 2 * minor, -2 * major, major + 1
    pts = []
    for _ in range(n):
        pts.append((x, y))
        if ymaj:
            y += ys
        else:
            x += xs
        e += inc
        if e > 0 or e == 0:                 # no BRES_SIGN: a zero error steps
            if ymaj:
                x += xs
            else:
                y += ys
            e += dec
    if last_pel:
        pts.append((x, y))
    regs = (-major, 2 * minor, -2 * major, major + 1, xs, ys, ymaj)
    return pts, regs


LINE_CASES = ["rx-down", "lx-up", "ry-down", "ly-up", "diag", "flat", "lastpel", "rop5a", "pattern"]


@test(requires=RAGE128_GL, cases=LINE_CASES, seed=1)
def r128_24_line(t, case):
    """A line from (64, 32) with ATI's set-up through the direction registers:
    rx-down (X major, right, down), lx-up, ry-down (Y major), ly-up, diag,
    flat, lastpel (DST_LAST_PEL), rop5a (XOR with the brush colour), pattern
    (a 32x1 mono FG/BG line pattern, MSB first, pointer from BRUSH_Y_X 20:16
    = 5, one pattern bit a pixel).
    Expected: MAME (pixels at 3 bytes; the 32-bit line walk as measured)."""
    card = R.card_for(t)
    rng = t.rng
    dx, dy = {"rx-down": (45, 17), "lx-up": (-50, -21), "ry-down": (13, 30), "ly-up": (-9, -28),
              "diag": (25, 25), "flat": (40, 0), "lastpel": (37, 11), "rop5a": (41, -19),
              "pattern": (52, 9)}[case]
    pts, (err, inc, dec, lnth, xs, ys, ymaj) = walk(64, 32, dx, dy, last_pel=case == "lastpel")
    fg, bg = colour(rng), colour(rng)
    rop = 0x5A if case == "rop5a" else R.ROP_PATCOPY
    brush = R.BRUSH_32X1_MONO_FG_BG if case == "pattern" else R.BRUSH_SOLID_COLOR
    pattern = rng.getrandbits(32)
    cntl = R.DST_LAST_PEL if case == "lastpel" else 0
    alias = (R.LINE_X_DIR if xs > 0 else 0) | (R.LINE_Y_DIR if ys > 0 else 0) | (R.LINE_Y_MAJOR if ymaj else 0)
    writes = [(R.DP_GUI_MASTER_CNTL, R.gmc(DTYPE, brush=brush, rop=rop))]
    if brush != R.BRUSH_SOLID_COLOR:
        writes += [(R.BRUSH_DATA0, pattern), (R.DP_BRUSH_BKGD_CLR, bg), (R.BRUSH_Y_X, 5 << 16)]
    writes += [(R.DP_BRUSH_FRGD_CLR, fg), (R.DP_CNTL, cntl | 3), (R.DST_Y_X, 32 << 16 | 64),
               (R.DP_CNTL_XDIR_YDIR_YMAJOR, alias), (R.DST_BRES_ERR, err & 0xFFFFFFFF),
               (R.DST_BRES_INC, inc & 0xFFFFFFFF), (R.DST_BRES_DEC, dec & 0xFFFFFFFF), (R.DST_BRES_LNTH, lnth)]
    prefill = prefill_for(rng)
    actual = draw(t, card, prefill, writes)
    expected = R.Surface(prefill, PITCH, BPP)
    for i, (x, y) in enumerate(pts):
        if not (0 <= x < PX and 0 <= y < ROWS):
            continue
        p = fg
        if brush != R.BRUSH_SOLID_COLOR:
            k = (5 + i) & 31                # MSB first within each byte
            p = fg if (pattern >> ((k & ~7) | (7 - (k & 7)))) & 1 else bg
        expected.set(x, y, R.rop3(rop, p & PM, 0, expected.get(x, y), 24))
    R.check_pixels(t, expected, actual, dict(start=(64, 32), d=(dx, dy), cntl=cntl, rop=rop, brush=brush))


# ------------------------------------------------------------ mono expansion from memory

MONO_CASES = ["fgbg", "fgla", "lsb", "rop66"]


@test(requires=RAGE128_GL, cases=MONO_CASES, seed=1)
def r128_24_mono(t, case):
    """A mono blit from a random bit block at 0x10000 (SRC_PITCH_OFFSET, 16
    bytes a row), DP_SRC_SOURCE memory, to (16, 6): fgbg / fgla (SRC_DATATYPE
    0 / 1), lsb (BYTE_PIX_ORDER: no effect from memory on the card), rop66
    (S xor D). Source X 5, so the first-block defect seen at 8-32 bpp
    (rage128_2d_mono.py) shouldn't show; destination rows start 16-byte
    aligned (x 16 = 48 bytes). Expected: the card (one bit a destination
    byte from bit 3 * SRC_X of row SRC_Y, rows SRC_PITCH & ~15 bytes apart,
    LSB first)."""
    card = R.card_for(t)
    rng = t.rng
    src = bytes(rng.getrandbits(8) for _ in range(16 * 64))
    t.rig.write_block(card.vram + 0x10000, src, 4)
    if t.rig.read_block(card.vram + 0x10000, len(src), 4) != src:
        raise RuntimeError("VRAM didn't hold the source")
    fg, bg = colour(rng), colour(rng)
    sdt = R.SRC_DATATYPE_MONO_FG_LA if case == "fgla" else R.SRC_DATATYPE_MONO_FG_BG
    rop = 0x66 if case == "rop66" else R.ROP_SRCCOPY
    flags = R.GMC_DEFAULT_FLAGS | R.GMC_SRC_PITCH_OFFSET_CNTL | (R.GMC_BYTE_PIX_ORDER if case == "lsb" else 0)
    x, y, w, h, sx, sy = 16, 6, 70, 20, 5, 3
    writes = [(R.DP_GUI_MASTER_CNTL, R.gmc(DTYPE, src_datatype=sdt, rop=rop, flags=flags)),
              (R.SRC_PITCH_OFFSET, 16 << 21 | 0x10000 >> 5), (R.DP_SRC_FRGD_CLR, fg), (R.DP_SRC_BKGD_CLR, bg),
              (R.DP_BRUSH_FRGD_CLR, 0x5A5A5A5A), (R.DP_CNTL, 3), (R.SRC_Y_X, sy << 16 | sx),
              (R.DST_Y_X, y << 16 | x), (R.DST_WIDTH_HEIGHT, w << 16 | h)]
    prefill = prefill_for(rng)
    actual = draw(t, card, prefill, writes)
    expected = bytearray(prefill)
    for row in range(h):
        for j in range(3 * w):                  # one source bit per byte (run 20261214-135237)
            k = (sy + row) * 16 * 8 + 3 * sx + j
            bit = (src[k >> 3] >> (k & 7)) & 1
            if not bit and sdt == R.SRC_DATATYPE_MONO_FG_LA:
                continue
            s = ((fg if bit else bg) >> (8 * (j % 3))) & 0xFF
            o = (y + row) * PITCH + 3 * x + j
            expected[o] = R.rop3(rop, 0x5A, s, expected[o], 8)
    expected = R.Surface(expected, PITCH, BPP)
    R.check_pixels(t, expected, actual, dict(case=case, fg=fg, bg=bg), (x, y, x + w - 1, y + h - 1))


# ------------------------------------------------------------ tiling

def _tz(n):
    return (n & -n).bit_length() - 1 if n else 64


def card_tile_offset(xb, y, pitch, base, unit=8):
    """rage128_2d_tile.py's card_tile_offset() with the pitch register in
    8-byte units (24 bpp)."""
    reg = pitch // unit
    tr = y // 16
    off = 16 * (reg & ~1) * unit * tr + 1024 * (xb // 64) + 64 * (y % 16) + xb % 64
    if (tr + reg) & 1:
        k = 0 if base % 1024 else min(_tz(pitch // 64), _tz(base // 1024))
        mask = 0 if k == 0 else 1 if k < 3 else 5
        off = ((base + off) ^ (mask << 10)) - base
    return off


TILE_CASES = ["p192", "p384", "p576", "p768", "p960", "p1152", "p1536", "p384-b800", "p768-b2000"]


@test(requires=RAGE128_GL, cases=TILE_CASES, seed=1)
def r128_24_tile(t, case):
    """A coordinate image (dword = tag << 24 | its linear byte offset) at 1
    MiB as a linear 24 bpp source, blitted (pitch/3 pixels wide, 64 lines)
    into a tiled destination (DST_PITCH_OFFSET bit 31) at 2 MiB (+ base),
    then the raw block read. The blit moves bytes, so each dword lands
    whole (every pitch here is a multiple of 64). Expected: the card's
    layout from rage128_2d_tile.py with 8-byte pitch units (a guess at 24
    bpp); "xor" logs each tile row's swap as there."""
    card = R.card_for(t)
    parts = case.split("-")
    pitch = int(parts[0][1:])
    base = 0x200000 + (int(parts[1][1:], 16) if len(parts) > 1 else 0)
    lines = 64
    size = pitch * lines
    tag = t.rng.randrange(0x40, 0x100)
    image = b"".join((tag << 24 | o).to_bytes(4, "little") for o in range(0, size, 4))
    src = 0x100000
    t.rig.write_block(card.vram + src, image, 4)
    if t.rig.read_block(card.vram + src, size, 4) != image:
        raise RuntimeError("VRAM didn't hold the source")
    units = pitch // 8
    with t.rig.batch() as b:
        card.queue_writes(b, state() + [
            (R.DP_GUI_MASTER_CNTL, R.gmc(DTYPE, rop=R.ROP_SRCCOPY, flags=R.GMC_DEFAULT_FLAGS | 3)),
            (R.SRC_PITCH_OFFSET, units << 21 | src >> 5),
            (R.DST_PITCH_OFFSET, 1 << 31 | units << 21 | base >> 5),
            (R.DP_CNTL, 3), (R.SRC_Y_X, 0), (R.DST_Y_X, 0),
            (R.DST_WIDTH_HEIGHT, (pitch // 3) << 16 | lines)])
    card.finish()
    raw = t.rig.read_block(card.vram + base, size, 4)
    per = collections.defaultdict(collections.Counter)
    untagged = 0
    for p in range(0, size, 4):
        v = int.from_bytes(raw[p:p + 4], "little")
        if v >> 24 != tag:
            untagged += 1
            continue
        y, xb = divmod(v & 0xFFFFFF, pitch)
        plain = 16 * pitch * (y // 16) + 1024 * (xb // 64) + 64 * (y % 16) + xb % 64
        per[(y // 16, xb // 64)][p ^ plain] += 1
    rows = collections.defaultdict(list)
    for (tr, tc), c in sorted(per.items()):
        x, n = c.most_common(1)[0]
        rows[tr].append(str(x >> 10) if n == sum(c.values()) and not x & 0x3FF else "?")
    t.result("xor", [" ".join(rows[k]) for k in sorted(rows)], untagged=untagged, pitch=pitch, base=base)
    bad = 0
    for y in range(lines):
        for xb in range(0, pitch, 4):
            o = card_tile_offset(xb, y, pitch, base)
            if int.from_bytes(raw[o:o + 4], "little") != tag << 24 | (y * pitch + xb):
                bad += 1
    t.check("untagged dwords", expected=0, actual=untagged)
    t.check("dwords not where the tile layout puts them", expected=0, actual=bad)
