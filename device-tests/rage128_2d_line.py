"""Rage 128 GL 2D engine, engine probe plan step 1e: Bresenham lines.

Lines drawn through the register interface (no CCE). ATI's PIO line code
(RAGE 128 Software Development Guide, SDK-G04000) writes DST_Y_X, then
DP_CNTL_XDIR_YDIR_YMAJOR (0x16D0: X direction in bit 31, Y direction in bit
15, Y major in bit 2), then DST_BRES_ERR = -major, DST_BRES_INC = 2*minor,
DST_BRES_DEC = -2*major, and last DST_BRES_LNTH = major + 1, whose write
draws the line. Most cases here use that set-up (ati_line()).

Expected values are the card's ("the card reading", walk_card() and
pattern_card()), as found in runs 20261214-074103, -074244 (registers only)
and -075137:
  - registers: DST_BRES_ERR/INC/DEC keep bits 19:0, DST_BRES_LNTH 13:0,
    DST_BRES_LNTH_SUB 17:0 (the length in 1/16 pixel; writing it loads
    DST_BRES_LNTH with the whole part and draws), BRUSH_Y_X bits 4:0, 12:8
    and 20:16, BRUSH_SCALE 15:0. A GMC write sets DP_CNTL bits 0, 1 and 15
    (both directions and POLY_LINE).
  - the walk: ERR, INC and DEC are 20-bit signed. For each pixel: plot, step
    the major axis, add INC; if the error is then positive, or zero, step the
    minor axis and add DEC. With DP_CNTL BRES_SIGN set a zero error doesn't
    step on X-major lines going down and Y-major lines going right.
    Afterwards DST_X/DST_Y are the position after the last pixel and
    DST_BRES_ERR the error then plus INC. DST_LAST_PEL draws one more pixel
    at that end position. MAME's walk (before rage128-2d-lines.patch) drew
    the same pixels for ATI's set-up, with 18-bit fields, no BRES_SIGN, no
    DST_LAST_PEL and no extra INC in DST_BRES_ERR.
  - a ROP using S reads the memory source pixel at SRC_X/SRC_Y, one pixel for
    the whole line.
  - brushes are read along the line: the column is a pointer that starts at
    BRUSH_Y_X bits 20:16 and counts one per pixel (mod 8 or 32 for the
    brush's width), the row is BRUSH_Y alone, never the screen position.
    BRUSH_SCALE has no effect. Afterwards bits 20:16 are reloaded from BRUSH_X
    (bits 4:0). With POLY_LINE the mono brushes that use the pointer keep it
    (codes 0-3 mod 8, 6-9 mod 32, counting the DST_LAST_PEL pixel), and codes
    4 (1x8 mono), 10-12 (colour) and 13 (solid) leave bits 20:16 at 0 (run
    20261214-080623; code 5 untested, taken to match 4).
  - LNTH 0x2000-0x3FFF draw nothing and leave DST_X/DST_Y alone; the
    DST_LAST_PEL pixel takes pointer position LNTH; BRES_SIGN makes a line
    and its reverse cover the same pixels (all run 20261214-080623).

Not tested any more (run 20261214-075137 characterised them, no driver writes
such values): a positive starting ERR moves the first pixel, a positive DEC
keeps stepping the minor axis until the 20-bit error wraps, a negative INC
or INC + DEC > 0, and all-zero ERR/INC/DEC never steps the minor axis.
r128_line_free only uses ERR < 0, INC >= 0, DEC < 0, INC + DEC <= 0.

Every drawing case also logs which readings reproduce the card ("fits" in
results.jsonl: "card", "mame-old" = atirage128 before the patch, "86box" =
src/video/vid_ati_rage128_2d.c rage128_2d_bres_line() at master 7ee79e2), the
pixels that changed and the registers read after each line, and for patterns
each line as a class string (F foreground, B background, . unchanged,
digits/letters a colour brush pixel) for the card and every reading.

Surfaces are 128x128 pixels at VRAM offset 0, prefilled with random bytes,
32 bpp unless a case says otherwise. Every drawing case reads its prefill
back before drawing: in runs 20261214-074103 and -074244, which didn't, a
64 KiB block write followed by engine register writes left VRAM holding
stale data (the cause wasn't pinned down; 16 KiB in the older suites never
showed it).

  r128_line_vram_0/1/2  write and read back 64 KiB at offset 0 and 16 KiB
                     at 8 MiB, again after 200 ms
  r128_line_regs     which bits of the line registers read back
  r128_line_dp_cntl  DP_CNTL and DP_CNTL_XDIR_YDIR_YMAJOR as views of each
                     other; a GMC write setting DP_CNTL bits 0, 1 and 15
  r128_line_octants  ATI's set-up in all eight octants: flat, 45 degrees,
                     random slopes, slopes with zero-error ties (BRES_SIGN
                     clear and set), directions through DP_CNTL instead
  r128_line_reverse  a line and its reverse, BRES_SIGN clear and set
  r128_line_free     random ERR/INC/DEC outside ATI's set-up, within the
                     ranges above
  r128_line_length   LNTH 0, 1, 2 and 5 with DST_LAST_PEL clear and set,
                     DST_BRES_LNTH_SUB, POLY_LINE and BRES_SIGN alone, LNTH
                     bits above 13
  r128_line_long     LNTH 0x1005/0x1FFF/0x2005/0x3FFF/0x4005 at 8 bpp
  r128_line_pixel    other depths, ROPs with D and S, write mask, colour
                     compare, scissors, negative start coordinates
  r128_line_pattern  every brush code on lines, the pointer in BRUSH_Y_X
                     20:16 against the origin in 4:0/12:8, LSB first,
                     POLY_LINE carrying the pattern on, BRUSH_SCALE,
                     DST_LAST_PEL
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
PITCH_PX = 128
ROWS = 128
CENTRE = (64, 64)
SC_ALL = (0, 0, 0x1FFF, 0x1FFF)         # default scissor from default_state()
OBSERVE_LIMIT = 512                     # changed pixels logged per image

# registers read after every line
AFTER = ("DST_X", "DST_Y", "DST_BRES_ERR", "DST_BRES_INC", "DST_BRES_DEC", "DST_BRES_LNTH",
         "BRUSH_Y_X", "DP_CNTL")


def setup(t):
    if R.init_ok(t):
        R.Rage128(t.rig, t.device).engine_reset()


def _sext(v, bits):
    v &= (1 << bits) - 1
    return v - (1 << bits) if v >> (bits - 1) else v


# ------------------------------------------------------------ a line

class Line:
    """Everything one line's register writes and both readings depend on.

    x, y start; err, inc, dec, lnth as written (raw); xs, ys +1/-1 and ymaj
    the directions. cntl: DP_CNTL bits besides the directions (LAST_PEL,
    BRES_SIGN, POLY_LINE). alias: directions written through
    DP_CNTL_XDIR_YDIR_YMAJOR after a DP_CNTL write with the opposite ones (so
    a line that goes the right way shows the alias took), else through
    DP_CNTL. setup: write GMC, brush and the rest (False for the second line
    of a pair: position, directions and Bresenham registers only)."""

    def __init__(self, x, y, err, inc, dec, lnth, xs, ys, ymaj, **kw):
        self.x, self.y, self.err, self.inc, self.dec, self.lnth = x, y, err, inc, dec, lnth
        self.xs, self.ys, self.ymaj = xs, ys, ymaj
        self.name = "argb8888"
        self.cntl = 0
        self.alias = True
        self.setup = True
        self.lnth_reg = R.DST_BRES_LNTH
        self.brush = R.BRUSH_SOLID_COLOR
        self.data = [0] * 64
        self.origin = 0
        self.lsb = False
        self.fg, self.bg = 0xFFFFFFFF, 0
        self.rop = R.ROP_PATCOPY
        self.src_fg = 0xFFFFFFFF            # DP_SRC_FRGD_CLR (default_state())
        self.mask = 0xFFFFFFFF
        self.cmp = None                     # (CLR_CMP_CNTL, mask, CLR_CMP_CLR_SRC, CLR_CMP_CLR_DST)
        self.clip = SC_ALL                  # (left, top, right, bottom), inclusive
        self.gmc_flags = R.GMC_DEFAULT_FLAGS
        self.after_gmc = []
        self.scale = None                   # BRUSH_SCALE, if written
        self.write_origin = False           # write brush data, colours and BRUSH_Y_X even for a solid brush
        self.src_xy = None                  # SRC_X/SRC_Y, if a ROP reads the memory source
        for k, v in kw.items():
            if not hasattr(self, k):
                raise AttributeError(k)
            setattr(self, k, v)

    @property
    def brush_known(self):
        """Whether BRUSH_Y_X was written, so its value after the line can be checked."""
        return self.brush != R.BRUSH_SOLID_COLOR or self.write_origin

    @property
    def bpp(self):
        return R.DATATYPE_BY_NAME[self.name][1]

    @property
    def dirbits(self):
        return (R.DST_X_LEFT_TO_RIGHT if self.xs > 0 else 0) | (R.DST_Y_TOP_TO_BOTTOM if self.ys > 0 else 0) \
            | (R.DST_Y_MAJOR if self.ymaj else 0)

    @property
    def aliasbits(self):
        return (R.LINE_X_DIR if self.xs > 0 else 0) | (R.LINE_Y_DIR if self.ys > 0 else 0) \
            | (R.LINE_Y_MAJOR if self.ymaj else 0)

    def writes(self):
        dtype = R.DATATYPE_BY_NAME[self.name][0]
        w = []
        if self.setup:
            w.append((R.DP_GUI_MASTER_CNTL, R.gmc(dtype, brush=self.brush, rop=self.rop, flags=self.gmc_flags
                                                  | (R.GMC_BYTE_PIX_ORDER if self.lsb else 0))))
            w += list(self.after_gmc)
            if self.brush != R.BRUSH_SOLID_COLOR or self.write_origin:
                w += [(R.BRUSH_DATA0 + 4 * i, d) for i, d in enumerate(self.data)]
                w += [(R.DP_BRUSH_BKGD_CLR, self.bg), (R.BRUSH_Y_X, self.origin)]
            if self.scale is not None:
                w.append((R.BRUSH_SCALE, self.scale))
            w += [(R.DP_SRC_FRGD_CLR, self.src_fg), (R.DP_BRUSH_FRGD_CLR, self.fg), (R.DP_WRITE_MASK, self.mask)]
            if self.cmp:
                cntl, cmask, csrc, cdst = self.cmp
                w += [(R.CLR_CMP_CLR_SRC, csrc), (R.CLR_CMP_CLR_DST, cdst), (R.CLR_CMP_MASK, cmask),
                      (R.CLR_CMP_CNTL, cntl)]
        pos = (R.DST_Y_X, (self.y & 0xFFFF) << 16 | (self.x & 0xFFFF))
        if self.alias:
            w += [(R.DP_CNTL, self.cntl | (self.dirbits ^ 7)), pos, (R.DP_CNTL_XDIR_YDIR_YMAJOR, self.aliasbits)]
        else:
            w += [(R.DP_CNTL, self.cntl | self.dirbits), pos]
        w += [(R.DST_BRES_ERR, self.err & 0xFFFFFFFF), (R.DST_BRES_INC, self.inc & 0xFFFFFFFF),
              (R.DST_BRES_DEC, self.dec & 0xFFFFFFFF), (self.lnth_reg, self.lnth & 0xFFFFFFFF)]
        return w

    def describe(self):
        d = dict(x=self.x, y=self.y, err=self.err & 0xFFFFFFFF, inc=self.inc & 0xFFFFFFFF,
                 dec=self.dec & 0xFFFFFFFF, lnth=self.lnth, dirs=self.dirbits, cntl=self.cntl)
        if self.brush != R.BRUSH_SOLID_COLOR:
            d.update(brush=self.brush, origin=self.origin, lsb=self.lsb)
        if self.rop != R.ROP_PATCOPY:
            d["rop"] = self.rop
        return d


def ati_line(x, y, dx, dy, **kw):
    """ATI's PIO set-up for a line from (x, y) to (x + dx, y + dy), both ends
    drawn: Y major when |dy| > |dx|, ERR = -major, INC = 2*minor,
    DEC = -2*major, LNTH = major + 1."""
    major, minor = max(abs(dx), abs(dy)), min(abs(dx), abs(dy))
    return Line(x, y, -major, 2 * minor, -2 * major, major + 1, 1 if dx >= 0 else -1, 1 if dy >= 0 else -1,
                abs(dy) > abs(dx), **kw)


# ------------------------------------------------------------ the readings

def _length(L):
    """Pixels the card draws for the length register written."""
    if L.lnth_reg == R.DST_BRES_LNTH_SUB:
        return (L.lnth >> 4) & 0x3FFF
    return L.lnth & 0x3FFF


def walk_card(L):
    """The card: (points, end x, end y, DST_BRES_ERR after, pointer per point)."""
    n = _length(L)
    if n & 0x2000:                          # hypothesis: drawn as nothing, DST left alone
        return [], L.x, L.y, L.err & 0xFFFFF, []
    e, inc, dec = _sext(L.err, 20), _sext(L.inc, 20), _sext(L.dec, 20)
    zero_steps = not (L.cntl & R.BRES_SIGN) or (L.xs < 0 if L.ymaj else L.ys < 0)
    x, y, pts = L.x, L.y, []
    for _ in range(n):
        pts.append((x, y))
        if L.ymaj:
            y += L.ys
        else:
            x += L.xs
        e += inc
        if e > 0 or (e == 0 and zero_steps):
            if L.ymaj:
                x += L.xs
            else:
                y += L.ys
            e += dec
    ptrs = list(range(n))
    if L.cntl & R.DST_LAST_PEL:
        pts.append((x, y))
        ptrs.append(n)
    return pts, x, y, (e + inc) & 0xFFFFF, ptrs


def walk_mame_old(L):
    """MAME before rage128-2d-lines.patch."""
    n = L.lnth & 0xFFFF
    e, inc, dec = _sext(L.err, 18), _sext(L.inc, 18), _sext(L.dec, 18)
    x, y, pts = L.x, L.y, []
    for _ in range(n):
        pts.append((x, y))
        if L.ymaj:
            y += L.ys
        else:
            x += L.xs
        e += inc
        if e >= 0:
            if L.ymaj:
                x += L.xs
            else:
                y += L.ys
            e += dec
    return pts, x, y, e & 0x3FFFF, list(range(n))


def walk_86box(L):
    """86Box: the registers are left alone."""
    n = (L.lnth & 0x3FFF) if L.lnth_reg == R.DST_BRES_LNTH else 0
    e, inc, dec = _sext(L.err, 20), _sext(L.inc, 20), _sext(L.dec, 20)
    zero_pos = (not L.ymaj and L.ys < 0) or (L.ymaj and L.xs < 0)
    x, y, pts = L.x, L.y, []
    for _ in range(n):
        pts.append((x, y))
        if e >= 0 if zero_pos else e > 0:
            if L.ymaj:
                x += L.xs
            else:
                y += L.ys
            e += dec
        e += inc
        if L.ymaj:
            y += L.ys
        else:
            x += L.xs
    return pts, L.x, L.y, L.err & 0xFFFFFFFF, list(range(n))


def _colour_at(data, index, bpp):
    c = 0
    for i in range(bpp):
        o = index * bpp + i
        c |= ((data[o >> 2] >> ((o & 3) * 8)) & 0xFF) << (8 * i)
    return c


def pattern_card(L, state, ptr, x, y):
    """The card: brush colour of the pixel at line pointer ptr (already offset
    by the start in BRUSH_Y_X 20:16), None = not drawn."""
    b, d = L.brush, L.data
    by = (state["brush_yx"] >> 8) & 0x1F

    def byte_bit(byte, i):
        return (byte >> i) & 1 if L.lsb else (byte >> (7 - i)) & 1

    def dword_bit(dw, i):
        return (dw >> i) & 1 if L.lsb else (dw >> ((i & ~7) | (7 - (i & 7)))) & 1

    if b == R.BRUSH_SOLID_COLOR:
        return L.fg
    if b == R.BRUSH_8X8_COLOR:
        return _colour_at(d, (by & 7) * 8 + (ptr & 7), L.bpp)
    if b == R.BRUSH_8X1_COLOR:
        return _colour_at(d, ptr & 7, L.bpp)
    if b == R.BRUSH_1X8_COLOR:
        return _colour_at(d, by & 7, L.bpp)
    if b in (0, 1):
        bit = byte_bit((d[(by & 7) >> 2] >> (((by & 7) & 3) * 8)) & 0xFF, ptr & 7)
    elif b in (2, 3):
        bit = byte_bit(d[0] & 0xFF, ptr & 7)
    elif b in (4, 5):
        bit = byte_bit(d[0] & 0xFF, by & 7)
    elif b in (6, 7):
        bit = dword_bit(d[0], ptr & 31)
    elif b in (8, 9):
        bit = dword_bit(d[by & 31], ptr & 31)
    else:
        raise ValueError(f"brush {b} not modelled on lines")
    if bit:
        return L.fg
    return None if b & 1 else L.bg


def pattern_mame_old(L, state, ptr, x, y):
    if L.brush in (R.BRUSH_32X1_MONO_FG_BG, R.BRUSH_32X1_MONO_FG_LA):
        x = ptr                             # along the line, plus BRUSH_Y_X 4:0
    return R.brush_pixel(L.brush, L.data, state["brush_yx"], x, y, L.lsb, L.fg, L.bg, L.bpp)


def pattern_86box(L, state, ptr, x, y):
    b = L.brush
    if b in (2, 3, 6, 7):
        d = (L.data[0] & 0xFF) * 0x01010101 if b in (2, 3) else L.data[0]
        p = ptr & 31
        bit = (d >> p) & 1 if L.lsb else (d >> (p ^ 7)) & 1
        if bit:
            return L.fg
        return None if b in (3, 7) else L.bg
    if b == R.BRUSH_8X1_COLOR:
        return _colour_at(L.data, ptr & 7, L.bpp)
    return L.fg


def after_card(L, state, n):
    """BRUSH_Y_X 20:16 after a line of n pixels (the DST_LAST_PEL one included)."""
    ptr = (state["brush_yx"] >> 16) & 0x1F
    nxt = state["brush_yx"] & 0x1F
    if L.cntl & R.POLY_LINE:
        if L.brush in (0, 1, 2, 3):
            nxt = (ptr + n) & 7
        elif L.brush in (6, 7, 8, 9):
            nxt = (ptr + n) & 31
        else:
            nxt = 0
    state["brush_yx"] = (state["brush_yx"] & ~0x1F0000) | nxt << 16


def after_86box(L, state, n):
    if L.brush in (2, 3, 6, 7, 11) and L.cntl & R.POLY_LINE:
        ptr = (state["brush_yx"] >> 16) & 0x1F
        state["brush_yx"] = (state["brush_yx"] & ~0x1F0000) | ((ptr + n) & 0x1F) << 16


READINGS = {        # walk, pattern, S from memory?, start pointer from 20:16?, BRUSH_Y_X update
    "card": (walk_card, pattern_card, True, True, after_card),
    "mame-old": (walk_mame_old, pattern_mame_old, False, False, None),
    "86box": (walk_86box, pattern_86box, None, True, after_86box),
}


def new_state(L):
    return {"brush_yx": L.origin & 0x1F1F1F}


def draw_model(reading, L, surface, state):
    """Draw L into surface (a _rage128.Surface) by one reading; state carries
    BRUSH_Y_X between lines. Returns (points, end x, end y, end error)."""
    walk, pattern, src_mem, ptr_start, after = READINGS[reading]
    pts, ex, ey, eerr, ptrs = walk(L)
    left, top, right, bottom = L.clip
    pm = (1 << (8 * L.bpp)) - 1
    start = (state["brush_yx"] >> 16) & 0x1F if ptr_start else 0
    if src_mem and L.src_xy is not None:
        src = surface.get(*L.src_xy)
    elif src_mem is None:
        src = 0                             # 86Box
    else:
        src = L.src_fg
    for (x, y), i in zip(pts, ptrs):
        if x < 0 or y < 0 or x < left or x > right or y < top or y > bottom:
            continue
        o = y * surface.pitch + x * surface.bpp
        if o + surface.bpp > len(surface.data):
            continue
        p = pattern(L, state, start + i, x, y)
        if p is None:
            continue
        d = surface.get(x, y)
        if L.cmp:
            cntl, cmask, csrc, cdst = L.cmp
            if not R.compare_pass(cntl, cmask, csrc, cdst, src, d, L.bpp):
                continue
        v = R.rop3(L.rop, p & pm, src & pm, d, 8 * L.bpp)
        surface.set(x, y, (v & L.mask) | (d & ~L.mask))
    if after and (pts or reading != "card"):
        after(L, state, len(ptrs))
    return pts, ex, ey, eerr


# ------------------------------------------------------------ on the card

def _draw(t, card, name, prefill, lines, pitch_px=PITCH_PX, gaps=None):
    """Write prefill at offset 0, then default_state() and each line's writes,
    waiting for the engine and reading AFTER after each line; flush, read the
    surface back. gaps: extra (register, value) writes before each line.
    Returns (bytes read back, [{name: value} per line])."""
    dtype, bpp = R.DATATYPE_BY_NAME[name]
    t.rig.write_block(card.vram, prefill, 4)
    back = t.rig.read_block(card.vram, len(prefill), 4)
    if back != prefill:
        bad = [o for o in range(0, len(prefill), 4) if back[o:o + 4] != prefill[o:o + 4]]
        t.result("prefill read back", False, dwords_differing=len(bad), first=bad[:16])
        raise RuntimeError(f"VRAM didn't hold the prefill: {len(bad)} of {len(prefill) // 4} dwords "
                           f"differ, first at offset {bad[0]:#x}")
    reads = []
    with t.rig.batch() as b:
        card.queue_writes(b, card.default_state(dtype, pitch_px, 0))
        for k, L in enumerate(lines):
            card.queue_writes(b, list((gaps or {}).get(k, ())) + L.writes())
            card.wait_idle(b)
            reads.append({n: b.read32(card.regs + getattr(R, n)) for n in AFTER})
    card.flush_pixel_cache()
    t.stream_note("image", format=name, pitch=pitch_px * bpp)
    actual = t.rig.read_block(card.vram, len(prefill), 4)
    return actual, [{n: r.value for n, r in rd.items()} for rd in reads]


def _observe(prefill, actual, pitch_bytes, bpp):
    """Pixels that changed: (count, [(x, y), ...] up to OBSERVE_LIMIT)."""
    out, n = [], 0
    for o in range(0, len(prefill) - bpp + 1, bpp):
        if prefill[o:o + bpp] != actual[o:o + bpp]:
            n += 1
            if len(out) < OBSERVE_LIMIT:
                y, x = divmod(o, pitch_bytes)
                out.append((x // bpp, y))
    return n, out


def _points(pts):
    """Points as one compact string for results.jsonl: "x,y x,y ..."."""
    return " ".join(f"{x},{y}" for x, y in pts)


def run_lines(t, card, lines, prefill=None, pitch_px=PITCH_PX, rows=ROWS, gaps=None, log_points=True):
    """Draw lines (all at the first line's depth), check against the MAME
    reading, log what was seen and which readings fit. Returns
    (actual bytes, reads, {reading: (expected Surface, [walk per line])})."""
    name = lines[0].name
    bpp = lines[0].bpp
    pitch = pitch_px * bpp
    if prefill is None:
        prefill = bytes(t.rng.getrandbits(8) for _ in range(pitch * rows))
    actual, reads = _draw(t, card, name, prefill, lines, pitch_px, gaps)

    models = {}
    for reading in READINGS:
        surface = R.Surface(prefill, pitch, bpp)
        state = new_state(lines[0])
        walks = []
        for L in lines:
            if L.setup and L is not lines[0]:
                state = new_state(L)
            walks.append(draw_model(reading, L, surface, state) + (dict(state),))
        models[reading] = (surface, walks)

    exp, walks = models["card"]
    inputs = dict(lines=[L.describe() for L in lines])
    R.check_pixels(t, exp, actual, inputs)
    for k, (L, rd, (pts, ex, ey, eerr, st)) in enumerate(zip(lines, reads, walks)):
        tag = f"line {k}: " if len(lines) > 1 else ""
        t.check(f"{tag}DST_X after", expected=ex & 0x3FFF, actual=rd["DST_X"], inputs=inputs)
        t.check(f"{tag}DST_Y after", expected=ey & 0x3FFF, actual=rd["DST_Y"], inputs=inputs)
        t.check(f"{tag}DST_BRES_ERR after", expected=eerr, actual=rd["DST_BRES_ERR"], inputs=inputs)
        lnth = ((L.lnth >> 4) if L.lnth_reg == R.DST_BRES_LNTH_SUB else L.lnth) & 0x3FFF
        t.check(f"{tag}DST_BRES_LNTH after", expected=lnth, actual=rd["DST_BRES_LNTH"], inputs=inputs)
        if L.brush_known:
            t.check(f"{tag}BRUSH_Y_X after", expected=st["brush_yx"], actual=rd["BRUSH_Y_X"], inputs=inputs)
        t.result(f"{tag}registers after", rd)

    n, seen = _observe(prefill, actual, pitch, bpp)
    fits = [r for r, (s, _) in models.items() if bytes(s.data) == bytes(actual)]
    reg_fits = [r for r, (_, w) in models.items()
                if all((ex & 0x3FFF, ey & 0x3FFF) == (rd["DST_X"], rd["DST_Y"])
                       for (_, ex, ey, _, _), rd in zip(w, reads))]
    t.result("fits", fits, position_fits=reg_fits, changed=n)
    if log_points:
        t.result("changed pixels", _points(seen), truncated=n > len(seen))
        for r, (_, w) in models.items():
            if r not in fits:
                t.result(f"{r} points", _points(p for wk in w for p in wk[0][:OBSERVE_LIMIT]))
    return actual, reads, models


# ------------------------------------------------------------ VRAM checks

def _vram_check(t):
    """64 KiB at offset 0 (where every drawing case works) and 16 KiB at 8 MiB,
    written and read back at once, then again after 200 ms."""
    card = R.card_for(t)
    blocks = [(0, 0x10000), (0x80_0000, 0x4000)]
    data = [bytes(t.rng.getrandbits(8) for _ in range(n)) for _, n in blocks]
    for (off, _), d in zip(blocks, data):
        t.rig.write_block(card.vram + off, d, 4)
    for when in ("at once", "after 200 ms"):
        if when != "at once":
            t.rig.delay(200_000)
        for (off, n), d in zip(blocks, data):
            back = t.rig.read_block(card.vram + off, n, 4)
            if not t.check(f"{n:#x} bytes at {off:#x}, {when}", expected=d, actual=back):
                bad = [o for o in range(0, n, 4) if back[o:o + 4] != d[o:o + 4]]
                t.result(f"{off:#x} {when}: dwords differing", len(bad), first=bad[:16])


@test(requires=RAGE128_GL, seed=1)
def r128_line_vram_0(t):
    """VRAM check before anything in this file draws (_vram_check())."""
    _vram_check(t)


# ------------------------------------------------------------ register readback

# Plain writes. The LNTH writes draw a line: flat (ERR -1, INC 0, DEC 0) from
# (100, 100) to the right, under ROP D with write mask 0 and a 1-pixel main
# scissor at (0, 0), so nothing changes.
# The card (runs 20261214-074103 and -074244); MAME keeps all 32 bits.
READBACK = {
    "DST_BRES_ERR": 0x000FFFFF,
    "DST_BRES_INC": 0x000FFFFF,
    "DST_BRES_DEC": 0x000FFFFF,
    "DST_BRES_LNTH": 0x00003FFF,
    "DST_BRES_LNTH_SUB": 0x0003FFFF,
    "DP_CNTL_XDIR_YDIR_YMAJOR": R.LINE_X_DIR | R.LINE_Y_DIR | R.LINE_Y_MAJOR,
    "BRUSH_Y_X": 0x001F1F1F,
    "BRUSH_SCALE": 0x0000FFFF,
}

HARMLESS = [
    (R.DP_GUI_MASTER_CNTL, R.gmc(6, rop=0xAA, flags=R.GMC_CLR_CMP_CNTL_DIS | R.GMC_AUX_CLIP_DIS
                                | R.GMC_DST_CLIPPING)),
    (R.SC_TOP_LEFT, 0),
    (R.SC_BOTTOM_RIGHT, 0),
    (R.DP_WRITE_MASK, 0),
    (R.DP_CNTL, R.DST_X_LEFT_TO_RIGHT | R.DST_Y_TOP_TO_BOTTOM),
    (R.DST_Y_X, 100 << 16 | 100),
    (R.DST_BRES_ERR, 0xFFFFFFFF),
    (R.DST_BRES_INC, 0),
    (R.DST_BRES_DEC, 0),
]


@test(requires=RAGE128_GL, cases=list(READBACK), seed=1)
def r128_line_regs(t, case):
    """Write 0, all ones and two random values to one register (after
    HARMLESS, waiting for the engine after each write) and read it back.
    Expected: the card (READBACK). The register is left at 0."""
    card = R.card_for(t)
    reg = getattr(R, case)
    values = [0, 0xFFFFFFFF, t.rng.getrandbits(32), t.rng.getrandbits(32)]
    with t.rig.batch() as b:
        card.queue_writes(b, HARMLESS)
        reads = []
        for v in values:
            card.queue_writes(b, [(reg, v)])
            card.wait_idle(b)
            reads.append(b.read32(card.regs + reg))
        card.queue_writes(b, [(reg, 0)])
        card.wait_idle(b)
    for v, r in zip(values, reads):
        t.check(f"{case} after writing {v:#010x}", expected=v & READBACK[case], actual=r.value)
    t.result("read back", [r.value for r in reads], written=values)


@test(requires=RAGE128_GL, seed=2)
def r128_line_vram_1(t):
    """VRAM check after r128_line_regs (whose LNTH writes draw lines that
    should change nothing)."""
    _vram_check(t)


# ------------------------------------------------------------ DP_CNTL views

def _dp_cntl_cases(t):
    return [f"{kind}-{i}" for kind in ("cntl", "alias", "gmc") for i in range(4)]


DP_CNTL_BITS = 0x000381FF       # the bits DP_CNTL keeps (rage128_2d.py)


def _alias_of(cntl):
    return ((cntl & 1) << 31) | ((cntl >> 1 & 1) << 15) | (cntl & 4)


def _cntl_of(alias):
    return (alias >> 31 & 1) | (alias >> 15 & 1) << 1 | (alias & 4)


@test(requires=RAGE128_GL, cases=_dp_cntl_cases, seed=1)
def r128_line_dp_cntl(t, case):
    """DP_CNTL and DP_CNTL_XDIR_YDIR_YMAJOR. cntl: a random DP_CNTL, then both
    read (expected: the alias shows bits 0-2). alias: a random DP_CNTL, then a
    random alias write, then both read (expected: DP_CNTL bits 0-2 from the
    alias, its other bits kept). gmc: a random DP_CNTL, then a random GMC
    write, then DP_CNTL read (expected: the card, which sets bits 0, 1 and
    15, as 86Box does; MAME leaves DP_CNTL alone). Nothing draws."""
    card = R.card_for(t)
    kind = case.split("-")[0]
    c, a, g = (t.rng.getrandbits(32) for _ in range(3))
    writes = [(R.DP_CNTL, c)]
    if kind == "alias":
        writes.append((R.DP_CNTL_XDIR_YDIR_YMAJOR, a))
    elif kind == "gmc":
        writes.append((R.DP_GUI_MASTER_CNTL, g))
    with t.rig.batch() as b:
        card.queue_writes(b, writes)
        card.wait_idle(b)
        cntl = b.read32(card.regs + R.DP_CNTL)
        alias = b.read32(card.regs + R.DP_CNTL_XDIR_YDIR_YMAJOR)
        card.queue_writes(b, card.default_state(6))
        card.wait_idle(b)
    exp = c & DP_CNTL_BITS
    if kind == "alias":
        exp = (exp & ~7) | _cntl_of(a)
    elif kind == "gmc":
        exp |= R.DST_X_LEFT_TO_RIGHT | R.DST_Y_TOP_TO_BOTTOM | R.POLY_LINE
    inputs = dict(dp_cntl=c, alias=a if kind == "alias" else None, gmc=g if kind == "gmc" else None)
    t.check("DP_CNTL", expected=exp, actual=cntl.value, inputs=inputs)
    t.check("DP_CNTL_XDIR_YDIR_YMAJOR", expected=_alias_of(exp), actual=alias.value, inputs=inputs)
    t.result("read back", dict(DP_CNTL=cntl.value, DP_CNTL_XDIR_YDIR_YMAJOR=alias.value), **inputs)


@test(requires=RAGE128_GL, seed=3)
def r128_line_vram_2(t):
    """VRAM check after r128_line_dp_cntl (random DP_CNTL and GMC writes)."""
    _vram_check(t)


# ------------------------------------------------------------ octants

OCTANTS = {      # name: (xs, ys, ymaj); r/l = right/left, d/u = down/up, x/y = major axis
    "rdx": (1, 1, False), "rux": (1, -1, False), "ldx": (-1, 1, False), "lux": (-1, -1, False),
    "rdy": (1, 1, True), "ruy": (1, -1, True), "ldy": (-1, 1, True), "luy": (-1, -1, True),
}
SLOPES = ("flat", "diag", "rand1", "rand2", "tie", "tie-sign", "tie2", "dp")


def _octant_line(rng, octant, slope):
    xs, ys, ymaj = OCTANTS[octant]
    if slope == "flat":
        major, minor = 30, 0
    elif slope == "diag":
        major = minor = 24
    elif slope in ("tie", "tie-sign"):
        major, minor = 16, 4            # error -16, -8, 0: a zero error at the third pixel
    elif slope == "tie2":
        major, minor = 20, 10           # error -20, 0
    else:
        major = rng.randrange(20, 50)
        minor = rng.randrange(1, major)
    dx, dy = (minor, major) if ymaj else (major, minor)
    kw = {}
    if slope == "tie-sign":
        kw["cntl"] = R.BRES_SIGN
    if slope == "dp":
        kw["alias"] = False
    return ati_line(*CENTRE, xs * dx, ys * dy, **kw)


@test(requires=RAGE128_GL, cases=[f"{o}-{s}" for o in OCTANTS for s in SLOPES], seed=1)
def r128_line_octants(t, case):
    """A solid PATCOPY line with ATI's set-up from the middle of the surface:
    OCTANT-SLOPE. OCTANT: r/l right/left, d/u down/up, x/y the major axis.
    SLOPE: flat (minor 0), diag (45 degrees), rand1/rand2, tie (major 16,
    minor 4: a zero error comes up), tie-sign (the same with DP_CNTL BRES_SIGN
    set), tie2 (major 20, minor 10), dp (random, directions written to DP_CNTL
    instead of the alias). Expected: the MAME reading."""
    card = R.card_for(t)
    octant, slope = case.split("-", 1)
    L = _octant_line(t.rng, octant, slope)
    L.fg = R.random_colour(t.rng, 4)
    run_lines(t, card, [L])


# ------------------------------------------------------------ reverse

def _reverse_cases(t):
    cases = [f"{s}-{m}-{q}" for s in ("tie", "rand") for m in ("x", "y") for q in ("rd", "ru")]
    return cases + [f"tie-{m}-{q}-sign" for m in ("x", "y") for q in ("rd", "ru")]


@test(requires=RAGE128_GL, cases=_reverse_cases, seed=1)
def r128_line_reverse(t, case):
    """A line from P to Q, then (on a fresh copy of the same prefill) its
    reverse from Q to P, both with ATI's set-up: SLOPE-MAJOR-QUADRANT, SLOPE
    tie (major 16, minor 4) or rand, QUADRANT of the first line rd
    (right/down) or ru (right/up); -sign with BRES_SIGN set for both. Both
    are checked against the card reading; results say whether the two lines
    covered the same pixels (with BRES_SIGN clear they don't at zero-error
    ties, run 20261214-075137; with it set they should)."""
    card = R.card_for(t)
    slope, major_axis, quad = case.split("-")[:3]
    cntl = R.BRES_SIGN if case.endswith("-sign") else 0
    rng = t.rng
    if slope == "tie":
        major, minor = 16, 4
    else:
        major = rng.randrange(20, 50)
        minor = rng.randrange(1, major)
    dx, dy = (minor, major) if major_axis == "y" else (major, minor)
    if quad == "ru":
        dy = -dy
    px, py = CENTRE[0] - dx // 2, CENTRE[1] - dy // 2
    colour = R.random_colour(rng, 4)
    prefill = bytes(rng.getrandbits(8) for _ in range(PITCH_PX * 4 * ROWS))
    fwd = ati_line(px, py, dx, dy, fg=colour, cntl=cntl)
    rev = ati_line(px + dx, py + dy, -dx, -dy, fg=colour, cntl=cntl)
    a1, _, m1 = run_lines(t, card, [fwd], prefill=prefill, log_points=False)
    a2, _, m2 = run_lines(t, card, [rev], prefill=prefill, log_points=False)
    pitch = PITCH_PX * 4
    s1 = set(_observe(prefill, a1, pitch, 4)[1])
    s2 = set(_observe(prefill, a2, pitch, 4)[1])
    t.result("same pixels", s1 == s2, forward_only=_points(sorted(s1 - s2)),
             reverse_only=_points(sorted(s2 - s1)))
    for r in READINGS:
        same = set(m1[r][1][0][0]) == set(m2[r][1][0][0])
        t.result(f"{r}: same pixels", same)


# ------------------------------------------------------------ free-form

@test(requires=RAGE128_GL, cases=[f"rand{i}" for i in range(16)], seed=2)
def r128_line_free(t, case):
    """ERR/INC/DEC that ATI's set-up wouldn't write but that keep to the
    ranges whose behaviour is known: ERR -64..-1, INC 0..40, DEC from -64 up
    to -INC, 30 pixels from the middle of the surface in a random octant,
    BRES_SIGN random. Expected: the card reading."""
    card = R.card_for(t)
    rng = t.rng
    xs, ys, ymaj = OCTANTS[rng.choice(list(OCTANTS))]
    err, inc = rng.randrange(-64, 0), rng.randrange(0, 41)
    dec = rng.randrange(-64, -inc + 1) if inc < 64 else -inc
    L = Line(*CENTRE, err, inc, dec, 30, xs, ys, ymaj, fg=R.random_colour(rng, 4),
             cntl=R.BRES_SIGN if rng.getrandbits(1) else 0)
    run_lines(t, card, [L])


# ------------------------------------------------------------ length

LENGTH_CASES = ["n0", "n1", "n2", "n5", "n0-lastpel", "n1-lastpel", "n2-lastpel", "n5-lastpel",
                "sub5", "sub5-lastpel", "n5-poly", "n5-sign", "n5-bit16", "n5-bit31",
                "sub80", "sub5f", "sub80-lastpel", "sub10000"]


@test(requires=RAGE128_GL, cases=LENGTH_CASES, seed=1)
def r128_line_length(t, case):
    """A flat line to the right from (8, 20) (ERR -1, INC 0, DEC 0, so no minor
    steps either way): nN LNTH N; -lastpel with DST_LAST_PEL set; subV
    through DST_BRES_LNTH_SUB = 0xV (1/16 pixel: 0x5 none, 0x80 and 0x5F five,
    0x10000 4096); -poly POLY_LINE set, -sign BRES_SIGN set; -bit16 LNTH
    0x10005, -bit31 0x80000005. Expected: the card reading."""
    card = R.card_for(t)
    parts = case.split("-")
    n = int(parts[0][1:]) if parts[0].startswith("n") else int(parts[0][3:], 16)
    cntl = 0
    if "lastpel" in parts:
        cntl |= R.DST_LAST_PEL
    if "poly" in parts:
        cntl |= R.POLY_LINE
    if "sign" in parts:
        cntl |= R.BRES_SIGN
    if "bit16" in parts:
        n |= 0x10000
    if "bit31" in parts:
        n |= 0x80000000
    L = Line(8, 20, -1, 0, 0, n, 1, 1, False, cntl=cntl, fg=R.random_colour(t.rng, 4),
             lnth_reg=R.DST_BRES_LNTH_SUB if case.startswith("sub") else R.DST_BRES_LNTH)
    run_lines(t, card, [L])


@test(requires=RAGE128_GL, cases=["0x1005", "0x1fff", "0x2005", "0x3fff", "0x4005"], seed=1)
def r128_line_long(t, case):
    """How long lines get. At 8 bpp on a 128x64 surface (8 KiB), a flat line
    to the right from (0, 0) under the default scissor (0-0x1FFF): pixels
    0-8190 of row 0 cover the rows that follow in memory. (Run 20261214-075137
    used a 0x3FFF scissor, which is -1 as a 14-bit value, and drew nothing.)
    Expected: the card reading: LNTH bits 13:0, so 0x4005 draws 5 pixels; and
    the hypothesis that 0x2000-0x3FFF draw nothing and leave DST_X alone
    (0x2005 did on that run)."""
    card = R.card_for(t)
    L = Line(0, 0, -1, 0, 0, int(case, 16), 1, 1, False, name="8bpp", fg=0x5A)
    run_lines(t, card, [L], rows=64, log_points=False)


# ------------------------------------------------------------ pixels

PIXEL_CASES = ["8bpp-0", "8bpp-1", "argb1555-0", "argb1555-1", "rgb565-0", "rgb565-1",
               "rop-xor", "rop-notd", "rop-srccopy", "rop-srcinvert", "mask", "cmp-eq", "cmp-ne",
               "clip", "clip-negx", "clip-negy"]


@test(requires=RAGE128_GL, cases=PIXEL_CASES, seed=1)
def r128_line_pixel(t, case):
    """What a line pixel is. DEPTH-N: a random ATI line at 8/15/16 bpp.
    rop-xor 0x5A (P^D), rop-notd 0x55 (~D), rop-srccopy 0xCC and rop-srcinvert
    0x66 (S, S^D) with a memory source (GMC), SRC_Y_X at (5, 5) and a random
    DP_SRC_FRGD_CLR: S is the memory pixel at (5, 5) on the card (MAME took
    DP_SRC_FRGD_CLR, 86Box uses 0). mask: a random write mask. cmp-eq/cmp-ne: a
    two-colour prefill and a destination compare against one of them. clip:
    a line through a main scissor rectangle. clip-negx/-negy: lines starting
    at x = -6 or y = -6 with the default scissor (MAME draws no negative
    coordinates). Expected: the card reading."""
    card = R.card_for(t)
    rng = t.rng
    kind = case.split("-")[0]
    prefill = None
    if kind in R.DATATYPE_BY_NAME:
        name = kind
        o = OCTANTS[rng.choice(list(OCTANTS))]
        major, minor = rng.randrange(20, 50), rng.randrange(0, 20)
        dx, dy = (minor, major) if o[2] else (major, minor)
        L = ati_line(*CENTRE, o[0] * dx, o[1] * dy, name=name, fg=R.random_colour(rng, R.DATATYPE_BY_NAME[name][1]))
        run_lines(t, card, [L])
        return

    L = ati_line(30, 40, 70, 30, fg=R.random_colour(rng, 4))
    if kind == "rop":
        L.rop = {"xor": 0x5A, "notd": 0x55, "srccopy": 0xCC, "srcinvert": 0x66}[case.split("-")[1]]
        L.src_fg = R.random_colour(rng, 4)
        L.after_gmc = [(R.SRC_Y_X, 5 << 16 | 5)]
        L.src_xy = (5, 5)
    elif kind == "mask":
        L.mask = rng.getrandbits(32)
        L.gmc_flags = R.GMC_CLR_CMP_CNTL_DIS | R.GMC_AUX_CLIP_DIS
    elif kind == "cmp":
        a, b = R.random_colour(rng, 4), R.random_colour(rng, 4)
        prefill = b"".join(rng.choice((a, b)).to_bytes(4, "little") for _ in range(PITCH_PX * ROWS))
        fn = R.CMP_EQ if case == "cmp-eq" else R.CMP_NE
        L.cmp = (fn << 8 | R.CLR_CMP_SRC_DEST, 0xFFFFFFFF, 0, a)
        L.gmc_flags = R.GMC_AUX_CLIP_DIS | R.GMC_WR_MSK_DIS
    elif case == "clip":
        L = ati_line(10, 40, 100, 40, fg=L.fg, clip=(40, 50, 90, 70),
                     gmc_flags=R.GMC_DEFAULT_FLAGS | R.GMC_DST_CLIPPING,
                     after_gmc=[(R.SC_TOP_LEFT, 50 << 16 | 40), (R.SC_BOTTOM_RIGHT, 70 << 16 | 90)])
    elif case == "clip-negx":
        L = ati_line(-6, 20, 30, 10, fg=L.fg)
    elif case == "clip-negy":
        L = ati_line(20, -6, 10, 30, fg=L.fg)
    run_lines(t, card, [L], prefill=prefill)
    if kind == "rop":
        t.result("colours", dict(fg=L.fg, src=L.src_fg))


# ------------------------------------------------------------ patterns

LINE_BRUSHES = {
    0: "8x8 mono", 1: "8x8 mono la", 2: "8x1 mono", 3: "8x1 mono la", 4: "1x8 mono", 5: "1x8 mono la",
    6: "32x1 mono", 7: "32x1 mono la", 8: "32x32 mono", 9: "32x32 mono la", 10: "8x8 colour",
    11: "8x1 colour", 12: "1x8 colour", 13: "solid",
}


def _pattern_cases(t):
    cases = [f"b{b}-{o}" for b in LINE_BRUSHES for o in ("p0", "ptr", "org")]
    cases += ["b2-ptr-lsb", "b6-ptr-lsb", "b2-ptr-ydiag", "b6-ptr-ydiag", "b11-ptr-ydiag"]
    cases += [f"b{b}-{p}" for b in (2, 6, 11) for p in ("poly", "nopoly")]
    cases += ["b6-scale2", "b6-scale-start"]
    cases += [f"b{b}-poly" for b in (0, 1, 4, 8, 10, 12, 13)] + ["b11-polyx"]
    cases += ["b6-ptr-lastpel", "b11-ptr-lastpel", "b6-poly-lastpel"]
    return cases


def _classify(L, value):
    """F foreground, B background, 0-7 / 0-63 a colour brush pixel, ? other."""
    if value == L.fg & ((1 << (8 * L.bpp)) - 1):
        return "F"
    if L.brush in (0, 2, 4, 6, 8) and value == L.bg & ((1 << (8 * L.bpp)) - 1):
        return "B"
    if L.brush in (10, 11, 12):
        for i in range(64):
            if value == _colour_at(L.data, i, L.bpp):
                return chr(ord("0") + i) if i < 10 else chr(ord("a") + i - 10) if i < 36 else "#"
    return "?"


@test(requires=RAGE128_GL, cases=_pattern_cases, seed=1)
def r128_line_pattern(t, case):
    """Brushes on lines, PATCOPY at 32 bpp, 64 random BRUSH_DATA dwords and
    random colours: bB-ORIGIN[-VARIANT] for brush code B. Lines are flat, 40
    pixels to the right from (6, 10), unless -ydiag (Y major, down and left).
    ORIGIN: p0 BRUSH_Y_X 0; ptr bits 20:16 only (the guide's line pattern
    pointer, not a multiple of 8); org bits 4:0 and 12:8 only. -lsb: LSB first
    (BYTE_PIX_ORDER). poly/nopoly: two 13-pixel lines (rows 10 and 30) with
    POLY_LINE set or clear, the second without a GMC or brush write, BRUSH_Y_X
    read after each (polyx, and poly for codes other than 2/6/11, also set
    BRUSH_X and BRUSH_Y, so a reload from BRUSH_X shows). scale2/scale-start:
    BRUSH_SCALE 0x02 and 0x0103 (the manual: 3D lines only). Results log each line's pixels as classes (F
    foreground, B background, . unchanged, digits/letters a colour brush
    pixel) for the card and every reading. -lastpel: DST_LAST_PEL set (the
    extra pixel takes pointer position LNTH and counts for POLY_LINE).
    Expected: the card reading."""
    card = R.card_for(t)
    rng = t.rng
    parts = case.split("-")
    brush = int(parts[0][1:])
    variant = parts[1]
    data = [rng.getrandbits(32) for _ in range(64)]
    fg, bg = R.random_colour(rng, 4), R.random_colour(rng, 4)
    ptr = rng.choice([v for v in range(1, 32) if v & 7])
    ox, oy = rng.choice([v for v in range(1, 32) if v & 7]), rng.choice([v for v in range(1, 32) if v & 7])
    origin = {"p0": 0, "ptr": ptr << 16, "org": ox | oy << 8, "poly": ptr << 16, "nopoly": ptr << 16,
              "polyx": ptr << 16, "scale2": 0, "scale": ptr << 16}[variant]
    if variant == "polyx" or (variant == "poly" and brush not in (2, 6, 11)):
        origin |= ox | oy << 8              # a BRUSH_X for the reload to show
        variant = "poly"
    kw = dict(brush=brush, data=data, origin=origin, fg=fg, bg=bg, lsb="lsb" in parts, write_origin=True,
              cntl=R.DST_LAST_PEL if "lastpel" in parts else 0)
    if variant == "scale2":
        kw["scale"] = 0x02
    elif variant == "scale":
        kw["scale"] = 0x0103
    if "ydiag" in parts:
        lines = [ati_line(90, 10, -rng.randrange(5, 20), 40, **kw)]
    elif variant in ("poly", "nopoly"):
        kw["cntl"] |= R.POLY_LINE if variant == "poly" else 0
        first = ati_line(6, 10, 12, 0, alias=False, **kw)
        second = ati_line(6, 30, 12, 0, alias=False, setup=False, **kw)
        lines = [first, second]
    else:
        lines = [ati_line(6, 10, 39, 0, **kw)]
    prefill = bytes(rng.getrandbits(8) for _ in range(PITCH_PX * 4 * ROWS))
    actual, reads, models = run_lines(t, card, lines, prefill=prefill, log_points=False)

    got = R.Surface(actual, PITCH_PX * 4, 4)
    before = R.Surface(prefill, PITCH_PX * 4, 4)
    for k, L in enumerate(lines):
        pts = models["card"][1][k][0]
        seen = "".join("." if got.get(x, y) == before.get(x, y) else _classify(L, got.get(x, y)) for x, y in pts)
        model_strings = {}
        for r, (surface, walks) in models.items():
            model_strings[r] = "".join("." if surface.get(x, y) == before.get(x, y)
                                       else _classify(L, surface.get(x, y)) for x, y in walks[k][0])
        t.result(f"line {k} pattern", seen, **model_strings,
                 brush_y_x_after=reads[k]["BRUSH_Y_X"], data0=data[0], data1=data[1])
