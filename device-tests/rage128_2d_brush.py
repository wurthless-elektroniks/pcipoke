"""Rage 128 GL 2D engine, engine probe plan step 1b: pattern brushes.

PATCOPY rectangles with every brush type on a 64x64-pixel surface at VRAM
offset 0 (pitch 64 pixels), prefilled with random bytes; each case writes the
surface, draws, and reads it all back. Brush data, colours and the origin go
in after the GMC (BRUSH_DATA0-63 at 0x1480, DP_BRUSH_FRGD_CLR/BKGD_CLR,
BRUSH_Y_X); BYTE_PIX_ORDER (GMC bit 14) chooses LSB-first mono data.

Expected values are the card's (_rage128.brush_pixel()), as found in run
20261209-090950; MAME's pattern_pixel() differed for 1x8 (a column on the
card, a row in MAME), MSB-first 32-pixel brushes (MSB first within each byte
on the card), and the codes the manual doesn't assign (2/3 8x1 mono, 11 8x1
colour). Patterns are aligned to screen coordinates plus the BRUSH_Y_X origin:
X in bits 4:0, Y in bits 12:8, as MAME's 2D path reads it; bits 20:16, where
MAME's 3D polygon stipple (after Mac OS 9) takes Y from, are ignored. Origin
cases:
  o0    origin 0
  ox    X only (bits 4:0)
  oy8   Y only, in bits 12:8
  oy16  Y only, in bits 20:16 (MAME's 2D path ignores it)
  oxy8  X and Y (bits 12:8)
The rectangle never starts at (0, 0), so a pattern aligned to the rectangle
instead of the screen shows up even with origin 0.

  r128_brush_mono    8x8, 8x1, 1x8, 32x1 and 32x32 mono, FG/BG and "leave
                     alone", MSB- and LSB-first, at 32 bpp (8x8 also at 8 bpp)
  r128_brush_color   8x8, 8x1 and 1x8 colour brushes in every depth
  r128_brush_other   codes 14 and 15 ("no brush" for the PM4 parser): the same
                     undefined pattern on the card (see brush_pixel())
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


R = _sibling("_rage128")

RAGE128_GL = dict(vendor=0x1002, device=0x5245)
PITCH_PX = 64
ROWS = 64

MONO = {
    "8x8": (R.BRUSH_8X8_MONO_FG_BG, 2),          # (FG_BG type, data dwords); FG_LA is type + 1
    "8x1": (R.BRUSH_8X1_MONO_FG_BG, 1),
    "1x8": (R.BRUSH_1X8_MONO_FG_BG, 1),
    "32x1": (R.BRUSH_32X1_MONO_FG_BG, 1),
    "32x32": (R.BRUSH_32X32_MONO_FG_BG, 32),
}
ORIGINS = ("o0", "ox", "oy8", "oy16", "oxy8")


def setup(t):
    if R.init_ok(t):
        R.Rage128(t.rig, t.device).engine_reset()


def _origin(rng, kind):
    # never a multiple of 8, so the origin shows on 8-pixel brushes too
    x, y = rng.choice([v for v in range(1, 32) if v & 7]), rng.choice([v for v in range(1, 32) if v & 7])
    return {"o0": 0, "ox": x, "oy8": y << 8, "oy16": y << 16, "oxy8": x | y << 8}[kind]


def _brush_case(t, name, brush, data, origin, lsb_first):
    """Draw one brush rectangle and check it against brush_pixel()."""
    card = R.card_for(t)
    rng = t.rng
    dtype, bpp = R.DATATYPE_BY_NAME[name]
    x, y = rng.randrange(1, 24), rng.randrange(1, 24)
    w, h = rng.randrange(9, 40), rng.randrange(9, 40)
    fg, bg = R.random_colour(rng, bpp), R.random_colour(rng, bpp)
    pitch = PITCH_PX * bpp
    prefill = bytes(rng.getrandbits(8) for _ in range(pitch * ROWS))
    after = [(R.BRUSH_DATA0 + 4 * i, d) for i, d in enumerate(data)]
    after += [(R.DP_BRUSH_BKGD_CLR, bg), (R.BRUSH_Y_X, origin)]
    flags = R.GMC_DEFAULT_FLAGS | (R.GMC_BYTE_PIX_ORDER if lsb_first else 0)
    writes = card.solid_fill(dtype, x, y, w, h, fg, gmc_flags=flags, after_gmc=after, brush=brush)
    actual = R.draw_on_surface(t, card, name, prefill, writes, PITCH_PX)

    full = list(data) + [0] * (64 - len(data))
    expected = R.Surface(prefill, pitch, bpp)
    for yy in range(y, y + h):
        for xx in range(x, x + w):
            c = R.brush_pixel(brush, full, origin, xx, yy, lsb_first, fg, bg, bpp, rect_left=x)
            if c is not None:
                expected.set(xx, yy, c)
    R.check_pixels(t, expected, actual,
                   dict(brush=brush, origin=origin, lsb_first=lsb_first, fg=fg, bg=bg, rect=(x, y, w, h),
                        data=data[:8]),
                   (x, y, x + w - 1, y + h - 1))


# ------------------------------------------------------------ mono brushes

def _mono_cases(t):
    cases = []
    for size in MONO:
        for la in ("fgbg", "la"):
            for order in ("msb", "lsb"):
                cases.append(f"{size}-{la}-{order}-oxy8")
    for size in ("8x8", "32x32"):
        cases += [f"{size}-fgbg-msb-{o}" for o in ORIGINS if o != "oxy8"]
    cases += ["8x8-fgbg-msb-o0-8bpp", "8x8-la-lsb-oxy8-8bpp"]
    return cases


@test(requires=RAGE128_GL, cases=_mono_cases, seed=1)
def r128_brush_mono(t, case):
    """A PATCOPY rectangle with a random mono brush: SIZE-KIND-ORDER-ORIGIN[-8bpp].
    KIND fgbg draws clear bits in DP_BRUSH_BKGD_CLR, la leaves them alone;
    ORDER msb or lsb first (BYTE_PIX_ORDER). 8x8 data: eight row bytes in
    BRUSH_DATA0-1, row r in byte r & 3 of dword r >> 2; 8x1: the low byte of
    BRUSH_DATA0 across, every row; 1x8: the same byte down, one bit per row;
    32x1: BRUSH_DATA0 across, every row; 32x32: a dword per row in
    BRUSH_DATA0-31. Expected: the card's behaviour (_rage128.brush_pixel())."""
    parts = case.split("-")
    size, kind, order, origin_kind = parts[:4]
    name = "8bpp" if parts[-1] == "8bpp" else "argb8888"
    base, words = MONO[size]
    brush = base + (1 if kind == "la" else 0)
    data = [t.rng.getrandbits(32) for _ in range(words)]
    _brush_case(t, name, brush, data, _origin(t.rng, origin_kind), order == "lsb")


# ------------------------------------------------------------ colour brushes

def _color_cases(t):
    cases = [f"8x8-{name}-oxy8" for name in R.DATATYPE_BY_NAME]
    cases += [f"8x1-{name}-oxy8" for name in R.DATATYPE_BY_NAME]
    cases += [f"1x8-{name}-oxy8" for name in R.DATATYPE_BY_NAME]
    cases += [f"8x8-argb8888-{o}" for o in ORIGINS if o != "oxy8"]
    return cases


@test(requires=RAGE128_GL, cases=_color_cases, seed=1)
def r128_brush_color(t, case):
    """A PATCOPY rectangle with a random colour brush: SIZE-DEPTH-ORIGIN. The
    pixels are packed little-endian in BRUSH_DATA0-63 at the destination's
    depth, row by row (8x8: 64 pixels; 8x1: 8 pixels across, every row; 1x8:
    8 pixels down, one per row). Expected: _rage128.brush_pixel()."""
    size, name, origin_kind = case.split("-")
    bpp = R.DATATYPE_BY_NAME[name][1]
    brush = {"8x8": R.BRUSH_8X8_COLOR, "8x1": R.BRUSH_8X1_COLOR, "1x8": R.BRUSH_1X8_COLOR}[size]
    pixels = 64 if size == "8x8" else 8
    data = [t.rng.getrandbits(32) for _ in range((pixels * bpp + 3) // 4)]
    _brush_case(t, name, brush, data, _origin(t.rng, origin_kind), False)


# ------------------------------------------------------------ unassigned codes

@test(requires=RAGE128_GL, cases=["type14", "type15"], seed=1)
def r128_brush_other(t, case):
    """Brush codes 14 (not in the manual) and 15 ("reserved for the PM4
    parser"), with 64 random brush data dwords. Both draw the same on the
    card: the dword-per-row data for the screen row ORed with the 8x8 colour
    pixel counted from the rectangle's left edge (measured at 32 bpp, origin
    0). MAME doesn't emulate either (draws the foreground for 14, 0 for 15),
    so these two always differ in a MAME comparison."""
    brush = int(case.removeprefix("type"))
    data = [t.rng.getrandbits(32) for _ in range(64)]
    _brush_case(t, "argb8888", brush, data, _origin(t.rng, "o0"), False)
