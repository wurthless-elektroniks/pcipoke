"""Rage 128 GL 2D engine, engine probe plan step 1a (the rest): ROP3s, fill
directions, scissors, write mask and colour compare, through direct register
writes.

Everything draws on one small surface: offset 0, pitch 64 pixels, 64 rows, in
VRAM prefilled with random bytes; each case writes the whole surface, draws,
and reads the whole surface back (at most 16 KB each way). Every case sets the
state it uses on top of _rage128.Rage128.default_state().

Expected values follow MAME's atirage128 (yosemite-slop rage128.cpp with the
rage128-2d-hardware-fixes patch): a failure here is a candidate MAME bug,
and a recorded run (--record) replayed in MAME checks MAME against the card
directly. Where MAME's behaviour is a guess, the test says so.

  r128_rop                 all 256 ROP3s, on a screen-to-screen copy with a
                           solid brush (P), random source (S) and destination (D)
  r128_fill_direction      the four DP_CNTL directions
  r128_fill_scissor        main scissor (GMC DST_CLIPPING set) and default
                           scissor (DEFAULT_SC_BOTTOM_RIGHT)
  r128_fill_write_mask     DP_WRITE_MASK in every depth
  r128_fill_color_compare  CLR_CMP_CNTL source and destination functions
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


def _init_ok(t):
    init = t.boot.get(t.device.name, {}).get("r128_init") if t.device else None
    return bool(init and init["ok"])


def _card(t):
    if not _init_ok(t):
        t.skip("_boot.py's Rage 128 init didn't run or didn't check out")
    return R.Rage128(t.rig, t.device)


def setup(t):
    if _init_ok(t):
        R.Rage128(t.rig, t.device).engine_reset()


def _colour(rng, bpp):
    """A random colour whose pixel bytes aren't all equal."""
    while True:
        c = rng.getrandbits(32)
        b = (c & ((1 << (8 * bpp)) - 1)).to_bytes(bpp, "little")
        if bpp == 1 or len(set(b)) > 1:
            return c


def _draw(t, card, name, prefill, writes):
    """Prefill the surface, run default state plus writes, read it all back."""
    dtype, bpp = R.DATATYPE_BY_NAME[name]
    t.rig.write_block(card.vram, prefill, 4)
    with t.rig.batch() as b:
        card.queue_writes(b, card.default_state(dtype, PITCH_PX, 0) + writes)
    card.finish()
    t.stream_note("image", format=name, pitch=PITCH_PX * bpp)
    return t.rig.read_block(card.vram, len(prefill), 4)


def _check_pixels(t, expected, actual, inputs, rect=None):
    if t.check("pixels", expected=bytes(expected.data), actual=actual, inputs=inputs):
        return True
    n, *box = expected.diff_box(actual)
    where = f", within x {box[0]}-{box[2]}, y {box[1]}-{box[3]}" if box else ""
    t.note(f"{n} pixels differ{where}" + (f" (rectangle x {rect[0]}-{rect[2]}, y {rect[1]}-{rect[3]})" if rect else ""))
    return False


def _prefill(rng, bpp):
    return bytes(rng.getrandbits(8) for _ in range(PITCH_PX * bpp * ROWS))


# ------------------------------------------------------------ ROP3

@test(requires=RAGE128_GL, cases=range(256), seed=1)
def r128_rop(t, rop):
    """ROP3 code `rop` on a 20x12 screen-to-screen copy at 32 bpp: source
    (memory, SRC_Y_X) at (2, 2), destination at (30, 20), brush solid colour
    P. Source and destination are random, so every combination of P, S and D
    bits occurs. Expected: rop3(rop, P, S, D) per pixel; pixels outside the
    rectangle unchanged."""
    card = _card(t)
    name, bpp = "argb8888", 4
    dtype = R.DATATYPE_BY_NAME[name][0]
    sx, sy, dx, dy, w, h = 2, 2, 30, 20, 20, 12
    p = t.rng.getrandbits(32)
    prefill = _prefill(t.rng, bpp)
    writes = card.solid_fill(dtype, dx, dy, w, h, p, trigger=R.DST_HEIGHT_WIDTH, rop=rop, src=(sx, sy))
    actual = _draw(t, card, name, prefill, writes)

    before = R.Surface(prefill, PITCH_PX * bpp, bpp)
    expected = R.Surface(prefill, PITCH_PX * bpp, bpp)
    for yy in range(h):
        for xx in range(w):
            s, d = before.get(sx + xx, sy + yy), before.get(dx + xx, dy + yy)
            expected.set(dx + xx, dy + yy, R.rop3(rop, p, s, d))
    _check_pixels(t, expected, actual, dict(rop=rop, brush=p), (dx, dy, dx + w - 1, dy + h - 1))


# ------------------------------------------------------------ directions

def _direction_cases(t):
    return [f"{name}-dir{d}" for name in ("8bpp", "argb8888") for d in range(4)]


@test(requires=RAGE128_GL, cases=_direction_cases, seed=1)
def r128_fill_direction(t, case):
    """A solid fill with DP_CNTL direction dirN (bit 0 left-to-right, bit 1
    top-to-bottom). DST_Y_X is the corner the engine starts from, so the
    rectangle covers x-w+1..x when drawing right to left and y-h+1..y bottom
    to top (MAME's make_fill). DST_X and DST_Y unchanged afterwards (as found
    for left-to-right, top-to-bottom fills)."""
    card = _card(t)
    name, d = case.split("-dir")
    d = int(d)
    dtype, bpp = R.DATATYPE_BY_NAME[name]
    w, h = t.rng.randrange(1, 24), t.rng.randrange(1, 24)
    x, y = t.rng.randrange(24, 40), t.rng.randrange(24, 40)
    colour = _colour(t.rng, bpp)
    prefill = _prefill(t.rng, bpp)
    writes = card.solid_fill(dtype, x, y, w, h, colour, direction=d)
    actual = _draw(t, card, name, prefill, writes)
    with t.rig.batch() as b:
        pos = b.read32(card.regs + R.DST_X), b.read32(card.regs + R.DST_Y)

    left = x if d & R.DST_X_LEFT_TO_RIGHT else x - w + 1
    top = y if d & R.DST_Y_TOP_TO_BOTTOM else y - h + 1
    expected = R.Surface(prefill, PITCH_PX * bpp, bpp)
    for yy in range(top, top + h):
        for xx in range(left, left + w):
            expected.set(xx, yy, colour)
    inputs = dict(x=x, y=y, w=w, h=h, direction=d, colour=colour)
    _check_pixels(t, expected, actual, inputs, (left, top, left + w - 1, top + h - 1))
    t.check("DST_X afterwards", expected=x, actual=pos[0].value, inputs=inputs)
    t.check("DST_Y afterwards", expected=y, actual=pos[1].value, inputs=inputs)


# ------------------------------------------------------------ scissors

def _scissor_cases(t):
    return [f"main-{i}" for i in range(12)] + [f"default-{i}" for i in range(6)]


@test(requires=RAGE128_GL, cases=_scissor_cases, seed=1)
def r128_fill_scissor(t, case):
    """A solid fill clipped by a scissor, inclusive on all four edges (MAME's
    clip_test), at 32 bpp.
      main-N     GMC with DST_CLIPPING (bit 3) set, so the main scissor isn't
                 reloaded; then SC_TOP_LEFT and SC_BOTTOM_RIGHT.
      default-N  GMC bit 3 clear after DEFAULT_SC_BOTTOM_RIGHT = (b, r): the
                 scissor becomes 0,0 to r,b.
    Cases 0 and 1 of each put the rectangle wholly inside, and wholly outside,
    the scissor."""
    card = _card(t)
    kind, i = case.split("-")
    i = int(i)
    name, bpp = "argb8888", 4
    dtype = R.DATATYPE_BY_NAME[name][0]
    rng = t.rng
    if kind == "main":
        left, top = rng.randrange(0, 40), rng.randrange(0, 40)
        right, bottom = rng.randrange(left, 63), rng.randrange(top, 63)
    else:
        left, top = 0, 0
        right, bottom = rng.randrange(4, 60), rng.randrange(4, 60)
    if i == 0:                                  # wholly inside
        x, y = left, top
        w, h = right - left + 1, bottom - top + 1
    elif i == 1:                                # wholly outside, just right of it
        x, y, w, h = right + 1, top, max(1, min(4, 63 - right)), 4
    else:
        x, y = rng.randrange(0, 48), rng.randrange(0, 48)
        w, h = rng.randrange(1, 64 - x), rng.randrange(1, 64 - y)
    colour = _colour(rng, bpp)
    prefill = _prefill(rng, bpp)
    if kind == "main":
        writes = card.solid_fill(dtype, x, y, w, h, colour, gmc_flags=R.GMC_DEFAULT_FLAGS | R.GMC_DST_CLIPPING,
                                 after_gmc=[(R.SC_TOP_LEFT, top << 16 | left), (R.SC_BOTTOM_RIGHT, bottom << 16 | right)])
    else:
        writes = [(R.DEFAULT_SC_BOTTOM_RIGHT, bottom << 16 | right)] + card.solid_fill(dtype, x, y, w, h, colour)
    actual = _draw(t, card, name, prefill, writes)

    expected = R.Surface(prefill, PITCH_PX * bpp, bpp)
    for yy in range(max(y, top), min(y + h - 1, bottom) + 1):
        for xx in range(max(x, left), min(x + w - 1, right) + 1):
            expected.set(xx, yy, colour)
    _check_pixels(t, expected, actual, dict(scissor=(left, top, right, bottom), rect=(x, y, w, h), colour=colour),
                  (x, y, x + w - 1, y + h - 1))


# ------------------------------------------------------------ write mask

def _mask_cases(t):
    return [f"{name}-{i}" for name in R.DATATYPE_BY_NAME for i in range(4)]


@test(requires=RAGE128_GL, cases=_mask_cases, seed=1)
def r128_fill_write_mask(t, case):
    """A solid PATCOPY fill with DP_WRITE_MASK m: each pixel becomes
    (P & m) | (D & ~m), over the pixel's bits (the low bpp bytes of m).
    Case 0 of each depth uses a mask with every other bit set."""
    card = _card(t)
    name, i = case.rsplit("-", 1)
    dtype, bpp = R.DATATYPE_BY_NAME[name]
    mask = 0x5555_5555 if i == "0" else t.rng.getrandbits(32)
    x, y, w, h = t.rng.randrange(0, 32), t.rng.randrange(0, 32), t.rng.randrange(1, 32), t.rng.randrange(1, 32)
    colour = _colour(t.rng, bpp)
    prefill = _prefill(t.rng, bpp)
    writes = card.solid_fill(dtype, x, y, w, h, colour, write_mask=mask)
    actual = _draw(t, card, name, prefill, writes)

    expected = R.Surface(prefill, PITCH_PX * bpp, bpp)
    for yy in range(y, y + h):
        for xx in range(x, x + w):
            expected.set(xx, yy, (colour & mask) | (expected.get(xx, yy) & ~mask))
    _check_pixels(t, expected, actual, dict(mask=mask, colour=colour, rect=(x, y, w, h)), (x, y, x + w - 1, y + h - 1))


# ------------------------------------------------------------ colour compare

def _compare_cases(t):
    cases = [f"dst-fn{fn}" for fn in range(8)]                      # destination function, every code
    cases += ["dst-masked-fn4", "dst-masked-fn5"]
    cases += [f"srcdst-fn{fn}" for fn in (0, 1, 4, 5)]               # source function, CLR_CMP_SRC 0
    cases += [f"srcsrc-fn{fn}" for fn in range(8)]                   # source function, CLR_CMP_SRC 1
    cases += ["srcsrc-fn4-dstfn1", "srcsrc-fn0-dstfn5"]              # does 1 ignore the destination function?
    cases += ["both-fn5-fn5", "both-fn4-fn5"]                        # CLR_CMP_SRC 0 with both functions set
    cases += ["sel2-fn5-fn5", "sel2-fn4-fn5", "sel3-fn5-fn5", "sel3-fn4-fn5"]
    cases += ["rgb565-dst-fn4", "rgb565-dst-fn5", "rgb565-dst-fn4-highkey", "rgb565-srcsrc-fn4"]
    return cases


@test(requires=RAGE128_GL, cases=_compare_cases, seed=2)
def r128_fill_color_compare(t, case):
    """A solid PATCOPY fill with colour compare (GMC CLR_CMP_CNTL_DIS clear,
    CLR_CMP_* written after it), a memory source (DP_SRC_SOURCE 2) at SRC_Y_X.
    The surface is split: rows 0-31 are the source, about half their pixels
    the source key K; rows 32-63 the destination, about half its pixels the
    destination key K2 (and, for the "both"/"sel" cases, a quarter K). The
    rectangle lies in the destination rows, its source in the source rows
    directly above, so they never overlap. Expected: _rage128.compare_pass.
      dst-fnN              CLR_CMP_SRC 0, destination function N vs K2
      dst-masked-fnN       the same with a random CLR_CMP_MASK; the key
                           pixels equal K2 only under the mask
      srcdst-fnN           CLR_CMP_SRC 0, source function N only: ignored
      srcsrc-fnN           CLR_CMP_SRC 1, source function N vs K on the
                           source pixels (DP_SRC_FRGD_CLR = K: not used)
      srcsrc-fnA-dstfnB    CLR_CMP_SRC 1 with a destination function too
                           (taken to be ignored, after the Radeon)
      both-fnA-fnB         CLR_CMP_SRC 0 with both functions set: only the
                           destination one counts
      selS-fnA-fnB         CLR_CMP_SRC S (2 or 3) with both functions set:
                           taken to be both (2 after the Radeon, 3 a guess)
      rgb565-...           at 16 bpp; -highkey sets bits 31:16 of the compare
                           colour, which the card ignores"""
    card = _card(t)
    rng = t.rng
    name = "rgb565" if case.startswith("rgb565") else "argb8888"
    kind = case.removeprefix("rgb565-")
    dtype, bpp = R.DATATYPE_BY_NAME[name]
    pmask = (1 << (8 * bpp)) - 1
    key, key2 = _colour(rng, bpp) & pmask, _colour(rng, bpp) & pmask
    cmp_mask = 0xFFFFFFFF
    parts = kind.split("-")
    fns = [int(p.removeprefix("fn").removeprefix("dstfn")) for p in parts if p.startswith(("fn", "dstfn"))]
    if parts[0] == "dst":
        cntl = fns[0] << 8
        if parts[1] == "masked":
            cmp_mask = rng.getrandbits(32)
    elif parts[0] == "srcdst":
        cntl = fns[0]
    elif parts[0] == "srcsrc":
        cntl = fns[0] | R.CLR_CMP_SRC_SOURCE | ((fns[1] << 8) if len(fns) > 1 else 0)
    elif parts[0] == "both":
        cntl = fns[0] | fns[1] << 8
    else:                                       # selS-fnA-fnB
        cntl = fns[0] | fns[1] << 8 | int(parts[0].removeprefix("sel")) << 24
    clr_src, clr_dst = key, key2
    if case.endswith("highkey"):
        clr_dst |= (rng.getrandbits(16) | 1) << 16

    pitch = PITCH_PX * bpp
    surface = R.Surface(_prefill(rng, bpp), pitch, bpp)
    for yy in range(ROWS):
        for xx in range(PITCH_PX):
            r = rng.random()
            if yy < 32:                          # source rows
                if r < 0.5:
                    surface.set(xx, yy, key)
            elif r < 0.5:                        # destination rows
                v = key2
                if parts[0] == "dst" and parts[1] == "masked":
                    v = (key2 & cmp_mask) | (rng.getrandbits(32) & ~cmp_mask)
                surface.set(xx, yy, v)
            elif parts[0] in ("both", "sel2", "sel3") and r < 0.75:
                surface.set(xx, yy, key)
    prefill = bytes(surface.data)

    x, w = rng.randrange(0, 16), rng.randrange(16, 48)
    y, h = 32 + rng.randrange(0, 8), rng.randrange(8, 24)
    sx, sy = x, y - 32
    colour = _colour(rng, bpp)
    after = [(R.CLR_CMP_CLR_SRC, clr_src), (R.CLR_CMP_CLR_DST, clr_dst), (R.CLR_CMP_MASK, cmp_mask),
             (R.CLR_CMP_CNTL, cntl), (R.DP_SRC_FRGD_CLR, key)]
    writes = card.solid_fill(dtype, x, y, w, h, colour, gmc_flags=R.GMC_AUX_CLIP_DIS | R.GMC_WR_MSK_DIS,
                             after_gmc=after, src=(sx, sy))
    actual = _draw(t, card, name, prefill, writes)

    before = R.Surface(prefill, pitch, bpp)
    expected = R.Surface(prefill, pitch, bpp)
    for j in range(h):
        for i in range(w):
            s, d = before.get(sx + i, sy + j), before.get(x + i, y + j)
            if R.compare_pass(cntl, cmp_mask, clr_src, clr_dst, s, d, bpp):
                expected.set(x + i, y + j, colour)
    _check_pixels(t, expected, actual,
                  dict(cntl=cntl, key=key, key2=key2, clr_src=clr_src, clr_dst=clr_dst, mask=cmp_mask,
                       colour=colour, rect=(x, y, w, h), src=(sx, sy)),
                  (x, y, x + w - 1, y + h - 1))
