"""Rage 128 GL 2D engine, engine probe plan step 1c: screen-to-screen blits.

Memory-source rectangles (DP_SRC_SOURCE 2, SRC_Y_X) through direct register
writes, read back and compared with a model of MAME's copy_rows(): pixel by
pixel in the rectangle's direction (rows outer, columns inner), each source
pixel read from memory as it stands at that moment. Going right to left or
bottom to top, SRC_Y_X and DST_Y_X are the far corner. A source pixel outside
the source scissor (or at a negative coordinate) leaves its destination pixel
alone. A ROP that doesn't use the source draws like a fill, ignoring
SRC_X/SRC_Y and the source scissor.

Found on the card (run 20261209-092320): all of that holds, the last item
included (MAME's "verify" item), except that
  - a copy run the "wrong" way over its own source (it reads pixels it has
    already written) doesn't follow any fixed order: rows look like a snapshot
    of the source, like strict pixel order, or neither, depending on the case
    (a read-ahead racing the pixel cache). Drivers always pick the safe
    direction, which matches. At 32 bpp it doesn't even repeat from the same
    start (run 20261209-092905), at 8 bpp it has. These cases only check that
    nothing outside the rectangle changes, print whether the result repeated,
    and mark the rectangle undefined for tools/compare.py;
  - every pitch (source, destination, DEFAULT_PITCH) is rounded down to a
    multiple of 16 bytes: 3 or 5 units at 8 bpp draw at 16 or 32 bytes per row
    (runs 20261209-092320 and -092905); _rage128.pitch_bytes().

  r128_blit_overlap       overlapping copies in 8 directions, each run the
                          safe way and the wrong way, at 32 and 8 bpp, plus
                          non-overlapping copies in all 4 directions
  r128_blit_pitch_offset  a source surface of its own (pitch and offset via
                          SRC_PITCH_OFFSET or SRC_OFFSET/SRC_PITCH), with the
                          destination at offset 0 or a surface of its own too
  r128_blit_src_scissor   the source scissor: SRC_SC_BOTTOM_RIGHT (GMC
                          SRC_CLIPPING set) or DEFAULT_SC_BOTTOM_RIGHT, and
                          negative source coordinates
  r128_blit_no_source     ROPs without S, with the source position inside and
                          outside a small source scissor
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
LTR, TTB = R.DST_X_LEFT_TO_RIGHT, R.DST_Y_TOP_TO_BOTTOM


def setup(t):
    if R.init_ok(t):
        R.Rage128(t.rig, t.device).engine_reset()


def blit_model(dst, src, dx, dy, sx, sy, w, h, direction, rop, pat, src_clip=None):
    """MAME's copy_rows() on Surfaces (dst and src may be the same object):
    (dx, dy) and (sx, sy) are the corner the engine starts from."""
    xs = 1 if direction & LTR else -1
    ys = 1 if direction & TTB else -1
    right, bottom = src_clip if src_clip else (0x1FFF, 0x1FFF)
    for row in range(h):
        y, v = dy + row * ys, sy + row * ys
        if v < 0 or v > bottom:
            continue
        for col in range(w):
            x, u = dx + col * xs, sx + col * xs
            if u < 0 or u > right:
                continue
            dst.set(x, y, R.rop3(rop, pat, src.get(u, v), dst.get(x, y), 8 * dst.bpp))


def _corner(left, top, w, h, direction):
    """The starting corner of a w x h rectangle at (left, top) for a direction."""
    return (left if direction & LTR else left + w - 1, top if direction & TTB else top + h - 1)


def _prefill(rng, bpp, rows=ROWS, pitch_px=PITCH_PX):
    return bytes(rng.getrandbits(8) for _ in range(pitch_px * bpp * rows))


# ------------------------------------------------------------ overlap

OFFSETS = {"r3": (3, 0), "l3": (-3, 0), "d2": (0, 2), "u2": (0, -2),
           "r3d2": (3, 2), "l3u2": (-3, -2), "r3u2": (3, -2), "l3d2": (-3, 2)}


def _overlap_cases(t):
    cases = [f"{name}-{off}-{mode}" for name in ("argb8888", "8bpp") for off in OFFSETS for mode in ("safe", "wrong")]
    cases += [f"argb8888-apart-dir{d}" for d in range(4)]
    return cases


@test(requires=RAGE128_GL, cases=_overlap_cases, seed=1)
def r128_blit_overlap(t, case):
    """A 16x12 SRCCOPY on one surface (offset 0, pitch 64 pixels) from (20, 20)
    to (20 + ox, 20 + oy), overlapping. "safe" runs it the way that doesn't
    read pixels it has already written (right to left when the destination is
    to the right, bottom to top when it's below): expected to match MAME's
    pixel-by-pixel order (it can't tell orders apart). "wrong" runs it the
    other way on every axis that moves: undefined on the card, so it's only
    checked for leaving everything outside the rectangle alone; it's drawn
    twice from the same start and a result that doesn't repeat is printed
    (8 bpp repeated, 32 bpp vertical/diagonal didn't: a timing race).
    "apart-dirN" copies to (40, 40), no overlap, in direction N."""
    card = R.card_for(t)
    name, off, mode = case.split("-")
    dtype, bpp = R.DATATYPE_BY_NAME[name]
    w, h, sl, st = 16, 12, 20, 20
    if off == "apart":
        ox, oy = 20, 20
        direction = int(mode.removeprefix("dir"))
    else:
        ox, oy = OFFSETS[off]
        direction = (LTR if ox <= 0 else 0) | (TTB if oy <= 0 else 0)
        if mode == "wrong":
            direction ^= (LTR if ox else 0) | (TTB if oy else 0)
    sx, sy = _corner(sl, st, w, h, direction)
    dx, dy = _corner(sl + ox, st + oy, w, h, direction)
    pat = R.random_colour(t.rng, bpp)
    prefill = _prefill(t.rng, bpp)
    writes = card.solid_fill(dtype, dx, dy, w, h, pat, trigger=R.DST_HEIGHT_WIDTH, rop=R.ROP_SRCCOPY,
                             direction=direction, src=(sx, sy))
    rect = (sl + ox, st + oy, w, h)
    inputs = dict(src=(sx, sy), dst=(dx, dy), w=w, h=h, direction=direction)
    if mode != "wrong":
        actual = R.draw_on_surface(t, card, name, prefill, writes, PITCH_PX)
        surface = R.Surface(prefill, PITCH_PX * bpp, bpp)
        blit_model(surface, surface, dx, dy, sx, sy, w, h, direction, R.ROP_SRCCOPY, pat)
        R.check_pixels(t, surface, actual, inputs, (rect[0], rect[1], rect[0] + w - 1, rect[1] + h - 1))
        return

    first = R.draw_on_surface(t, card, name, prefill, writes, PITCH_PX, undefined=rect)
    second = R.draw_on_surface(t, card, name, prefill, writes, PITCH_PX, undefined=rect)
    before = R.Surface(prefill, PITCH_PX * bpp, bpp)
    outside = [(x, y) for y in range(ROWS) for x in range(PITCH_PX)
               if not (rect[0] <= x < rect[0] + w and rect[1] <= y < rect[1] + h)]
    a = R.Surface(first, PITCH_PX * bpp, bpp)
    t.check("outside the rectangle unchanged", expected=[before.get(x, y) for x, y in outside],
            actual=[a.get(x, y) for x, y in outside], inputs=inputs)
    # Repeatability is only reported: at 8 bpp the result has repeated exactly,
    # at 32 bpp the vertical and diagonal cases didn't (run 20261209-092905).
    if first != second:
        n, *box = a.diff_box(second)
        print(f"      {case}: not repeatable, {n} pixels differ between two draws from the same start")


# ------------------------------------------------------------ pitch and offset

SRC_OFF, DST_OFF = 0x2_0000, 0x3_0000


def _pitch_cases(t):
    cases = [f"{name}-{form}-{which}" for name in ("8bpp", "rgb565", "argb8888")
             for form in ("pitchoffset", "regs") for which in ("src", "srcdst")]
    cases += ["8bpp-pitchoffset-src-odd3", "8bpp-pitchoffset-src-odd5", "8bpp-regs-src-odd7",
              "8bpp-pitchoffset-srcdst-odd5", "8bpp-regs-srcdst-odd3", "rgb565-regs-srcdst-odd5",
              "8bpp-default-odd5"]
    return cases


@test(requires=RAGE128_GL, cases=_pitch_cases, seed=1)
def r128_blit_pitch_offset(t, case):
    """SRCCOPY from a source surface at VRAM 0x20000 with a random pitch (a
    multiple of 8 pixels) to the destination: the 64-pixel surface at offset
    0 ("src"), or a surface of its own at 0x30000 with another random pitch
    ("srcdst"). GMC SRC_PITCH_OFFSET_CNTL (and DST_PITCH_OFFSET_CNTL) set, then
    the pitch and offset as SRC_PITCH_OFFSET/DST_PITCH_OFFSET (offset in 32-byte
    units, pitch in 8-pixel units in bits 30:21: "pitchoffset") or
    SRC_OFFSET+SRC_PITCH/DST_OFFSET+DST_PITCH (bytes, 8-pixel units: "regs").
      -oddN         the pitch being probed is N units (odd: 8N bytes at 8 bpp
                    isn't a multiple of 16): the source's for "src", the
                    destination's for "srcdst"
      default-odd5  a PATCOPY fill on a surface whose DEFAULT_PITCH is 5 units
    Expected: MAME's copy with every pitch rounded down to a multiple of 16
    bytes (_rage128.pitch_bytes(); confirmed for source, destination and
    DEFAULT_PITCH, run 20261209-092905)."""
    card = R.card_for(t)
    rng = t.rng
    parts = case.split("-")
    name, form = parts[0], parts[1]
    dtype, bpp = R.DATATYPE_BY_NAME[name]
    odd = int(parts[-1].removeprefix("odd")) if parts[-1].startswith("odd") else None

    if form == "default":                                   # DEFAULT_PITCH, through a fill
        units, rows = odd, 32
        prefill = _prefill(rng, bpp, rows, units * 8)
        x, y, w, h = rng.randrange(0, 8), rng.randrange(0, 16), rng.randrange(8, 24), rng.randrange(8, 16)
        colour = R.random_colour(rng, bpp)
        t.rig.write_block(card.vram, prefill, 4)
        with t.rig.batch() as b:
            card.queue_writes(b, card.default_state(dtype, units * 8, 0) + card.solid_fill(dtype, x, y, w, h, colour))
        card.finish()
        t.stream_note("image", format=name, pitch=units * 8 * bpp)
        actual = t.rig.read_block(card.vram, len(prefill), 4)
        surface = R.Surface(prefill, R.pitch_bytes(units, bpp), bpp)
        for yy in range(y, y + h):
            for xx in range(x, x + w):
                surface.set(xx, yy, colour)
        R.check_pixels(t, surface, actual, dict(default_pitch_units=units, rect=(x, y, w, h), colour=colour))
        return

    which = parts[2]
    spx = rng.choice([24, 40, 80, 128])
    dpx = rng.choice([32, 48, 96]) if which == "srcdst" else PITCH_PX
    if odd is not None:
        if which == "src":
            spx = odd * 8
        else:
            dpx = odd * 8
    doff = DST_OFF if which == "srcdst" else 0
    srows, drows = 32, 32
    src_data, dst_data = _prefill(rng, bpp, srows, spx), _prefill(rng, bpp, drows, dpx)
    spitch, dpitch = R.pitch_bytes(spx // 8, bpp), R.pitch_bytes(dpx // 8, bpp)
    w = rng.randrange(4, max(5, min(spitch, dpitch) // bpp - 4))
    h = rng.randrange(4, 24)
    sx, sy = rng.randrange(0, spitch // bpp - w + 1), rng.randrange(0, srows - h)
    dx, dy = rng.randrange(0, dpitch // bpp - w + 1), rng.randrange(0, drows - h)
    pat = R.random_colour(rng, bpp)

    flags = R.GMC_DEFAULT_FLAGS | R.GMC_SRC_PITCH_OFFSET_CNTL
    if form == "pitchoffset":
        after = [(R.SRC_PITCH_OFFSET, (spx // 8) << 21 | SRC_OFF >> 5)]
    else:
        after = [(R.SRC_OFFSET, SRC_OFF), (R.SRC_PITCH, spx // 8)]
    if which == "srcdst":
        flags |= R.GMC_DST_PITCH_OFFSET_CNTL
        if form == "pitchoffset":
            after.append((R.DST_PITCH_OFFSET, (dpx // 8) << 21 | DST_OFF >> 5))
        else:
            after += [(R.DST_OFFSET, DST_OFF), (R.DST_PITCH, dpx // 8)]
    writes = card.solid_fill(dtype, dx, dy, w, h, pat, rop=R.ROP_SRCCOPY, gmc_flags=flags, after_gmc=after,
                             src=(sx, sy))

    t.rig.write_block(card.vram + SRC_OFF, src_data, 4)
    t.rig.write_block(card.vram + doff, dst_data, 4)
    with t.rig.batch() as b:
        card.queue_writes(b, card.default_state(dtype, PITCH_PX, 0) + writes)
    card.finish()
    t.stream_note("image", format=name, pitch=dpx * bpp)
    actual = t.rig.read_block(card.vram + doff, len(dst_data), 4)

    src = R.Surface(src_data, spitch, bpp)
    dst = R.Surface(dst_data, dpitch, bpp)
    blit_model(dst, src, dx, dy, sx, sy, w, h, LTR | TTB, R.ROP_SRCCOPY, pat)
    R.check_pixels(t, dst, actual, dict(src_pitch_px=spx, dst_pitch_px=dpx, src=(sx, sy), dst=(dx, dy), w=w, h=h),
                   (dx, dy, dx + w - 1, dy + h - 1))


# ------------------------------------------------------------ source scissor

def _scissor_cases(t):
    return [f"explicit-{i}" for i in range(6)] + [f"default-{i}" for i in range(2)] + ["negx", "negy"]


@test(requires=RAGE128_GL, cases=_scissor_cases, seed=1)
def r128_blit_src_scissor(t, case):
    """A 32 bpp SRCCOPY from the top half of the surface (rows 0-31) to the
    bottom half (rows 32-63) with part of the source outside the source
    scissor: those destination pixels are left alone (MAME).
      explicit-N  GMC SRC_CLIPPING set, SRC_SC_BOTTOM_RIGHT = (bottom, right)
      default-N   GMC SRC_CLIPPING clear: the source scissor comes from
                  DEFAULT_SC_BOTTOM_RIGHT (GMC DST_CLIPPING set, so the
                  destination scissor stays wide open)
      negx/negy   the source starts at x or y = -5"""
    card = R.card_for(t)
    rng = t.rng
    name, bpp = "argb8888", 4
    dtype = R.DATATYPE_BY_NAME[name][0]
    w, h = rng.randrange(12, 40), rng.randrange(8, 24)
    sx, sy = rng.randrange(0, 64 - w), rng.randrange(0, 32 - h)
    dx, dy = rng.randrange(0, 64 - w), 32 + rng.randrange(0, 32 - h)
    clip = (0x1FFF, 0x1FFF)
    flags = R.GMC_DEFAULT_FLAGS
    before, after = [], []
    if case.startswith("explicit") or case.startswith("default"):
        clip = (rng.randrange(sx, sx + w - 1), rng.randrange(sy, sy + h - 1))
        if case.startswith("explicit"):
            flags |= R.GMC_SRC_CLIPPING
            after = [(R.SRC_SC_BOTTOM_RIGHT, clip[1] << 16 | clip[0])]
        else:
            flags |= R.GMC_DST_CLIPPING
            before = [(R.DEFAULT_SC_BOTTOM_RIGHT, clip[1] << 16 | clip[0])]
    elif case == "negx":
        sx = -5
    else:
        sy = -5
    pat = R.random_colour(rng, bpp)
    prefill = _prefill(rng, bpp)
    writes = before + card.solid_fill(dtype, dx, dy, w, h, pat, rop=R.ROP_SRCCOPY, gmc_flags=flags,
                                      after_gmc=after, src=(sx, sy))
    actual = R.draw_on_surface(t, card, name, prefill, writes, PITCH_PX)

    surface = R.Surface(prefill, PITCH_PX * bpp, bpp)
    blit_model(surface, surface, dx, dy, sx, sy, w, h, LTR | TTB, R.ROP_SRCCOPY, pat, src_clip=clip)
    R.check_pixels(t, surface, actual, dict(src=(sx, sy), dst=(dx, dy), w=w, h=h, src_clip=clip),
                   (dx, dy, dx + w - 1, dy + h - 1))


# ------------------------------------------------------------ ROPs without a source

def _nosrc_cases(t):
    return [f"rop{rop:02x}-{where}" for rop in (0xF0, 0x5A, 0x55, 0x00) for where in ("inside", "outside")]


@test(requires=RAGE128_GL, cases=_nosrc_cases, seed=1)
def r128_blit_no_source(t, case):
    """A 32 bpp rectangle with DP_SRC_SOURCE memory and a ROP that doesn't use
    S (PATCOPY, PATINVERT, DSTINVERT, BLACKNESS), the source scissor 8x8 (GMC
    SRC_CLIPPING, SRC_SC_BOTTOM_RIGHT (7, 7)) and SRC_Y_X at (0, 0) ("inside")
    or (40, 40) ("outside"). Expected: MAME draws the whole rectangle like a
    fill either way; a card that clips against the source anyway would leave
    "outside" untouched."""
    card = R.card_for(t)
    rng = t.rng
    rop = int(case[3:5], 16)
    where = case.split("-")[1]
    name, bpp = "argb8888", 4
    dtype = R.DATATYPE_BY_NAME[name][0]
    x, y, w, h = rng.randrange(0, 24), rng.randrange(0, 24), rng.randrange(8, 32), rng.randrange(8, 32)
    src = (0, 0) if where == "inside" else (40, 40)
    pat = R.random_colour(rng, bpp)
    prefill = _prefill(rng, bpp)
    writes = card.solid_fill(dtype, x, y, w, h, pat, rop=rop, gmc_flags=R.GMC_DEFAULT_FLAGS | R.GMC_SRC_CLIPPING,
                             after_gmc=[(R.SRC_SC_BOTTOM_RIGHT, 7 << 16 | 7)], src=src)
    actual = R.draw_on_surface(t, card, name, prefill, writes, PITCH_PX)

    surface = R.Surface(prefill, PITCH_PX * bpp, bpp)
    for yy in range(y, y + h):
        for xx in range(x, x + w):
            surface.set(xx, yy, R.rop3(rop, pat, 0, surface.get(xx, yy)))
    R.check_pixels(t, surface, actual, dict(rop=rop, src=src, rect=(x, y, w, h), pat=pat),
                   (x, y, x + w - 1, y + h - 1))
