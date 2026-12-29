"""Rage 128 GL: the 2D scaler, started by direct register writes with the CCE off (step 4a).

Mac OS X draws its ARGB cursor this way. The CCE's SCALING packet comes down to the same registers: its handler in the Mac microcode (words 139-149) writes the eleven
dwords to 0x1CA0, 0x1C9C, 0x1A08, 0x1A20, 0x1998, 0x199C, 0x19D8, 0x19A0, 0x19A4, 0x19B0 and 0x19B4, and the last one starts it. So what's found here holds for the
packet, which Mac OS 9 shows RAVE's pictures with, and what rage128_cce_2d.py found holds here. The packet never writes SCALE_SRC_HEIGHT_WIDTH, SCALE_HACC and
SCALE_VACC: what those do is the first thing to know.

  r128_scaler_copy     one to one; each register that might matter changed on its own: does the picture change?
  r128_scaler_walk     which texel each pixel shows: SCALE_HACC and SCALE_VACC, 0x19D8, the increments, their low bits, signs and widths
  r128_scaler_address  where the texels are in memory: SCALE_PITCH's units and upper bits, SCALE_OFFSET_0's low bits and tile bits
  r128_scaler_edge     a source smaller than what is walked (SCALE_SRC_HEIGHT_WIDTH)
  r128_scaler_filter   the bilinear filter: its rounding and order; r128_scaler_weight its weights alone
  r128_scaler_context  what the 3D engine's texture registers, as 3D drawing may leave them, do to the filter
  r128_scaler_format   the sixteen source datatypes
  r128_scaler_palette  when a palette has to be loaded, and what destroys it
  r128_scaler_yuv      4:2:2 sources: which chroma a pixel gets, and what the filter does to it
  r128_scaler_blend    what switches blending on, whether the texel's alpha counts, and some pairs of factors
  r128_scaler_cursor   Mac OS X's colour cursor, which gets its blend enable through TEX_CNTL
  r128_scaler_dst      destination formats: how channels are shortened, rounding, dithering
  r128_scaler_key      the 2D compare, the 3D colour key, the alpha mask
  r128_scaler_clip     scissors, places left of and above the surface, directions, ROPs, the write mask, empty sizes
  r128_scaler_again    a second rectangle without setting everything again, and the registers before and after
  r128_scaler_regs     which bits read back, with SCALE_3D_FN 0 and 1, and which other registers a write changes, the 3D engine's texture registers among them
  r128_scaler_hang     bits of 0x19D8 that aren't part of a start. Last, since some hang the engine

What runs 20261228-081447, -082859, -083616, -094320 and -094326 say. card() has all of it:

  - It's the 3D engine's texture unit walking a rectangle: the same texel formats, 4-bit filter weights, combiner (0x1A08, function 0 being the texel), blending, alpha test, colour key, alpha
    mask and dithering, with the same enable bits in TEX_CNTL_C and SCALE_3D_CNTL. Alpha is FF unless SCALE_3D_CNTL bit 30 is set, so a cursor needs that bit and TEX_CNTL_C bit 9 to blend.
  - It shares registers with it: SCALE_OFFSET_0 is PRIM_TEX_0_OFFSET_C without its tile bits, which writing it clears; 0x1A08 is PRIM_TEXTURE_COMBINE_CNTL_C; TEX_CNTL (0x1800) is TEX_CNTL_C; SCALE_3D_DATATYPE's bits 9:0 are 25:16 of
    PRIM_TEX_CNTL_C and its bits 25:16 those of SEC_TEX_CNTL_C. 3:0 is the datatype, 9:8 the palette's format (0 RGB565, 1 ARGB1555, 2 ARGB4444).
  - The accumulators have 28 bits, 12.16, of which the vertical walk uses 27; the increments all 32, 16.16, low bits included. 0x19D8 is another way to write both accumulators, in halves: X in 12:0, Y in
    27:16. Whichever is written last counts. A second rectangle starts from the same texel again, though what reads back has moved on.
  - SCALE_SRC_HEIGHT_WIDTH (width 11:0, height 26:16) is where the walk stops: past it the last texel repeats. The place is unsigned, so left of the source is the last texel too. 0: no end.
  - SCALE_PITCH counts 8 texels, in 8:0. Its bits 31:30 double (1) or quadruple (2) it, but 0x19D8 has the same two bits and overwrites them. 20:17 choose another offset register: 1 is
    PRIM_TEX_1_OFFSET_C. The offset has 26 bits, and may be any texel's address.
  - Tiled sources only work through the 3D engine's offset registers: bit 31 of PRIM_TEX_0_OFFSET_C, written after SCALE_OFFSET_0, gives the 2D engine's tiles. Bit 30 alone does nothing.
  - 4:2:2: luma and each texel's own pair's chroma are blended first, then converted.
  - The palette's memory holds texels too. Loaded while SCALE_3D_DATATYPE isn't a palette format it's lost, and pixels show texels of earlier pictures. Drawing from another format in between
    overwrites part of it.
  - 8 bpp destinations (datatype 2) get red. 24 bpp ones work, but scissors count bytes there.
  - The 2D source compare looks at the pixel itself if the rectangle starts at an even pixel, else at the other one of the pair. The 3D key and the alpha mask always at the right one.
  - The walk goes on under scissors and left of the surface. Bottom to top works, right to left hangs, and so does a start with bit 28 set. The brush, ROPs and the write mask work, the source scissor
    doesn't.
  - SCALE_3D_FN 0 makes the last write a plain blit, and 2 draws a gradient.
  - What 3D drawing leaves in PRIM_TEX_CNTL_C counts in one way: with wrap mode 3 (border) for T, bits 12:11, the filter takes PRIM_TEXTURE_BORDER_COLOR_C for the upper row's texels from half a texel down
    on, everywhere and not only at the source's edge. No other bit of 15:1 does anything, nor do TEX_SIZE_PITCH_C and CONSTANT_COLOR_C. So every case writes these registers: in the first two runs
    r128_scaler_copy's texture-regs case had left them full of ones for all that came after it.

Not known: what the first column goes by in a filtered rectangle that starts at an odd pixel, under the 2D source compare. Unfiltered it's the last pixel but one, or the last, of the row before (the other
half of its pair).

Checked is all of that. "fits": the readings with the pixels each gets wrong, best first. Every picture is kept.

A surface is 64x64 pixels at offset 0 unless a case needs more, random to begin with, with the default scissor cut to it. The source is at 512 KB. For the walk it holds its
own coordinates.
"""
import importlib.util
import os
import random
import struct

from pcipoke import AgentError
from pcipoke.testing import test


def _sibling(name):
    path = os.path.join(os.path.dirname(os.path.abspath(__file__)), name + ".py")
    spec = importlib.util.spec_from_file_location(f"pcipoke_dt_{name}", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


C = _sibling("_rage128_cce")
X = C.models_from("rage128_3d_pipe")
T, S, R = X.T, X.S, C.R
P = S.P                                 # rage128_cce_2d.py
REGISTER_NAMES = R.REGISTER_NAMES       # for tools/compare.py
RAGE128_GL = C.RAGE128_GL

SCALE_SRC_HEIGHT_WIDTH = 0x1994
SCALE_OFFSET_0 = 0x1998
SCALE_PITCH = 0x199C
SCALE_X_INC = 0x19A0
SCALE_Y_INC = 0x19A4
SCALE_HACC = 0x19A8
SCALE_VACC = 0x19AC
SCALE_DST_X_Y = 0x19B0
SCALE_DST_HEIGHT_WIDTH = 0x19B4         # writing it draws
SCALE_START = 0x19D8                    # no known name; the packet's dword 6, a start in half texels
TEX_CNTL = 0x1800                       # another address of TEX_CNTL_C
SCALE_COMBINE = 0x1A08                  # no known name; the packet's dword 2
SCALE_3D_DATATYPE = 0x1A20
CLR_CMP_CLR_3D, CLR_CMP_MSK_3D = 0x1A24, 0x1A28
SCALE_3D_CNTL, MISC_3D, TEX_CNTL_C = S.SCALE_3D_CNTL, S.MISC_3D, S.TEX_CNTL_C
NAMED = {n: globals()[n] for n in ("SCALE_SRC_HEIGHT_WIDTH", "SCALE_OFFSET_0", "SCALE_PITCH", "SCALE_X_INC", "SCALE_Y_INC", "SCALE_HACC", "SCALE_VACC", "SCALE_DST_X_Y",
                                   "SCALE_DST_HEIGHT_WIDTH", "SCALE_START", "SCALE_COMBINE", "SCALE_3D_DATATYPE", "SCALE_3D_CNTL", "TEX_CNTL_C", "TEX_CNTL")}
R.NAMES.update(S.R.NAMES)
R.NAMES.update({reg: name for name, reg in NAMED.items()})
R.NAMES[MISC_3D] = "MISC_3D_STATE_CNTL_REG"

SOURCE = 0x80000
ONE = 1 << 16                           # a texel, in the accumulators and increments
SCALE_FN, REPLICATE = 1 << 8, 1 << 10   # MISC_3D_STATE_CNTL_REG
NEAREST, FILTERED = SCALE_FN | REPLICATE, SCALE_FN
MAP_ALPHA = 1 << 30                     # SCALE_3D_CNTL: a texture's alpha is used, not FF
DITHER_TABLE, DITHER_INIT, ROUND = 1 << 1, 1 << 3, 1 << 4
FLUSH, DITHER, ALPHA_ENABLE, ALPHA_TEST, KEY_ENABLE, ALPHA_MASK = 1 << 23, 1 << 8, 1 << 9, 1 << 10, 1 << 12, 1 << 13     # TEX_CNTL_C
COMBINE = 0x02180840                    # what the Windows 98 driver sends as dword 2 (86Box)
ARGB1555, RGB565, ARGB8888, RGB332, CI8 = T.ARGB1555, T.RGB565, T.ARGB8888, T.RGB332, T.CI8
VYUY, YVYU = T.VYUY, T.YVYU
SURFACE_8888 = ("argb8888", 6)
# The 3D engine's texture state, which counts here too
CLEAN = [(S.PRIM_TEX_CNTL_C, 0), (S.TEX_SIZE_PITCH_C, 0), (S.PRIM_TEXTURE_BORDER_COLOR_C, 0), (S.CONSTANT_COLOR_C, 0)]


def setup(t):
    """The CCE off and the engine idle, whatever ran before."""
    if t.device and R.init_ok(t):
        C.stop(t, R.Rage128(t.rig, t.device))


def pair(high, low):
    return (high & 0xFFFF) << 16 | (low & 0xFFFF)


# ------------------------------------------------------------ sources

class Source:
    """Texels in memory: rows of w, h of them. u0, v0: the texel SCALE_OFFSET_0 points to."""

    def __init__(self, data, w, h, fmt=ARGB8888, u0=0, v0=0, palette=None):
        self.data, self.w, self.h, self.fmt, self.u0, self.v0, self.palette = data, w, h, fmt, u0, v0, palette
        self.bytes = T.BITS[fmt] // 8
        self.offset = SOURCE + (v0 * w + u0) * self.bytes
        self.palette_format = "RGB565"
        self.seen = {}

    def raw(self, u, v):
        at = ((v + self.v0) * self.w + u + self.u0) * self.bytes
        return int.from_bytes(self.data[at:at + self.bytes], "little") if 0 <= at < len(self.data) else 0

    def colour(self, u, v):
        """ARGB8888, as a texture has it."""
        if (u, v) not in self.seen:
            self.seen[u, v] = self.decode(u, v)
        return self.seen[u, v]

    def decode(self, u, v):
        raw = self.raw(u, v)
        if self.fmt in (VYUY, YVYU):
            c = self.parts(u, v)
            return T.yuv(c >> 16 & 255, c >> 8 & 255, c & 255)
        if self.palette:
            c = T.DECODERS[self.palette_format](self.palette[raw & (15 if self.fmt == T.CI4 else 255)], T.widen)
            return c & 0xFFFFFF | raw >> 8 << 24 if self.fmt == T.CI16 else c
        return T.DECODERS[DECODER[self.fmt]](raw, T.widen)

    def parts(self, u, v):
        """A 4:2:2 texel's Y, U and V, before they're a colour."""
        luma, chroma = (0, 8) if self.fmt == VYUY else (8, 0)
        return 0xFF000000 | (self.raw(u, v) >> luma & 255) << 16 | (self.raw(u & ~1, v) >> chroma & 255) << 8 | self.raw(u | 1, v) >> chroma & 255


DECODER = {ARGB1555: "ARGB1555", RGB565: "RGB565", ARGB8888: "ARGB8888", RGB332: "RGB332", T.Y8: "luma", T.RGB8: "grey in alpha too", T.AI88: "alpha and grey",
           T.AYUV444: "AVYU", T.ARGB4444: "ARGB4444", T.RGB888: "blue alone", T.VQ: "white"}


def coordinates(w=128, h=128, u0=0, v0=0):
    """Each texel's red, green and blue are its row and column, 12 bits each; alpha is something else than FF."""
    return Source(b"".join(struct.pack("<I", (u * 7 + v * 13) % 251 << 24 | v << 12 | u) for v in range(h) for u in range(w)), w, h, u0=u0, v0=v0)


def noise(t, w=64, h=64, fmt=ARGB8888, **more):
    return Source(random.Random(t.rng.random()).randbytes(w * h * T.BITS[fmt] // 8), w, h, fmt, **more)


# ------------------------------------------------------------ drawing

class Got:
    """A drawn picture: before and after (bytes), its size, the rectangle that was asked for, and the registers read afterwards."""

    def pixel(self, data, x, y):
        at = y * self.pitch + x * self.bpp
        return int.from_bytes(data[at:at + self.bpp], "little")


def writes_for(source, out, at, code, misc=NEAREST, cntl=0, tex=0, combine=COMBINE, fmt=None, offset=None, pitch=None, start=0, acc=(0, 0), inc=(ONE, ONE), src=None,
               palette=None, gmc=None, after_gmc=(), late=(), drop=()):
    """The registers in the packet's order, with the three it doesn't write among them. cntl: SCALE_3D_CNTL's own bits; those it shares with MISC_3D come from misc.
    after_gmc: what a DP_GUI_MASTER_CNTL write would undo. late: last before the place and size. drop: registers not to write."""
    shared = (misc >> 8 & 3) << 6 | (misc >> 10 & 1) << 8 | misc & 0x07FF7000
    writes = [(R.DP_GUI_MASTER_CNTL, R.gmc(code, brush=R.BRUSH_NONE, rop=R.ROP_SRCCOPY) if gmc is None else gmc)] + list(after_gmc)
    writes += [(SCALE_3D_CNTL, cntl | shared), (MISC_3D, misc), (TEX_CNTL, 0), (TEX_CNTL_C, FLUSH | tex)] + CLEAN + [(SCALE_COMBINE, combine)]
    if palette:                         # after the datatype, or it's lost
        writes += [(SCALE_3D_DATATYPE, source.fmt if fmt is None else fmt), (T.PALETTE_INDEX, 0)] + [(T.PALETTE_DATA, c) for c in palette]
    writes += [(SCALE_SRC_HEIGHT_WIDTH, pair(source.h - source.v0, source.w - source.u0) if src is None else pair(src[1], src[0])),
               (SCALE_3D_DATATYPE, source.fmt if fmt is None else fmt), (SCALE_OFFSET_0, source.offset if offset is None else offset),
               (SCALE_START, 0), (SCALE_HACC, 0), (SCALE_VACC, 0)]
    # only what's asked for after that: 0x19D8 and the accumulators are one. And the pitch then, as 0x19D8 has two of its bits
    writes += ([(SCALE_START, start)] if start else []) + ([(SCALE_HACC, acc[0]), (SCALE_VACC, acc[1])] if acc != (0, 0) else [])
    writes += [(SCALE_PITCH, source.w // 8 if pitch is None else pitch), (SCALE_X_INC, inc[0]), (SCALE_Y_INC, inc[1])]
    writes = [w for w in writes if w[0] not in drop] + list(late)
    return writes + [(SCALE_DST_X_Y, pair(at[0], at[1])), (SCALE_DST_HEIGHT_WIDTH, pair(out[1], out[0]))]


def draw(t, source, out, at=(0, 0), size=(64, 64), dst=SURFACE_8888, before=None, name="after", then=(), watch=(), draws=True, rect=None, hangs=False, **state):
    """Scale source into a rectangle of out pixels and read the surface back. then: more writes after the one that draws. rect: what may change, if it isn't the
    rectangle (left, top, right, bottom, the last two not included). hangs: it may, so only log it."""
    card = R.card_for(t)
    got = Got()
    got.w, got.h = size
    got.bpp = {"rgb888": 3}.get(dst[0]) or R.DATATYPE_BY_NAME[dst[0]][1]
    got.pitch = got.w * got.bpp
    got.at, got.out = at, out
    got.before = before or random.Random(t.rng.random()).randbytes(got.pitch * got.h)
    for place, data in ((0, got.before), (SOURCE, source.data)):
        t.rig.write_block(card.vram + place, data, 4)
        if t.rig.read_block(card.vram + place, len(data), 4) != data:       # reading it back also helps: rage128_2d_line.py
            raise RuntimeError("VRAM doesn't hold what's written to it, before any drawing: ./pcipoke reboot, then rerun")
    card.flush_pixel_cache()            # textures are read from memory, past what's still in there
    limit = pair(got.h - 1, (got.pitch if got.bpp == 3 else got.w) - 1)     # in bytes at 24 bpp
    # pitches count 8 pixels, but 8 bytes at 24 bpp
    base = [(reg, limit if reg in (R.DEFAULT_SC_BOTTOM_RIGHT, R.SC_BOTTOM_RIGHT) else value)
            for reg, value in card.default_state(dst[1], got.pitch if got.bpp == 3 else got.w, 0)]
    got.finished = True
    try:
        with t.rig.batch() as b:
            card.queue_writes(b, base + writes_for(source, out, at, dst[1], **state))
            if then:
                card.queue_writes(b, then)
            card.wait_idle(b)
    except AgentError as e:
        if e.name != "TIMEOUT":
            raise
        got.finished = False
        t.result("GUI_STAT, stuck", e.detail)
        C.stop(t, card)
    with t.rig.batch() as b:
        regs = {reg: b.read32(card.regs + reg) for reg in watch}
    got.regs = {reg: r.value for reg, r in regs.items()}
    card.finish()
    t.stream_note("image", format=dst[0], pitch=got.pitch)
    got.after = t.rig.read_block(card.vram, len(got.before), 4)
    t.save(name, got.after)
    if hangs:
        t.result("the engine finishes", got.finished)
    else:
        t.check("the engine finishes", True, got.finished)
    left, top, right, bottom = rect or (max(at[0], 0), max(at[1], 0), min(at[0] + out[0], got.w), min(at[1] + out[1], got.h))
    got.rect = left, top, right, bottom
    stray = [(x, y) for y in range(got.h) for x in range(got.w) if not (left <= x < right and top <= y < bottom)
             and got.pixel(got.before, x, y) != got.pixel(got.after, x, y)]
    t.check("pixels changed outside the rectangle", 0, len(stray), inputs={"first": stray[:4]})
    if draws:
        t.check("something drawn", True, got.after != got.before)
    return got


def keep(t, got, source):
    """The inputs of a picture made of random texels."""
    t.save("before", got.before)
    t.save("source", source.data)


# ------------------------------------------------------------ readings

def judge(t, got, readings, expect=None, what="fits", channels=((24, 8), (16, 8), (8, 8), (0, 8))):
    """readings: {name: function of a pixel's column and row in the rectangle that gives its value, or None where nothing is drawn}. Logs how many pixels each gets wrong
    and the largest error of a channel, best first; checks that expect gets none wrong."""
    left, top, right, bottom = got.rect
    seen = [(x, y, got.pixel(got.before, x, y), got.pixel(got.after, x, y)) for y in range(top, bottom) for x in range(left, right)]
    out = {}
    for name, reading in readings.items():
        wrong = most = 0
        for x, y, old, new in seen:
            want = reading(x - got.at[0], y - got.at[1])
            want = old if want is None else want
            if want != new:
                wrong += 1
                most = max([most] + [abs((want >> k & (1 << n) - 1) - (new >> k & (1 << n) - 1)) for k, n in channels])
        out[name] = [wrong, most]
    best = sorted(out, key=lambda n: out[n])
    t.result(what, {n: out[n] for n in best[:6]}, pixels=len(seen))
    if expect is not None:
        t.check(f"pixels ({expect})", 0, out[expect][0], inputs={"best": best[0], "wrong": out[best[0]][0]})
    return best[0], out[best[0]][0]


def card(source, state, border=None, **other):
    """The card's picture, as a function of a pixel's column and row in the rectangle that gives ARGB8888, or None where the alpha mask leaves one out. state: what draw() got;
    other: changes to it. border: the colour the filter takes for the upper row from half a texel down on; without it, what PRIM_TEX_CNTL_C and PRIM_TEXTURE_BORDER_COLOR_C say."""
    o = {**state, **other}
    if border is None:
        regs = {**dict(CLEAN), **dict(o.get("late", ()))}
        border = regs[S.PRIM_TEXTURE_BORDER_COLOR_C] if regs[S.PRIM_TEX_CNTL_C] >> 11 & 3 == 3 else None
    w, h = o.get("src") or (source.w - source.u0, source.h - source.v0)
    start, inc = o.get("start", 0), o.get("inc", (ONE, ONE))
    down = 1 << ((o.get("pitch") or 0) >> 30)   # SCALE_PITCH's multiplier: rows of the source to a row
    acc = o.get("acc", (0, 0))
    if acc == (0, 0):
        acc = (start & 0x1FFF) << 15, (start >> 16 & 0xFFF) << 15
    for reg, value in o.get("late", ()):
        acc = {SCALE_HACC: (value, acc[1]), SCALE_VACC: (acc[0], value), SCALE_START: ((value & 0x1FFF) << 15, (value >> 16 & 0xFFF) << 15)}.get(reg, acc)
    soft = not o.get("misc", NEAREST) & REPLICATE
    keeps = o.get("cntl", 0) & MAP_ALPHA
    masked = o.get("tex", 0) & ALPHA_MASK and keeps
    chroma = source.fmt in (VYUY, YVYU)
    last_u, last_v = w - 1 & 0xFFF, h - 1 & 0x7FF

    def texel(u, v):
        v *= down
        return (source.parts(u, v) if chroma and soft else source.colour(u, v)) | (0 if keeps else 0xFF000000)

    def at(i, j):
        pu, pv = acc[0] + i * inc[0] & 0xFFFFFFF, acc[1] + j * inc[1] & 0x7FFFFFF
        u, v = min(pu >> 16, last_u), min(pv >> 16, last_v)
        if not soft:
            c = texel(u, v)
            return None if masked and not c >> 24 else c
        x, y, u1, v1 = pu >> 12 & 15, pv >> 12 & 15, min(u + 1, last_u), min(v + 1, last_v)
        four = [texel(u, v), texel(u1, v), texel(u, v1), texel(u1, v1)]
        if masked:                      # the nearest texel decides, and takes the place of clear ones
            near = four[(x >> 3) + 2 * (y >> 3)]
            if not near >> 24:
                return None
            four = [c if c >> 24 else near for c in four]
        if border is not None and y >= 8 and v1 != v:
            four[:2] = border, border
        out = 0
        for k in (0, 8, 16, 24):
            a, b, c, d = (q >> k & 255 for q in four)
            p, q = a * (16 - x) + b * x + 4 >> 3, c * (16 - x) + d * x + 4 >> 3
            out |= (p * (16 - y) + q * y + 16 >> 5) << k
        if chroma:
            out = out & 0xFF000000 | T.yuv(out >> 16 & 255, out >> 8 & 255, out & 255) & 0xFFFFFF
        return out
    return at


def readings_for(source, state, **more):
    """The card's rules, and with one of them changed."""
    return {"the card's rules": card(source, state), "a black upper row": card(source, state, border=0), "no end": card(source, state, src=(0, 0)),
            "without the filter": card(source, state, misc=state.get("misc", NEAREST) | REPLICATE), **more}


CARD = "the card's rules"


# ------------------------------------------------------------ one to one

STATES = {
    "plain": {}, "packet": dict(drop=(SCALE_SRC_HEIGHT_WIDTH, SCALE_HACC, SCALE_VACC)), "src-0": dict(src=(0, 0)), "src-1": dict(src=(1, 1)), "src-small": dict(src=(20, 10)),
    "combine-0": dict(combine=0), "combine-ones": dict(combine=0xFFFFFFFF), "combine-other": dict(combine=S.TEXEL_ONLY), "alpha": dict(cntl=MAP_ALPHA), "texmap": dict(tex=S.TEXMAP_ENABLE),
    "alpha-texmap": dict(cntl=MAP_ALPHA, tex=S.TEXMAP_ENABLE), "alpha-filtered": dict(cntl=MAP_ALPHA, misc=FILTERED), "filtered": dict(misc=FILTERED),
    "alpha-combine": dict(cntl=MAP_ALPHA, combine=S.TEXEL_ONLY), "alpha-combine-0": dict(cntl=MAP_ALPHA, combine=0), "src-w": dict(src=(20, 0)), "src-h": dict(src=(0, 10)),
    "texture-regs": dict(late=[(S.PRIM_TEX_CNTL_C, 0x03FF7F7E), (S.TEX_SIZE_PITCH_C, 0x33333333), (S.PRIM_TEXTURE_COMBINE_CNTL_C, 0), (S.PRIM_TEX_0_OFFSET_C, 0x40000), (S.CONSTANT_COLOR_C, 0x12345678)]),
    "gmc-3d": dict(gmc=R.gmc(6, brush=R.BRUSH_NONE, rop=R.ROP_SRCCOPY) | 1 << 27), "fn-0": dict(misc=REPLICATE), "fn-2": dict(misc=2 << 8 | REPLICATE), "fn-3": dict(misc=3 << 8 | REPLICATE),
    "gmc-fill": dict(gmc=R.gmc(6)), "gmc-host": dict(gmc=R.gmc(6, brush=R.BRUSH_NONE, rop=R.ROP_SRCCOPY, source=R.SRC_SOURCE_HOST_DATA)),
}


@test(requires=RAGE128_GL, reboot="test", cases=list(STATES), seed=1)
def r128_scaler_copy(t, case):
    """Random ARGB8888 texels one to one. plain is what the packet gives: alpha FF, all else the same. packet: the three registers it doesn't write are left alone. combine-ones: reserved functions, which give 0. src: the size in
    SCALE_SRC_HEIGHT_WIDTH. alpha: SCALE_3D_CNTL bit 30, which lets a texture's alpha through in 3D. texture-regs: the 3D engine's texture registers, filled with things that
    would show. gmc-fill, gmc-host: a DP_GUI_MASTER_CNTL whose source or ROP says something else."""
    source = noise(t)
    fn = STATES[case].get("misc", NEAREST) >> 8 & 3
    got = draw(t, source, (37, 29), (9, 6), draws=fn == 1, **STATES[case])
    keep(t, got, source)
    state = STATES[case]
    readings = {CARD: card(source, state), "alpha kept": card(source, state, cntl=MAP_ALPHA), "nothing": lambda i, j: None, "white": lambda i, j: 0xFFFFFFFF, "0": lambda i, j: 0}
    expect = {"gmc-fill": "white", "combine-ones": "0"}.get(case, CARD)
    judge(t, got, readings, expect if fn == 1 and case != "texture-regs" else None)


# ------------------------------------------------------------ which texel

H, V = 0, 1
WALKS = {
    "copy": {}, "half": dict(inc=(ONE // 2, ONE // 2)), "third": dict(inc=(0x5555, 0x5555), out=(200, 150)), "odd": dict(inc=(0xB3C0, 0x6E50)), "shrink": dict(inc=(0x1B450, 0x2A1F0), out=(60, 38)),
    # the packet's start, y << 16 | x in half texels
    "start": dict(start=pair(5, 3)), "start-double": dict(start=pair(5, 3), inc=(ONE // 2, ONE // 2)), "start-minus": dict(start=pair(-5 & 0xFFF, -3 & 0x1FFF)),
    # the accumulators, alone and with it, in both orders
    "acc": dict(acc=(3 * ONE, 5 * ONE)), "acc-half": dict(acc=(0x38000, 0x58000)), "acc-most": dict(acc=(0x3FFFF, 0x5FFFF)), "acc-double": dict(acc=(0x38000, 0x58000), inc=(ONE // 2, ONE // 2)),
    "acc-minus": dict(acc=(-3 * ONE, -5 * ONE)), "acc-minus-half": dict(acc=(-0x38000, -0x58000)),
    "start-then-acc": dict(start=pair(20, 18), acc=(3 * ONE, 5 * ONE)), "acc-then-start": dict(acc=(3 * ONE, 5 * ONE), late=[(SCALE_START, pair(20, 18))]),
    "start-only": dict(late=[(SCALE_HACC, 3 * ONE), (SCALE_VACC, 5 * ONE), (SCALE_START, 0)]),
    # the low bits: over 256 pixels an increment of 0x1F, 0x10 or 0xF crosses a texel or doesn't
    "low-1f": dict(inc=(0x1F, 0x1F), acc=(0xF80F, 0xF80F), out=(256, 200)), "low-10": dict(inc=(0x10, 0x10), acc=(0xF80F, 0xF80F), out=(256, 200)),
    "low-0f": dict(inc=(0x0F, 0x0F), acc=(0xF800, 0xF800), out=(256, 200)), "low-3f": dict(inc=(0x3F, 0x3F), acc=(0xD000, 0xD000), out=(256, 250)),
    # how many whole texels a step can have, and its sign
    "inc-4": dict(inc=(0x44000, 0x44000), out=(60, 12), wide=True), "inc-8": dict(inc=(0x84000, 0x84000), out=(50, 6), wide=True), "inc-15": dict(inc=(0xF4000, 0xF4000), out=(28, 3), wide=True),
    "inc-16": dict(inc=(0x104000, 0x104000), out=(26, 2), wide=True), "inc-33": dict(inc=(0x214000, 0x214000), out=(12, 1), wide=True), "inc-minus": dict(inc=(-ONE, -ONE), acc=(60 * ONE, 60 * ONE)),
    "inc-minus-half": dict(inc=(-ONE // 2, -ONE // 2), acc=(60 * ONE, 60 * ONE)), "inc-0": dict(inc=(0, 0), acc=(7 * ONE, 9 * ONE)),
    # how far a start reaches
    "acc-300": dict(acc=(300 * ONE, 20 * ONE), wide=True), "acc-480": dict(acc=(480 * ONE, 0), out=(30, 30), wide=True), "start-300": dict(start=pair(40, 600), wide=True),
    "wide": dict(out=(256, 64), wide=True),
}


def seen_texels(got, source, across=None):
    """The column of the texel each pixel across shows and the row of each down, from the first ones; and how many pixels don't agree with that."""
    left, top, right, bottom = got.rect
    texel = lambda x, y: got.pixel(got.after, x, y) & 0xFFFFFF       # noqa: E731
    us = [(texel(x, top) & 0xFFF) - source.u0 for x in range(left, right)]
    vs = [(texel(left, y) >> 12) - source.v0 for y in range(top, bottom)]
    odd = sum(texel(x, y) != (vs[y - top] + source.v0) << 12 | (us[x - left] + source.u0) & 0xFFF for y in range(top, bottom) for x in range(left, right))
    return us, vs, odd


@test(requires=RAGE128_GL, cases=list(WALKS), seed=1)
def r128_scaler_walk(t, case):
    """No filter; the source holds its own coordinates, and starts 16 texels in from its corner. "across" and "down": the texel each pixel shows."""
    o = dict(WALKS[case])
    wide, out = o.pop("wide", False), o.pop("out", (60, 50))
    source = coordinates(512, 64, 16, 8) if wide else coordinates(u0=16, v0=16)
    got = draw(t, source, out, size=tuple(max(64, (n + 7) // 8 * 8) for n in out), **o)
    us, vs, odd = seen_texels(got, source)
    t.result("across", us)
    t.result("down", vs)
    t.check("pixels that don't agree with their row and column", 0, odd)
    shown = card(source, o)
    t.check("across", [(shown(i, 0) & 0xFFF) - source.u0 for i in range(len(us))], us)
    t.check("down", [(shown(0, j) >> 12 & 0xFFF) - source.v0 for j in range(len(vs))], vs)


# ------------------------------------------------------------ where it is in memory

SPAN = 0x20000
RAW = {8: T.raw_332, 16: T.raw_565, 32: lambda c: c & 0xFFFFFF}
KINDS = {8: RGB332, 16: RGB565, 32: ARGB8888}
PITCHES = [f"{b}bit-pitch{p}" for b in (8, 16, 32) for p in (1, 3, 5, 8, 9, 0x101, 0x208)]
ADDRESSES = PITCHES + [f"{b}bit-plus{n}" for b, ns in ((8, (1, 2, 4, 8, 16)), (32, (1, 2, 4, 8, 16, 32))) for n in ns] \
    + [f"32bit-times{n}" for n in (1, 2, 3)] + ["32bit-slot1", "32bit-slot11"] + [f"{b}bit-tile{n}" for b in (8, 16, 32) for n in (1, 2, 3)] + ["32bit-tile2-base1", "32bit-tile3-pitch8"] \
    + [f"{b}bit-3dtile{n}" for b in (8, 16, 32) for n in (1, 2, 3)] + ["32bit-slot1-3dtile2"]


@test(requires=RAGE128_GL, cases=ADDRESSES, seed=1)
def r128_scaler_address(t, case):
    """Memory that knows its addresses, one to one, no filter. pitch: SCALE_PITCH, else 8 (32 for tiles). plus: bytes added to the offset. times: SCALE_PITCH bits 31:30, a multiplier (3 is only logged). slot: its bits
    20:17, another offset register's number: PRIM_TEX_1 (1) and SEC_TEX_0 (11) hold an address 4 KB on. tile: SCALE_OFFSET_0 bits 31:30, base: 1 KB steps it's moved by. 3dtile: the same bits
    in the offset register the 3D engine has for this, which SCALE_OFFSET_0 is another name of. Logged: the address
    of the first texel from the source's start, the bytes from one row and texel to the next (None: they aren't all the same), and for tiles which block each is."""
    kind, *opts = case.split("-")
    bits = int(kind[:-3])
    o = {k.rstrip("0123456789"): int(k[len(k.rstrip("0123456789")):]) for k in opts}
    other = o.get("3dtile", 0)
    tile = o.get("tile", 0) or other
    units = o.get("pitch", 32 if tile else 8)
    rows = 64 if tile else min(32, SPAN // (units * bits << o.get("times", 0)))
    offset = SOURCE + o.get("plus", 0) + 0x400 * o.get("base", 0) | o.get("tile", 0) << 30
    pitch = units | o.get("times", 0) << 30 | o.get("slot", 0) << 17
    late = [(S.PRIM_TEX_0_OFFSET_C + 4, SOURCE + 0x1000), (S.SEC_TEX_0_OFFSET_C, SOURCE + 0x1000)] if "slot" in o else []
    if other:
        late = [(S.PRIM_TEX_0_OFFSET_C + 4 * o.get("slot", 0), SOURCE | other << 30)]
    raw = None
    for high in (False, True) if bits == 8 else (False,):
        memory = Source(T.memory_of_addresses(bits, high), 256, SPAN * 8 // bits // 256, KINDS[bits])
        got = draw(t, memory, (64, rows), offset=offset, pitch=pitch, late=late, src=(64, 64), name="after_high" if high else "after")
        seen = [[RAW[bits](got.pixel(got.after, x, y)) for x in range(got.rect[2])] for y in range(got.rect[3])]
        raw = seen if raw is None else [[a | b << 8 for a, b in zip(p, q)] for p, q in zip(raw, seen)]
    address = [[v * bits // 8 for v in row] for row in raw]
    down = {b[0] - a[0] for a, b in zip(address, address[1:])}
    across = {b - a for row in address for a, b in zip(row, row[1:])}
    t.result("first", address[0][0], row=down.pop() if len(down) == 1 else None, texel=across.pop() if len(across) == 1 else None)
    t.result("corner", [row[:6] for row in address[:4]])
    n = bits // 8
    first = (o.get("plus", 0) & ~(n - 1)) + 0x400 * o.get("base", 0) + (0x1000 if "slot" in o and not other else 0)
    row = (units & 0x1FF) * 8 * n << o.get("times", 0)
    if other > 1:                       # the 2D engine's tiles, with one of its swaps of every other row
        t.check("tiles", True, any(k.startswith("tiles") for k in T.explain(address, (units * 8).bit_length() - 1, 6, bits, first, True)))
    elif o.get("times") != 3:
        t.check("addresses", [[first + y * row + x * n for x in range(64)] for y in range(rows)] == address, True)
    if tile:
        wide = units * bits
        side = lambda n: n.bit_length() - 1         # noqa: E731
        t.result("layout", T.explain(address, side(units * 8), 6, bits, 0x400 * o.get("base", 0), True), pitch=wide)
        t.result("tiles", T.explain_tiles(address, 6, 6, bits, 0))


# ------------------------------------------------------------ the end of the source

EDGES = {
    "nearest": dict(src=(20, 10)), "nearest-half": dict(src=(20, 10), inc=(ONE // 2, ONE // 2)), "nearest-minus": dict(src=(20, 10), acc=(-6 * ONE, -4 * ONE)),
    "filtered": dict(src=(20, 10), misc=FILTERED, inc=(0x6000, 0x5000)), "filtered-minus": dict(src=(20, 10), misc=FILTERED, inc=(0x6000, 0x5000), acc=(-3 * ONE, -2 * ONE)),
    "filtered-odd": dict(src=(21, 11), misc=FILTERED, inc=(0x6000, 0x5000)), "nearest-1": dict(src=(1, 1)), "nearest-0": dict(src=(0, 0)), "filtered-1": dict(src=(1, 1), misc=FILTERED, inc=(0x1000, 0x1000)),
    "nearest-start": dict(src=(20, 10), start=pair(9, 7)), "filtered-w": dict(src=(20, 0), misc=FILTERED, inc=(0x6000, 0x5000)), "filtered-h": dict(src=(0, 10), misc=FILTERED, inc=(0x6000, 0x5000)),
}


@test(requires=RAGE128_GL, cases=list(EDGES), seed=1)
def r128_scaler_edge(t, case):
    """A source of the size in SCALE_SRC_HEIGHT_WIDTH, with other texels all round, walked past its end or from before its start (minus)."""
    o = dict(EDGES[case])
    soft = o.get("misc") == FILTERED
    source = noise(t, 128, 128, u0=16, v0=16) if soft else coordinates(u0=16, v0=16)
    got = draw(t, source, (60, 50), **o)
    keep(t, got, source)
    judge(t, got, readings_for(source, o), CARD)
    if not soft:
        us, vs, odd = seen_texels(got, source)
        t.result("across", us, odd=odd)
        t.result("down", vs)


# ------------------------------------------------------------ the filter

FILTERS = {
    "double": dict(inc=(ONE // 2, ONE // 2)), "quarter": dict(inc=(ONE // 4, ONE // 4)), "odd": dict(inc=(0x6B30, 0x4D70)), "odd-start": dict(inc=(0x6B30, 0x4D70), acc=(0x8120, 0x3450)), "slow": dict(inc=(0x400, 0x400)),
    "across": dict(inc=(0x6B30, ONE)), "down": dict(inc=(ONE, 0x4D70)), "shrink": dict(inc=(0x14CD0, 0x12340), out=(48, 54)), "shrink-half": dict(inc=(2 * ONE, 2 * ONE), out=(30, 30)),
    "shrink-more": dict(inc=(0x35550, 0x2AAA0), out=(18, 20)), "565": dict(inc=(0x6B30, 0x4D70), fmt=RGB565), "1555": dict(inc=(0x6B30, 0x4D70), fmt=ARGB1555), "alpha": dict(inc=(0x6B30, 0x4D70), cntl=MAP_ALPHA),
    "start-19d8": dict(inc=(0x6B30, 0x4D70), start=pair(3, 1)), "wide": dict(inc=(0x6B30, 0x4D70), out=(256, 40), w=256),
}


@test(requires=RAGE128_GL, cases=list(FILTERS), seed=1)
def r128_scaler_filter(t, case):
    """Random texels, enlarged or shrunk. slow: 1/64 of a texel a pixel."""
    o = dict(FILTERS[case], misc=FILTERED)
    fmt, out, w = o.pop("fmt", ARGB8888), o.pop("out", (60, 60)), o.pop("w", 64)
    source = noise(t, w, 64, fmt)
    got = draw(t, source, out, size=(max(64, out[0]), 64), **o)
    keep(t, got, source)
    judge(t, got, readings_for(source, o), CARD)


@test(requires=RAGE128_GL, cases=["across", "down", "both"], seed=1)
def r128_scaler_weight(t, case):
    """Black and white stripes a texel wide, walked in steps of 1/64: the value of each pixel shows the weights, and where one stops."""
    along = {"across": lambda u, v: u, "down": lambda u, v: v, "both": lambda u, v: u + v}[case]
    source = Source(b"".join(struct.pack("<I", 0xFFFFFF if along(u, v) & 1 else 0) for v in range(64) for u in range(64)), 64, 64)
    slow = 0x400
    inc, size = {"across": ((slow, 0), (256, 64)), "down": ((0, slow), (64, 256)), "both": ((slow, slow), (128, 128))}[case]
    got = draw(t, source, size, size=size, misc=FILTERED, inc=inc)
    line = {"across": lambda i: (i, 0), "down": lambda i: (0, i), "both": lambda i: (i, i)}[case]
    t.result("values", [got.pixel(got.after, *line(i)) & 255 for i in range(max(size))])
    judge(t, got, readings_for(source, dict(misc=FILTERED, inc=inc)), CARD)


FILLED = 0x03FF7F7E                       # what texture-regs has in PRIM_TEX_CNTL_C
CONTEXTS = {
    "clean": 0, "ones": FILLED, **{f"bit{n:02d}": 1 << n for n in range(1, 16)}, **{f"wrap-s{n}": n << 8 for n in (2, 3)}, **{f"wrap-t{n}": n << 11 for n in (2, 3)},
    "wrap-both2": 2 << 8 | 2 << 11, "wrap-both3": 3 << 8 | 3 << 11, "linear": 1 << 1 | 1 << 4, "linear-one-level": 1 << 1 | 1 << 4 | 1 << 7, "trilinear": 5 << 1 | 5 << 4, "clean-again": 0,
}
OTHERS = {"size": [(S.TEX_SIZE_PITCH_C, 0x33333333)], "size-big": [(S.TEX_SIZE_PITCH_C, 0xAAAAAAAA)], "constant": [(S.CONSTANT_COLOR_C, 0xFFFFFFFF)],
          "border": [(S.PRIM_TEXTURE_BORDER_COLOR_C, 0xFFFFFFFF)], "ones-border": [(S.PRIM_TEX_CNTL_C, FILLED), (S.PRIM_TEXTURE_BORDER_COLOR_C, 0xFFFFFFFF)],
          "ones-size-big": [(S.PRIM_TEX_CNTL_C, FILLED), (S.TEX_SIZE_PITCH_C, 0xAAAAAAAA)]}


@test(requires=RAGE128_GL, cases=list(CONTEXTS) + list(OTHERS) + ["packet-clean", "packet-ones"], seed=1)
def r128_scaler_context(t, case):
    """A filtered picture with other values in the 3D engine's texture registers: PRIM_TEX_CNTL_C (ones: as texture-regs leaves it; bit: one of its bits), or the others. packet: by a SCALING packet,
    with PRIM_TEX_CNTL_C written by another one in front; needs the microcode, see rage128_cce_pio.py."""
    inc, at, out = (0x6B30, 0x4D70), (6, 4), (50, 50)
    source, state = noise(t), dict(misc=FILTERED, inc=inc)
    if case.startswith("packet"):
        block = [FILTERED, FLUSH, COMBINE, ARGB8888, SOURCE, 8, 0, *inc, pair(*at), pair(out[1], out[0])]
        front = [C.type0(reg, [FILLED if reg == S.PRIM_TEX_CNTL_C and case.endswith("ones") else value]) for reg, value in CLEAN + [(SCALE_SRC_HEIGHT_WIDTH, 0)]]
        seen = P.run(t, front + [C.type3(0x96, P.header(P.gmc_copy()) + block)], sources=[(SOURCE, source.data)])
        got = Got()
        got.w, got.h, got.bpp, got.pitch, got.at, got.out = 64, 64, 4, 256, at, out
        got.before, got.after, got.rect = bytes(seen.before.data), seen.after, (at[0], at[1], at[0] + out[0], at[1] + out[1])
        t.check("in step", True, seen.in_step and not seen.stuck)
        t.save("after", got.after)
        state["late"] = CLEAN + ([(S.PRIM_TEX_CNTL_C, FILLED)] if case.endswith("ones") else [])        # for card()
    else:                               # the datatype shares PRIM_TEX_CNTL_C's upper bits, so that goes last
        late = OTHERS.get(case) or [(S.PRIM_TEX_CNTL_C, CONTEXTS[case] & 0xFFFF | ARGB8888 << 16)]
        late = [(reg, value & 0xFFFF | ARGB8888 << 16 if reg == S.PRIM_TEX_CNTL_C else value) for reg, value in late]
        state["late"] = late
        got = draw(t, source, out, at, **state)
    keep(t, got, source)
    judge(t, got, readings_for(source, state), CARD)


# ------------------------------------------------------------ source formats

@test(requires=RAGE128_GL, cases=[f"{n:02d}" for n in range(16)] + ["02-pal1", "02-pal2", "02-form1", "02-form2", "02-filtered", "03-opaque", "06-opaque", "15-opaque"], seed=1)
def r128_scaler_format(t, case):
    """Source datatype n, one to one, SCALE_3D_CNTL bit 30 set unless opaque. "format": the textures' decoders, as rage128_3d_tex.py has them, with the pixels each gets wrong. pal: the palette select in
    SCALE_3D_DATATYPE 7:4, as the guide has it. form: bits 9:8, which PRIM_TEX_CNTL_C has the palette's format in. The palette's entries are stored as they are written."""
    n, *more = case.split("-")
    fmt = int(n)
    palette = [t.rng.getrandbits(16) for _ in range(256)] if fmt in (T.CI4, CI8, T.CI16) else None
    source = noise(t, fmt=fmt, palette=palette)
    if fmt in (T.VQ,):                  # nobody knows how much of it is read
        source = Source(source.data + source.data, 64, 64, fmt)
    select = int(more[0][-1]) if more and more[0].startswith("pal") else 0
    form = int(more[0][-1]) if more and more[0].startswith("form") else 0
    source.palette_format = ("RGB565", "ARGB1555", "ARGB4444")[form]
    soft = more == ["filtered"]
    got = draw(t, source, (64, 64), cntl=0 if more == ["opaque"] else MAP_ALPHA, palette=palette, fmt=fmt | select << 4 | form << 8, misc=FILTERED if soft else NEAREST,
               inc=(0x6B30, 0x4D70) if soft else (ONE, ONE), draws=fmt != T.VQ)
    keep(t, got, source)
    if palette:
        t.save("palette", struct.pack("<256H", *palette))
    if fmt != T.VQ:
        judge(t, got, readings_for(source, dict(cntl=0 if more == ["opaque"] else MAP_ALPHA, misc=FILTERED if soft else NEAREST, inc=(0x6B30, 0x4D70) if soft else (ONE, ONE))), CARD)
    if soft:
        return
    seen = [got.pixel(got.after, x, y) for y in range(64) for x in range(64)]
    texel = [source.raw(u, v) for v in range(64) for u in range(64)]
    if palette:
        for name, index in (("low byte", lambda v: v & 255), ("low nibble", lambda v: v & 15), ("high byte", lambda v: v >> 8 & 255)):
            best, wrong = T.fits([(palette[index(v)], c) for v, c in zip(texel, seen)])
            t.result(f"format, index in the {name}", best, wrong=wrong)
    elif fmt not in (VYUY, YVYU):
        best, wrong = T.fits(list(zip(texel, seen)))
        t.result("format", best, wrong=wrong)
    t.result("alpha", f"{min(c >> 24 for c in seen):02x} to {max(c >> 24 for c in seen):02x}")
    if source.bytes < 4:
        t.result("texels and colours", [[f"{a:x}", f"{b:08x}"] for a, b in zip(texel[:16], seen)])


@test(requires=RAGE128_GL, cases=["early", "survives", "destroyed"], seed=1)
def r128_scaler_palette(t, case):
    """The palette's memory. early: an ARGB8888 rectangle, then the palette, then SCALE_3D_DATATYPE and a CI8 rectangle; does it show the palette? survives: two CI8 rectangles, loaded once.
    destroyed: an ARGB8888 one between them. Logged: the pixels of each CI8 rectangle that have the palette's colours."""
    palette = [t.rng.getrandbits(16) for _ in range(256)]
    source = noise(t, fmt=CI8, palette=palette)
    load = [(T.PALETTE_INDEX, 0)] + [(T.PALETTE_DATA, c) for c in palette]
    place = lambda y, fmt: [(SCALE_3D_DATATYPE, fmt), (SCALE_HACC, 0), (SCALE_VACC, 0), (SCALE_DST_X_Y, pair(0, y)), (SCALE_DST_HEIGHT_WIDTH, pair(16, 60))]       # noqa: E731
    if case == "early":
        got = draw(t, source, (60, 16), fmt=ARGB8888, then=load + place(20, CI8), rect=(0, 0, 64, 64))
    else:
        got = draw(t, source, (60, 16), palette=palette, then=(place(20, ARGB8888) if case == "destroyed" else []) + place(40, CI8), rect=(0, 0, 64, 64))
    keep(t, got, source)
    good = lambda y: sum(got.pixel(got.after, i, y + j) == source.colour(i, j) | 0xFF000000 for j in range(16) for i in range(60))       # noqa: E731
    seen = {y: good(y) for y in ((20,) if case == "early" else (0, 40))}
    t.result("pixels in the palette's colours", {str(y): n for y, n in seen.items()}, of=960)
    if case != "early":
        t.check("the first rectangle", 960, seen[0])
    if case != "survives":
        t.check("the palette is damaged", True, seen[max(seen)] < 900)
    else:
        t.check("the second rectangle", 960, seen[40])


# ------------------------------------------------------------ 4:2:2

YUVS = {
    "copy": {}, "copy-filtered": dict(misc=FILTERED), "double": dict(inc=(ONE // 2, ONE // 2)), "double-filtered": dict(misc=FILTERED, inc=(ONE // 2, ONE // 2)), "odd": dict(inc=(0x6B30, 0x4D70)),
    "odd-filtered": dict(misc=FILTERED, inc=(0x6B30, 0x4D70)), "start1": dict(acc=(ONE, 0)), "start1-filtered": dict(misc=FILTERED, acc=(ONE, 0), inc=(0x6B30, ONE)), "shrink": dict(inc=(0x18000, ONE), out=(40, 60)),
    "shrink-filtered": dict(misc=FILTERED, inc=(0x18000, ONE), out=(40, 60)),
}


@test(requires=RAGE128_GL, cases=[f"{f}-{k}" for f in ("vyuy", "yvyu") for k in YUVS], seed=1)
def r128_scaler_yuv(t, case):
    """Random YUV 4:2:2 texels (datatypes 11 and 12), luma and chroma in the range they're held to."""
    name, kind = case.split("-", 1)
    fmt = VYUY if name == "vyuy" else YVYU
    rng = random.Random(t.rng.random())
    data = bytes(rng.randrange(16, 236) for _ in range(64 * 65 * 2))
    source = Source(data, 64, 65, fmt)
    o = dict(YUVS[kind])
    got = draw(t, source, o.pop("out", (56, 60)), **o)
    keep(t, got, source)
    judge(t, got, readings_for(source, o), CARD)


# ------------------------------------------------------------ blending

ONES = {(2, 3), (3, 2), (4, 5), (5, 4), (6, 7), (7, 6), (8, 9), (9, 8)}


def blend(s, d, sf, df):
    """As the 3D engine blends (rage128_3d_pipe.py), s and d being ARGB8888."""
    s, d = X.split(s), X.split(d)
    if sf in (11, 12):
        sf, df = (4, 5) if sf == 11 else (5, 4)
    out = 0
    for k in range(4):
        fs = X.blend_factor(sf, s, d, k)
        if (sf, df) in ONES:
            v = d[k] + ((s[k] - d[k]) * (fs + 1 if fs else 0) >> 8)
        else:
            v = (s[k] * (fs + 1) >> 8 if fs else 0) + (d[k] * (X.blend_factor(df, s, d, k) + 1) >> 8 if X.blend_factor(df, s, d, k) else 0)
        out = out << 8 | min(max(v, 0), 255)
    return out


BLENDS = {f"4-5{a}{b}": dict(sf=4, df=5, cntl=c, tex=x) for a, c in (("", 0), ("-alpha", MAP_ALPHA)) for b, x in (("", 0), ("-enable", ALPHA_ENABLE))}
BLENDS.update({
    "cursor": dict(sf=4, df=5, cntl=MAP_ALPHA, tex=ALPHA_ENABLE, misc=FILTERED), "cursor-bare": dict(sf=4, df=5, misc=FILTERED), "4-5-texmap": dict(sf=4, df=5, cntl=MAP_ALPHA, tex=ALPHA_ENABLE | S.TEXMAP_ENABLE),
    "4-5-combine-0": dict(sf=4, df=5, cntl=MAP_ALPHA, tex=ALPHA_ENABLE, combine=0), "4-5-combine": dict(sf=4, df=5, cntl=MAP_ALPHA, tex=ALPHA_ENABLE, combine=S.TEXEL_ONLY),
    "4-5-double": dict(sf=4, df=5, cntl=MAP_ALPHA, tex=ALPHA_ENABLE, misc=FILTERED, inc=(ONE // 2, ONE // 2)),
    **{f"{a}-{b}": dict(sf=a, df=b, cntl=MAP_ALPHA, tex=ALPHA_ENABLE) for a, b in ((0, 0), (1, 0), (1, 1), (1, 5), (5, 4), (0, 1), (8, 0), (9, 1), (6, 7), (11, 0))},
    "0-0-off": dict(sf=0, df=0, cntl=MAP_ALPHA),
    "565": dict(sf=4, df=5, cntl=MAP_ALPHA, tex=ALPHA_ENABLE, dst="565"), "1555": dict(sf=4, df=5, cntl=MAP_ALPHA, tex=ALPHA_ENABLE, dst="1555"),
    "test": dict(sf=1, df=0, cntl=MAP_ALPHA, tex=ALPHA_TEST, misc=NEAREST | 5 << 24 | 0x80), "test-opaque": dict(sf=1, df=0, tex=ALPHA_TEST, misc=NEAREST | 5 << 24 | 0x80),
})


@test(requires=RAGE128_GL, cases=list(BLENDS), seed=1)
def r128_scaler_blend(t, case):
    """a-b: factors a and b. alpha: SCALE_3D_CNTL bit 30. enable: TEX_CNTL_C bit 9, which 3D needs to blend. cursor: MISC_3D_STATE_CNTL_REG as Mac OS X has it for its cursor, 0x00540100, so with the filter;
    bare: without the other two. test: the alpha test, > 0x80."""
    o = dict(BLENDS[case])
    sf, df, dst = o.pop("sf"), o.pop("df"), o.pop("dst", None)
    o["misc"] = o.get("misc", NEAREST) | sf << 16 | df << 20
    source = noise(t)
    got = draw(t, source, (60, 60), dst=X.FORMATS[dst] if dst else SURFACE_8888, draws=(sf, df) != (0, 1), **o)
    keep(t, got, source)
    texel = card(source, o)
    on = o.get("tex", 0) & ALPHA_ENABLE
    old = lambda i, j: got.pixel(got.before, i, j)          # noqa: E731
    if dst:
        layout = X.LAYOUT[dst]

        def wide(p):
            a, r, g, b = (T.widen(v, n) if n > 1 else 255 * v if n else 255 for v, (_, n) in zip(X.fields(p, dst), layout))
            return S.argb(r, g, b, a)
        judge(t, got, {short: (lambda i, j, cut=cut: shorten(blend(texel(i, j), wide(old(i, j)), sf, df), dst, cut)) for short, cut in X.SHORTEN.items()}, "cut", channels=layout)
        return
    readings = {"blended": lambda i, j: blend(texel(i, j), old(i, j), sf, df), "copied": texel, "nothing": lambda i, j: None,
                "texels above 80": lambda i, j: texel(i, j) if texel(i, j) >> 24 > 0x80 else None}
    judge(t, got, readings, "blended" if on else "texels above 80" if case.startswith("test") else "copied")


OSX = {SCALE_3D_CNTL: 0xC0000002, TEX_CNTL_C: FLUSH, MISC_3D: 0x00540100, S.PRIM_TEX_CNTL_C: ARGB8888 << 16 | 0x1200, SCALE_COMBINE: 0}
OSX_GMC = 0x52CC36FB                    # what it draws other things with
CURSORS = {
    "exact": {}, "enable": {TEX_CNTL_C: FLUSH | ALPHA_ENABLE}, "no-flush": {TEX_CNTL_C: 0}, "no-bit31": {SCALE_3D_CNTL: 0x40000002}, "no-bit1": {SCALE_3D_CNTL: 0xC0000000}, "no-bit30": {SCALE_3D_CNTL: 0x80000002},
    "nearest": {MISC_3D: 0x00540500}, "combine": {SCALE_COMBINE: COMBINE}, "clean-tex": {S.PRIM_TEX_CNTL_C: ARGB8888 << 16}, "tex-last": {}, "after-enable": {}, "gmc-c": {}, "gmc-c-tex-last": {}, "again": {},
    "driver": {}, "driver-again": {}, "tex-cntl-first": {}, "tex-cntl-0": {TEX_CNTL_C: FLUSH | ALPHA_ENABLE},
}
BLENDED = "enable", "driver", "driver-again"


@test(requires=RAGE128_GL, cases=list(CURSORS), seed=1)
def r128_scaler_cursor(t, case):
    """Mac OS X 10.3's first colour cursor, as MAME logged it: 32x32 texels of ARGB8888, blend factors in MISC_3D_STATE_CNTL_REG, a texel's alpha in SCALE_3D_CNTL, and TEX_CNTL_C only a flush, without bit 9. exact is
    all of it but for one write, 0x300 to TEX_CNTL after MISC_3D_STATE_CNTL_REG. Without that it's copied (run 20261228-091455), and only bit 9 changes it. driver: with it. driver-again: and a second one after
    it. tex-cntl-first: before TEX_CNTL_C, which should undo it. tex-cntl-0: bit 9 set in TEX_CNTL_C and cleared in TEX_CNTL. The other cases change one thing in exact. tex-last: TEX_CNTL_C after MISC_3D_STATE_CNTL_REG. after-enable: bit 9 set and cleared again. gmc-c: set up through the 3D context's copies, as Mac OS X does.
    again: a second one below it, only its place and size written."""
    v = {**OSX, **CURSORS[case]}
    order = [SCALE_3D_CNTL, TEX_CNTL_C, MISC_3D] if "tex-last" not in case else [SCALE_3D_CNTL, MISC_3D, TEX_CNTL_C]
    late = [(TEX_CNTL_C, FLUSH | ALPHA_ENABLE)] if case == "after-enable" else []
    if case.startswith("gmc-c"):
        late += [(S.DST_PITCH_OFFSET_C, P.pitch_offset(0, 64)), (S.DP_GUI_MASTER_CNTL_C, OSX_GMC), (S.SC_TOP_LEFT_C, 0), (S.SC_BOTTOM_RIGHT_C, pair(63, 63))]
    late += [(S.PRIM_TEX_CNTL_C, v[S.PRIM_TEX_CNTL_C]), (SCALE_COMBINE, v[SCALE_COMBINE])] + [(reg, v[reg]) for reg in order]
    if case.startswith("driver"):
        late += [(TEX_CNTL, 0x300)]
    if case == "tex-cntl-0":
        late += [(TEX_CNTL, 0)]
    if case == "tex-cntl-first":
        late.insert(0, (TEX_CNTL, 0x300))
    source = noise(t, 32, 32)
    more = dict(then=[(SCALE_DST_X_Y, pair(5, 32)), (SCALE_DST_HEIGHT_WIDTH, pair(28, 32))], rect=(5, 3, 37, 60)) if case.endswith("again") else {}
    got = draw(t, source, (32, 28), (5, 3), watch=(TEX_CNTL, TEX_CNTL_C, SCALE_3D_CNTL, MISC_3D), late=late, **more)
    keep(t, got, source)
    t.result("registers afterwards", {R.NAMES.get(reg, f"{reg:#06x}"): x for reg, x in got.regs.items()})
    texel = card(source, dict(misc=v[MISC_3D], cntl=v[SCALE_3D_CNTL] & MAP_ALPHA))
    old = lambda i, j: got.pixel(got.before, i, j)          # noqa: E731
    for name, top in (("fits", 3), ("fits, the second one", 32)) if case.endswith("again") else (("fits", 3),):
        got.at, got.rect = (5, top), (5, top, 37, top + 28)
        below = lambda i, j, top=top: old(i + 5, j + top)       # noqa: E731
        judge(t, got, {"blended": lambda i, j: blend(texel(i, j), below(i, j), 4, 5), "copied": texel, "blended, factor 1": lambda i, j: blend(texel(i, j), below(i, j), 1, 5), "nothing": lambda i, j: None},
              "blended" if case in BLENDED else "copied", what=name)


# ------------------------------------------------------------ destinations

def shorten(c, name, cut):
    """An ARGB8888 colour as a pixel of that format."""
    out = 0
    for v, (at, n) in zip(X.split(c), X.LAYOUT[name]):
        if n:
            out |= min(cut(v, n), (1 << n) - 1) << at
    return out


TABLE = ((0, 8, 2, 10), (12, 4, 14, 6), (3, 11, 1, 9), (15, 7, 13, 5))


def dithered(c, name, x, y):
    """By the 3D engine's table (rage128_3d_pipe.py); x and y are the pixel's place on the surface."""
    out, less = 0, TABLE[y & 3][(x + 2 * (y >> 2 & 1)) & 3]
    for k, (v, (at, n)) in enumerate(zip(X.split(c), X.LAYOUT[name])):
        if n > 1:
            s = v * ((1 << n) - 1) + (((v >> 6) + 1) << n - 2 if k == 2 else ((v >> 7) + 1) << n - 1) - 1 >> 4
            v = s + 15 - less >> 4
        elif n:
            v >>= 7
        else:
            continue
        out |= min(v, (1 << n) - 1) << at
    return out


DITHERS = {"": (0, 0), "-round": (0, ROUND), "-table": (DITHER, DITHER_TABLE | DITHER_INIT), "-table-round": (DITHER, DITHER_TABLE | DITHER_INIT | ROUND), "-diffuse": (DITHER, DITHER_INIT)}
DSTS = [f"{f}{d}" for f in ("565", "1555") for d in DITHERS] + ["4444", "4444-round", "332", "332-round", "332-table", "8bpp", "8bpp-ci8", "24bpp", "8888-table", "565-shifted-table",
                                                                "565-from565", "1555-from1555", "565-filtered"]


@test(requires=RAGE128_GL, cases=DSTS, seed=1)
def r128_scaler_dst(t, case):
    """Random ARGB8888 texels, one to one, into other formats. round: SCALE_3D_CNTL ROUND_EN. table, diffuse: TEX_CNTL_C's dither bit with either SCALE_DITHER. shifted: a rectangle that starts at 5, 3. 8bpp:
    destination datatype 2; ci8: from palette indices. from: a source of the same format. filtered: enlarged with the filter."""
    name, *more = case.split("-")
    how = next((d for d in sorted(DITHERS, key=len, reverse=True) if d and case.endswith(d)), "")
    tex, cntl = DITHERS[how]
    dst = {"8888": SURFACE_8888, "8bpp": ("8bpp", 2), "24bpp": ("rgb888", 5)}.get(name) or X.FORMATS[name]
    fmt = CI8 if "ci8" in more else {"from565": RGB565, "from1555": ARGB1555}.get(more[0] if more else "", ARGB8888)
    palette = [t.rng.getrandbits(16) for _ in range(256)] if fmt == CI8 else None
    source = noise(t, fmt=fmt, palette=palette)
    soft = "filtered" in more
    at = (5, 3) if "shifted" in more else (0, 0)
    state = dict(tex=tex, cntl=cntl | MAP_ALPHA, palette=palette, misc=FILTERED if soft else NEAREST, inc=(0x6B30, 0x4D70) if soft else (ONE, ONE))
    got = draw(t, source, (56, 56), at, dst=dst, **state)
    keep(t, got, source)
    colour = card(source, state)
    if name == "24bpp":
        judge(t, got, {"red, green, blue": lambda i, j: colour(i, j) & 0xFFFFFF}, "red, green, blue", channels=((16, 8), (8, 8), (0, 8)))
        return
    if name == "8888":
        judge(t, got, {"as without dithering": colour}, "as without dithering")
        return
    as_name = "332" if name == "8bpp" else name
    readings = {s: (lambda i, j, cut=cut: shorten(colour(i, j), as_name, cut)) for s, cut in X.SHORTEN.items()}
    readings["the table"] = lambda i, j: dithered(colour(i, j), as_name, i + at[0], j + at[1])
    readings["the table, from the rectangle's corner"] = lambda i, j: dithered(colour(i, j), as_name, i, j)
    if name == "8bpp":
        readings["red"] = lambda i, j: colour(i, j) >> 16 & 255
    if name == "1555":                  # alpha is never rounded
        readings["half added, but not to alpha"] = lambda i, j: shorten(colour(i, j), name, X.SHORTEN["half added"]) & 0x7FFF | colour(i, j) >> 31 << 15
    expect = "red" if name == "8bpp" else None if how == "-diffuse" else "the table" if "table" in more else "cut" if "round" not in more or name == "4444" \
        else "half added, but not to alpha" if name == "1555" else "half added"
    judge(t, got, readings, expect, channels=[c for c in X.LAYOUT[as_name] if c[1]])
    if how == "-diffuse":               # not repeatable to the pixel, but on average
        off = {}
        for k, (place_, n) in enumerate(X.LAYOUT[name]):
            if n > 1:
                diff = [(got.pixel(got.after, i + at[0], j + at[1]) >> place_ & (1 << n) - 1) - X.split(colour(i, j))[k] * ((1 << n) - 1) / 255 for j in range(56) for i in range(56)]
                off["argb"[k]] = [round(sum(diff) / len(diff), 3), round(max(map(abs, diff)), 2)]
        t.result("steps off, on average and at most", off)


# ------------------------------------------------------------ keys

KEYS = [f"{d}-{w}" for d in ("8888", "565", "1555") for w in ("copy", "odd", "double", "filtered")] + ["8888-draw-equal", "565-draw-equal", "8888-destination", "565-destination", "8888-both", "8bpp-copy", "8888-start1", "565-start1"] \
    + ["3d-differs", "3d-matches", "3d-matches-565", "3d-off", "mask", "mask-filtered", "mask-off"]


@test(requires=RAGE128_GL, cases=KEYS, seed=1)
def r128_scaler_key(t, case):
    """A third of the texels have the key's colour. d-: the 2D compare on a destination of that format, the key being the pixel that colour becomes there. odd: a rectangle
    7 pixels from the left and 41 wide; so are the enlarged ones placed, or both pixels of a pair would show the same texel. draw-equal: draws only what matches. destination: compares the old pixels, a third of which match. 3d: CLR_CMP_FCN_3D and TEX_CNTL_C bit 12, with CLR_CMP_CLR_3D the texel
    as it's stored (off: without bit 12). start1: from the second texel on. mask: TEX_CNTL_C bit 13, with a third of the texels' alpha 0 (off: without SCALE_3D_CNTL bit 30).
    A pixel "goes by" itself, by the other one of its aligned pair on the surface, or by its neighbour on one side."""
    first, *more = case.split("-")
    what = "-".join(more)
    two_d = first not in ("3d", "mask")
    name = first if two_d else "8888"
    dst = {"8888": SURFACE_8888, "8bpp": ("8bpp", 2)}.get(name) or X.FORMATS[name]
    fmt = RGB565 if first == "3d" and "565" in more else ARGB8888
    n = T.BITS[fmt] // 8
    key = t.rng.getrandbits(8 * n)
    texels = []
    for _ in range(64 * 64):
        c, hit = t.rng.getrandbits(8 * n), t.rng.randrange(3) == 0
        texels.append((c & 0xFFFFFF if hit else c | 1 << 24) if first == "mask" else key if hit else c)
    source = Source(b"".join(c.to_bytes(n, "little") for c in texels), 64, 64, fmt)
    soft = "filtered" in more
    inc = (ONE // 2, ONE // 2) if "double" in more or soft else (ONE, ONE)
    at, out = ((7, 5), (41, 37)) if "odd" in more else ((7, 4), (48, 48)) if inc != (ONE, ONE) else ((8, 4), (48, 48))
    as_name = "332" if name == "8bpp" else name
    pixel = {"8888": lambda c: c, "8bpp": lambda c: c >> 16 & 255}.get(name, lambda c: shorten(c, as_name, X.SHORTEN["cut"]))
    state, before = dict(misc=FILTERED if soft else NEAREST, inc=inc, acc=(ONE, 0) if "start1" in more else (0, 0)), None
    colour = card(source, state)
    become = lambda i, j: pixel(colour(i, j))       # noqa: E731
    if two_d:
        key = pixel(key | 0xFF000000)
        old_key = t.rng.getrandbits(8 * R.DATATYPE_BY_NAME[dst[0]][1])
        size = R.DATATYPE_BY_NAME[dst[0]][1]
        before = b"".join((old_key if t.rng.randrange(3) == 0 else t.rng.getrandbits(8 * size)).to_bytes(size, "little") for _ in range(4096))
        wanted = R.CMP_EQ if "equal" in more else R.CMP_NE
        cntl = {"destination": R.CLR_CMP_SRC_DEST | wanted << 8, "both": R.CLR_CMP_SRC_BOTH | wanted << 8 | wanted}.get(what, R.CLR_CMP_SRC_SOURCE | wanted)
        state["after_gmc"] = [(R.CLR_CMP_CNTL, cntl), (R.CLR_CMP_CLR_SRC, key), (R.CLR_CMP_CLR_DST, old_key), (R.CLR_CMP_MASK, 0xFFFFFFFF)]
    elif first == "3d":
        fn = 2 if "differs" in more else 3
        state["misc"] |= fn << 30        # and again last: some values of SCALE_3D_DATATYPE clear the function
        state.update(tex=0 if what == "off" else KEY_ENABLE, late=[(CLR_CMP_CLR_3D, key), (CLR_CMP_MSK_3D, 0xFFFFFFFF), (MISC_3D, state["misc"])])
    else:
        state.update(tex=ALPHA_MASK, cntl=0 if what == "off" else MAP_ALPHA)
    got = draw(t, source, out, at, dst=dst, before=before, draws=False, **state)
    keep(t, got, source)
    t.result("key", key)
    x0, w = at[0], out[0]
    others = {"itself": lambda i: i, "the other of its pair": lambda i: (i + x0 ^ 1) - x0, "the one before": lambda i: i - 1, "the one after": lambda i: i + 1}

    def left_out(i, j):
        if two_d:
            source_ok = R.compare_pass(cntl | 3 << 24 if what == "destination" else R.CLR_CMP_SRC_SOURCE | cntl & 7, 0xFFFFFFFF, key, 0, become(i, j), 0, got.bpp)
            return not source_ok
        return first == "3d" and (source.raw(i, j) != key) == (fn == 2)         # the mask is in card()

    def reading(other, destination=True):
        def at_pixel(i, j):
            if destination and what in ("destination", "both") and got.pixel(got.before, i + x0, j + at[1]) == old_key:
                return None
            k = other(i)
            if not 0 <= k < w:          # past the rectangle's end: whatever the card did
                return got.pixel(got.after, i + x0, j + at[1])
            return None if left_out(k, j) else (shown(i, j))
        return at_pixel
    shown = become if two_d else card(source, state)
    readings = {f"goes by {n}": reading(f) for n, f in others.items()}
    readings.update({"no key": shown, "nothing": lambda i, j: None})
    judge(t, got, readings, "no key" if "off" in more or first == "mask" else "goes by the other of its pair" if two_d and x0 & 1 else "goes by itself", channels=((24, 8), (16, 8), (8, 8), (0, 8)) if name == "8888" else [c for c in X.LAYOUT[as_name] if c[1]])


# ------------------------------------------------------------ clipping and the rest of the 2D state

LTR, TTB = R.DST_X_LEFT_TO_RIGHT, R.DST_Y_TOP_TO_BOTTOM
WIDE = (0, 0, 64, 64)
CLIPS = {
    "scissor": dict(after_gmc=[(R.SC_TOP_LEFT, pair(13, 17)), (R.SC_BOTTOM_RIGHT, pair(40, 44))]), "scissor-c": dict(after_gmc=[(S.SC_TOP_LEFT_C, pair(13, 17)), (S.SC_BOTTOM_RIGHT_C, pair(40, 44))]),
    "scissor-double": dict(after_gmc=[(R.SC_TOP_LEFT, pair(13, 17)), (R.SC_BOTTOM_RIGHT, pair(40, 44))], inc=(ONE // 2, ONE // 2)),
    "scissor-filtered": dict(after_gmc=[(R.SC_TOP_LEFT, pair(13, 17)), (R.SC_BOTTOM_RIGHT, pair(40, 44))], inc=(0x6000, 0x6000), misc=FILTERED),
    "source-scissor": dict(after_gmc=[(R.SRC_SC_BOTTOM_RIGHT, pair(9, 12))]), "minus": dict(at=(-6, -4)), "minus-double": dict(at=(-6, -4), inc=(ONE // 2, ONE // 2)), "minus-odd": dict(at=(-5, -3), inc=(0x6000, 0x6000)),
    "past-the-end": dict(at=(30, 40)), "right-to-left": dict(after_gmc=[(R.DP_CNTL, TTB)]), "bottom-up": dict(after_gmc=[(R.DP_CNTL, LTR)]), "backwards": dict(after_gmc=[(R.DP_CNTL, 0)]),
    "xor": dict(gmc=R.gmc(6, brush=R.BRUSH_NONE, rop=0x66)), "not": dict(gmc=R.gmc(6, brush=R.BRUSH_NONE, rop=0x33)), "brush": dict(gmc=R.gmc(6, rop=0xC0), after_gmc=[(R.DP_BRUSH_FRGD_CLR, 0xFF0FF0C3)]),
    "write-mask": dict(after_gmc=[(R.DP_WRITE_MASK, 0x0FF0F0FF)]), "empty-w": dict(out=(0, 20)), "empty-h": dict(out=(20, 0)), "one-pixel": dict(out=(1, 1)), "one-wide": dict(out=(1, 30)),
}


@test(requires=RAGE128_GL, cases=list(CLIPS), seed=1)
def r128_scaler_clip(t, case):
    """A source that holds its own coordinates, 50x46 pixels at 6, 4 or where the case says. Does the walk go on under what's clipped? Backwards: DP_CNTL's directions; the rectangle may go left of
    or up from its corner, so anything may change. brush: source AND a solid brush."""
    o = dict(CLIPS[case])
    at, out = o.pop("at", (6, 4)), o.pop("out", (50, 46))
    turned = any(reg == R.DP_CNTL for reg, _ in o.get("after_gmc", ()))
    if turned:
        at, out = (40, 40), (24, 20)
    source = noise(t, 128, 128) if o.get("misc") == FILTERED else coordinates()
    clip = (17, 13, 45, 41) if case.startswith("scissor") else None
    empty = 0 in out
    hangs = case in ("right-to-left", "backwards")
    got = draw(t, source, out, at, rect=WIDE if turned or empty else None, draws=not empty and not hangs, hangs=hangs, **o)
    t.save("before", got.before)
    shown = card(source, o)
    whole = got.rect == WIDE
    old = lambda i, j: got.pixel(got.before, i + at[0], j + at[1])      # noqa: E731
    inside = lambda i, j: (0 <= i < out[0] and 0 <= j < out[1]) if whole else True           # noqa: E731

    def boxed(f, box=clip):
        return lambda i, j: f(i, j) if inside(i, j) and (not box or box[0] <= i + at[0] < box[2] and box[1] <= j + at[1] < box[3]) else None
    readings = {"as asked, clipped": boxed(shown), "nothing": lambda i, j: None}
    expect = {"xor": "the ROP", "not": "the ROP", "brush": "the ROP", "write-mask": "masked", "bottom-up": "up, with the corner"}.get(case, "as asked, clipped")
    if clip:
        readings["the walk starts at the scissor"] = boxed(lambda i, j: shown(i + at[0] - clip[0], j + at[1] - clip[1]) if i + at[0] >= clip[0] and j + at[1] >= clip[1] else None)
        readings["not clipped"] = boxed(shown, None)
    if at[0] < 0:
        readings["the walk starts at the surface's edge"] = lambda i, j: shown(i + at[0], j + at[1])
    if case == "source-scissor":
        readings["source clipped"] = lambda i, j: shown(i, j) if i <= 12 and j <= 9 else None
    if case in ("xor", "not", "brush"):
        rop = o["gmc"] >> 16 & 255
        readings["the ROP"] = lambda i, j: R.rop3(rop, 0xFF0FF0C3, shown(i, j), old(i, j))
    if case == "write-mask":
        readings["masked"] = lambda i, j: shown(i, j) & 0x0FF0F0FF | old(i, j) & ~0x0FF0F0FF & 0xFFFFFFFF
    if turned:                          # from the corner the other way, mirrored or not
        for name, sx, sy in (("left", -1, 1), ("up", 1, -1), ("left and up", -1, -1)):
            for far in (0, 1):          # does the corner itself count?
                def mirrored(i, j, sx=sx, sy=sy, far=far):
                    a, b = (i if sx > 0 else -i - far), (j if sy > 0 else -j - far)
                    return shown(a, b) if 0 <= a < out[0] and 0 <= b < out[1] else None
                readings[f"{name}, {'without' if far else 'with'} the corner"] = mirrored
        changed = [(x, y) for y in range(64) for x in range(64) if got.pixel(got.before, x, y) != got.pixel(got.after, x, y)]
        t.result("changed", [min(x for x, _ in changed), min(y for _, y in changed), max(x for x, _ in changed), max(y for _, y in changed)] if changed else None, pixels=len(changed))
    judge(t, got, readings, None if hangs else expect)


# ------------------------------------------------------------ again

THREE_D = [S.PRIM_TEX_CNTL_C, S.PRIM_TEXTURE_COMBINE_CNTL_C, S.TEX_SIZE_PITCH_C, S.PRIM_TEX_0_OFFSET_C, S.PRIM_TEX_0_OFFSET_C + 4, S.SEC_TEX_CNTL_C, TEX_CNTL, TEX_CNTL_C]
BLOCK = [SCALE_SRC_HEIGHT_WIDTH, SCALE_OFFSET_0, SCALE_PITCH, SCALE_X_INC, SCALE_Y_INC, SCALE_HACC, SCALE_VACC, SCALE_DST_X_Y, SCALE_START, SCALE_COMBINE, SCALE_3D_DATATYPE]
KEPT = {SCALE_SRC_HEIGHT_WIDTH: 0x07FF0FFF, SCALE_OFFSET_0: 0x03FFFFFF, SCALE_PITCH: 0xC01F01FF, SCALE_X_INC: 0xFFFFFFFF, SCALE_Y_INC: 0xFFFFFFFF, SCALE_HACC: 0x0FFFFFFF, SCALE_VACC: 0x0FFFFFFF, SCALE_DST_X_Y: 0,
        SCALE_START: 0x30000000, SCALE_COMBINE: 0x0E3FFCFF, SCALE_3D_DATATYPE: 0xC3FF03FF}
AFTERWARDS = BLOCK + [SCALE_DST_HEIGHT_WIDTH, SCALE_3D_CNTL, MISC_3D, TEX_CNTL, R.DST_X, R.DST_Y, R.DST_OFFSET, R.DST_PITCH, R.DP_GUI_MASTER_CNTL, R.DP_CNTL, R.SRC_OFFSET, R.SRC_PITCH]
AGAIN = {"place": [(SCALE_DST_X_Y, pair(2, 32)), (SCALE_DST_HEIGHT_WIDTH, pair(24, 28))], "size-only": [(SCALE_DST_HEIGHT_WIDTH, pair(40, 28))],
         "start": [(SCALE_HACC, 40 * ONE), (SCALE_VACC, 30 * ONE), (SCALE_DST_X_Y, pair(2, 32)), (SCALE_DST_HEIGHT_WIDTH, pair(24, 28))],
         "gmc-between": [(R.DP_GUI_MASTER_CNTL, R.gmc(6, brush=R.BRUSH_NONE, rop=R.ROP_SRCCOPY)), (SCALE_DST_X_Y, pair(2, 32)), (SCALE_DST_HEIGHT_WIDTH, pair(24, 28))]}


@test(requires=RAGE128_GL, cases=list(AGAIN), seed=1)
def r128_scaler_again(t, case):
    """A rectangle of 28x24 at 1, 1 from texel 5, 3, then another one with only the case's registers written. Does it start from the same texel, or go on from where the first stopped? Logged: the texels each
    shows, and the registers afterwards."""
    source = coordinates()
    got = draw(t, source, (28, 24), (1, 1), acc=(5 * ONE, 3 * ONE), then=AGAIN[case], watch=AFTERWARDS, rect=WIDE)
    show = lambda x, y: (lambda c: [c & 0xFFF, c >> 12 & 0xFFF] if got.pixel(got.after, x, y) != got.pixel(got.before, x, y) else None)(got.pixel(got.after, x, y))         # noqa: E731
    first = [show(1, 1), show(28, 1), show(1, 24), show(28, 24)]
    t.result("first rectangle, corners", first)
    t.check("first rectangle", [[5, 3], [32, 3], [5, 26], [32, 26]], first)
    second = [show(1, 40), show(28, 40)] if case == "size-only" else [show(2, 32), show(29, 32), show(2, 55), show(29, 55)]
    t.result("second one, corners", second)
    if case != "gmc-between":           # which turns the scaler off
        t.check("second one", {"size-only": [[5, 42], [32, 42]], "start": [[40, 30], [67, 30], [40, 53], [67, 53]]}.get(case, first), second)
    changed = [(x, y) for y in range(64) for x in range(64) if got.pixel(got.before, x, y) != got.pixel(got.after, x, y)]
    t.result("changed", len(changed), rows=[min(y for _, y in changed), max(y for _, y in changed)] if changed else None, columns=[min(x for x, _ in changed), max(x for x, _ in changed)] if changed else None)
    t.result("registers afterwards", {R.NAMES.get(reg, f"{reg:#06x}"): v for reg, v in got.regs.items()})


@test(requires=RAGE128_GL, cases=["fn0", "fn1"], seed=1)
def r128_scaler_regs(t, case):
    """Each register but the one that draws, written with ones and with zeroes: the bits that stay, and the others in the block that change with it (0x19D8 may be another way to write the accumulators)."""
    card = R.card_for(t)
    block = BLOCK + THREE_D
    read = lambda b: {reg: b.read32(card.regs + reg) for reg in block}       # noqa: E731
    kept, also = {}, {}
    for reg in block:
        seen = []
        with t.rig.batch() as b:
            card.queue_writes(b, card.default_state(6, 64, 0) + [(R.DP_GUI_MASTER_CNTL, R.gmc(6)), (MISC_3D, SCALE_FN if case == "fn1" else 0)] + [(other, 0) for other in block])
            for value in (0, 0xFFFFFFFF, 0):
                card.queue_writes(b, [(reg, value)])
                card.wait_idle(b)
                seen.append(read(b))
        zero, ones, back = ({k: r.value for k, r in s.items()} for s in seen)
        name = R.NAMES.get(reg, f"{reg:#06x}")
        if reg in KEPT:
            t.check(f"{name}'s bits", KEPT[reg], ones[reg])
        kept[name] = f"{ones[reg]:08x}" + (f", {zero[reg]:08x} with zeroes" if zero[reg] else "")
        changed = {R.NAMES.get(k, f"{k:#06x}"): f"{ones[k]:08x}" for k in block if k != reg and ones[k] != zero[k]}
        if changed:
            also[name] = changed
        if back != zero:
            t.result(f"{name} doesn't go back", {R.NAMES.get(k, f"{k:#06x}"): [zero[k], back[k]] for k in block if back[k] != zero[k]})
    t.result("bits that stay", kept)
    t.result("also changed", also)


@test(requires=RAGE128_GL, cases=["plain", "x-bit13", "bit28", "bit29", "bit30", "bit31", "after"], seed=1)
def r128_scaler_hang(t, case):
    """0x19D8 with one more bit set than a start has: X 12:0 and Y 27:16 reach the accumulators, 31:30 are SCALE_PITCH's, 29:28 read back here. 28 hangs the engine, 13 and 29 do nothing. after: plain again."""
    bit = {"plain": 0, "after": 0, "x-bit13": 1 << 13}.get(case) if not case.startswith("bit") else 1 << int(case[3:])
    source, start = coordinates(128, 256), pair(5, 3)     # high enough for a pitch times 4
    got = draw(t, source, (50, 46), (6, 4), late=[(SCALE_START, start | bit)], watch=[SCALE_START, SCALE_PITCH, SCALE_HACC, SCALE_VACC], draws=False, hangs=True)
    t.result("registers", {R.NAMES[reg]: v for reg, v in got.regs.items()})
    t.check("the engine finishes", case != "bit28", got.finished)
    judge(t, got, {"as it should be": card(source, dict(start=start, pitch=bit & 3 << 30)), "nothing": lambda i, j: None}, "nothing" if case == "bit28" else "as it should be")
