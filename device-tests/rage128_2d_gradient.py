"""Rage 128 GL: rectangles filled with a colour gradient by direct register writes, with the CCE off (step 4b).

With SCALE_3D_FN 2 the engine takes a rectangle's colours from the 3D engine's interpolators, whose steps and starts are in registers from 0x1A40 on. ATI's Windows XP driver
(6.13.10.5004) draws GradientFill's two rectangle modes so: SCALE_3D_CNTL 0x82, a DP_GUI_MASTER_CNTL with bit 27 and ROP 0xCC, nine registers from 0x1A40 in a row, and a rectangle. Mac OS X's OpenGL writes
the same nine and alpha's three.

  r128_grad_regs      0x1A40-0x1ABC: the bits that read back, and what else changes with them
  r128_grad_map       each of them on its own: which channel, and is it a start, a step across or a step down? spec, fog: with specular light or fog on, in the hope that some of the others are theirs
  r128_grad_walk      the rule for a pixel: random starts and steps, with fractions, past both ends of a channel's range
  r128_grad_trigger   which register starts it, with which DP_GUI_MASTER_CNTL; xp: the Windows XP driver's way
  r128_grad_setup     what the 3D engine's state does to it: SETUP_CNTL's colour function, SCALE_3D_FN 3, the texture combiner
  r128_grad_bits      SETUP_CNTL bit by bit: all of it at ones puts the rectangle somewhere else
  r128_grad_again     a second rectangle with nothing written but its place and size, and the registers after the first
  r128_grad_dst       destination formats, cut, rounded and dithered
  r128_grad_pixel     blending, the alpha test, ROPs, the write mask, the 2D colour compare
  r128_grad_clip      scissors, places left of and above the surface, bottom to top and right to left, and last a textured rectangle, which hangs the engine

What runs 20261228-095202 and -095501 say:

  - Three registers a channel, step across, step down, start: red 0x1A40, green 0x1A4C, blue 0x1A58, alpha 0x1A88. Specular red, green and blue are at 0x1A64, 0x1A70 and 0x1A7C, added with TEX_CNTL_C bit 11, and the
    fog factor at 0x1A94, with bit 7. All are 9.16 with the last 4 bits dropped; steps are signed. While SCALE_3D_FN is 0 writes to them are ignored.
  - A pixel's level is the start plus the steps to its column and row, modulo 512: 0-255 is shown as it is, 256-383 as 255 and 384-511 as 0. That gives every pixel, over 700 columns too.
  - The scaler's trigger draws it, and so do DST_HEIGHT_WIDTH and DST_WIDTH_HEIGHT, if the ROP takes the source and DP_GUI_MASTER_CNTL has bit 27, or was written before SCALE_3D_FN.
  - A rectangle moves the starts on by its rows: the next one goes on below it unless they're written again.
  - Blending, the alpha test, dithering, rounding, ROPs and the write mask are the 3D engine's and the scaler's; so is the 2D source compare's wrong pixel in rectangles that start at an odd one
    (the first column goes by the one on its right here). The combiner
    and SETUP_CNTL's colour function do nothing, and SCALE_3D_FN 3 is like 2.
  - Scissors and the surface's edges cut it without moving it. Right to left works, the steps across being taken leftwards. Bottom to top the first row already has two steps
    down added, less two units of the last bit kept.
  - While SETUP_CNTL bit 0 is set, DP_CNTL's directions don't take: everything goes right to left and bottom to top, and after it's cleared too until DP_CNTL is written again.
  - With a texture the engine hangs a few rows down.

The first run's cases from r128_grad_setup's "ones" on are worthless: it left SETUP_CNTL full of ones. Every case writes that now.

"fits": the readings with the pixels each gets wrong, best first. Every picture is kept, with the registers' values, so that a rule thought of later can be tried on it.

A surface is 64x64 random pixels at offset 0.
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
V = C.models_from("rage128_2d_scaler")
R, S, X, P, pair, judge = V.R, V.S, V.X, V.P, V.pair, V.judge
REGISTER_NAMES = R.REGISTER_NAMES       # for tools/compare.py
RAGE128_GL = C.RAGE128_GL

FIRST = 0x1A40
COLOURS = [FIRST + 4 * n for n in range(24)]             # triples
REST = [0x1AA0 + 4 * n for n in range(8)]
ONE = 1 << 16                           # a level, if they're 16.16 as elsewhere
SCALE_3D_CNTL, MISC_3D, TEX_CNTL_C = V.SCALE_3D_CNTL, V.MISC_3D, V.TEX_CNTL_C
SHADE = 2 << 8                          # MISC_3D_STATE_CNTL_REG SCALE_3D_FN 2
TABLE, ROUND = 1 << 1, 1 << 4           # SCALE_3D_CNTL
DITHER, ALPHA_ENABLE, ALPHA_TEST = V.DITHER, V.ALPHA_ENABLE, V.ALPHA_TEST       # TEX_CNTL_C
CHANNELS = "ARGB"
CARD = "the card's rules"
SURFACE_8888 = V.SURFACE_8888
SOURCE = V.SOURCE


def setup(t):
    V.setup(t)


# ------------------------------------------------------------ drawing

TRIGGERS = {
    "scaler": lambda at, out: [(V.SCALE_DST_X_Y, pair(at[0], at[1])), (V.SCALE_DST_HEIGHT_WIDTH, pair(out[1], out[0]))],
    "height-width": lambda at, out: [(R.DST_Y_X, pair(at[1], at[0])), (R.DST_HEIGHT_WIDTH, pair(out[1], out[0]))],
    "width-height": lambda at, out: [(R.DST_Y_X, pair(at[1], at[0])), (R.DST_WIDTH_HEIGHT, pair(out[0], out[1]))],
}


def writes_for(values, code, misc=SHADE, cntl=0, tex=0, gmc=None, after_gmc=(), late=()):
    """The state for a gradient. values: {register: value}, the others from 0x1A40 to 0x1ABC being 0. cntl: SCALE_3D_CNTL's own bits. late: last."""
    shared = (misc >> 8 & 3) << 6 | (misc >> 10 & 1) << 8 | misc & 0x07FF7000
    writes = [(R.DP_GUI_MASTER_CNTL, (R.gmc(code, brush=R.BRUSH_NONE, rop=R.ROP_SRCCOPY) if gmc is None else gmc) | S.GMC_3D_FCN_EN)] + list(after_gmc)
    writes += [(SCALE_3D_CNTL, cntl | shared), (MISC_3D, misc), (TEX_CNTL_C, V.FLUSH | tex)] + V.CLEAN + [(V.SCALE_COMBINE, V.COMBINE), (V.SCALE_3D_DATATYPE, V.ARGB8888)]
    writes += [(S.SETUP_CNTL, 0), (S.SOLID_COLOR, 0), (S.FOG_COLOR_C, 0)]
    return writes + [(reg, values.get(reg, 0)) for reg in COLOURS + REST] + list(late)


def draw(t, writes, out, at=(9, 6), size=(64, 64), dst=SURFACE_8888, before=None, name="after", trigger="scaler", then=(), watch=(), rect=None, hangs=False, draws=True, source=None, keep=True):
    """Draw a rectangle of out pixels and read the surface back. rect: what may change, if it isn't the rectangle. hangs: it may, so only log it. keep: save the pictures."""
    card = R.card_for(t)
    got = V.Got()
    got.w, got.h = size
    got.bpp = R.DATATYPE_BY_NAME[dst[0]][1]
    got.pitch, got.at, got.out = got.w * got.bpp, at, out
    got.before = before or random.Random(t.rng.random()).randbytes(got.pitch * got.h)
    for place, data in [(0, got.before)] + ([(SOURCE, source)] if source else []):
        t.rig.write_block(card.vram + place, data, 4)
        if t.rig.read_block(card.vram + place, len(data), 4) != data:
            raise RuntimeError("VRAM doesn't hold what's written to it, before any drawing: ./pcipoke reboot, then rerun")
    card.flush_pixel_cache()
    limit = pair(got.h - 1, got.w - 1)
    base = [(reg, limit if reg in (R.DEFAULT_SC_BOTTOM_RIGHT, R.SC_BOTTOM_RIGHT) else value) for reg, value in card.default_state(dst[1], got.w, 0)]
    got.finished = True
    try:
        with t.rig.batch() as b:
            card.queue_writes(b, base + writes + TRIGGERS[trigger](at, out) + list(then))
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
    got.after = t.rig.read_block(card.vram, len(got.before), 4)
    left, top, right, bottom = rect or (max(at[0], 0), max(at[1], 0), min(at[0] + out[0], got.w), min(at[1] + out[1], got.h))
    got.rect = left, top, right, bottom
    if keep:
        t.stream_note("image", format=dst[0], pitch=got.pitch)
        t.save(name, got.after)
        t.save(name.replace("after", "before") if "after" in name else name + "_before", got.before)
        if hangs:
            t.result("the engine finishes", got.finished)
        else:
            t.check("the engine finishes", True, got.finished)
        stray = [(x, y) for y in range(got.h) for x in range(got.w) if not (left <= x < right and top <= y < bottom) and got.pixel(got.before, x, y) != got.pixel(got.after, x, y)]
        t.check("pixels changed outside the rectangle", 0, len(stray), inputs={"first": stray[:4]})
        if draws:
            t.check("something drawn", True, got.after != got.before)
    return got


def planes(got, w=8, h=8):
    """Each channel's (start, step across, step down) in the picture's rectangle, in levels, or None if it isn't a plane there."""
    x0, y0 = got.at
    out = {}
    for name, k in zip(CHANNELS, (24, 16, 8, 0)):
        c = [[got.pixel(got.after, x0 + i, y0 + j) >> k & 255 for i in range(w)] for j in range(h)]
        s, dx, dy = c[0][0], c[0][1] - c[0][0], c[1][0] - c[0][0]
        out[name] = (s, dx, dy) if all(c[j][i] == s + i * dx + j * dy for j in range(h) for i in range(w)) else None
    return out


FOUND = {}                              # {(channel, "start" / "across" / "down"): register}, once find() has asked


def find(t):
    """Which register holds what: a rectangle of 8x8 with each at 8 levels and the others 0. A start gives 8 everywhere, a step 0 to 56 one way."""
    if not FOUND:
        for reg in COLOURS:
            for channel, plane in planes(draw(t, writes_for({reg: 8 * ONE}, 6), (8, 8), (4, 4), size=(16, 16), keep=False)).items():
                kind = plane and {(8, 0): "across", (0, 8): "down"}.get(plane[1:], "start" if plane == (8, 0, 0) else None)
                if kind:
                    FOUND[channel, kind] = reg
    t.result("registers", {f"{c} {k}": f"{reg:#06x}" for (c, k), reg in sorted(FOUND.items(), key=lambda kv: kv[1])})
    if len(FOUND) < 12:
        t.result("not found", [f"{c} {k}" for c in CHANNELS for k in ("start", "across", "down") if (c, k) not in FOUND])
    return FOUND


# ------------------------------------------------------------ the model

def clamp(v, wrap=512, low=128):
    """Levels as the two pictures have them: modulo wrap, of which the last low are below 0."""
    v %= wrap
    return 0 if v >= wrap - low else min(v, 255)


def shade(wanted, middle=False, cut=4, **how):
    """The card's colour at column i and row j, as ARGB8888. wanted: {channel: (start, step across, step down)}, 16.16 and signed. middle: at a pixel's middle, not its corner. cut: that many low bits
    don't count."""
    def at(i, j):
        out = 0
        for c in CHANNELS:
            s, dx, dy = wanted[c]
            dx, dy = dx >> cut << cut, dy >> cut << cut
            v = s + i * dx + j * dy + ((dx + dy) // 2 if middle else 0)
            out = out << 8 | clamp(v >> 16, **how)
        return out
    return at


def rounded(c, name):
    """With half a step added, but not to alpha."""
    whole = V.shorten(c, name, X.SHORTEN["half added"])
    return whole & 0x7FFF | c >> 31 << 15 if name == "1555" else whole


def readings_for(wanted, change=lambda c: c):
    """change: what becomes of an ARGB8888 colour on its way to the surface."""
    all_of = {CARD: shade(wanted), "the pixel's middle": shade(wanted, middle=True), "all bits": shade(wanted, cut=0), "without 5 low bits": shade(wanted, cut=5),
              "modulo 1024": shade(wanted, wrap=1024, low=512), "never wrapping": shade(wanted, wrap=1 << 20, low=1 << 19), "half of 512 below 0": shade(wanted, low=256),
              "nothing": lambda i, j: None}
    return {name: (lambda i, j, f=f: None if f(i, j) is None else change(f(i, j))) for name, f in all_of.items()}


def registers(t, wanted):
    where = find(t)
    t.result("wanted", {c: [hex(v & 0xFFFFFFFF) for v in vs] for c, vs in wanted.items()})
    return {where[c, k]: v & 0xFFFFFFFF for c, vs in wanted.items() for k, v in zip(("start", "across", "down"), vs) if (c, k) in where}


def ramp(t, low=40, high=120, step=1.5):
    """Random planes that stay inside 0-255 over 40 pixels or so."""
    r = lambda: t.rng.randrange(int(-step * ONE), int(step * ONE))         # noqa: E731
    return {c: (t.rng.randrange(low * ONE, high * ONE), r(), r()) for c in CHANNELS}


# ------------------------------------------------------------ the registers

@test(requires=RAGE128_GL, cases=["fn0", "fn2"], seed=1)
def r128_grad_regs(t, case):
    """Each written with ones and with zeroes, nothing being drawn: the bits that stay, and the others that change with it, the scaler's and the 3D engine's among them."""
    card = R.card_for(t)
    block = COLOURS + REST + V.BLOCK + V.THREE_D + [S.SETUP_CNTL, S.SOLID_COLOR]
    kept, also = {}, {}
    for reg in COLOURS + REST:
        seen = []
        with t.rig.batch() as b:
            card.queue_writes(b, card.default_state(6, 64, 0) + [(MISC_3D, SHADE if case == "fn2" else 0)] + [(other, 0) for other in block])
            for value in (0, 0xFFFFFFFF, 0):
                card.queue_writes(b, [(reg, value)])
                card.wait_idle(b)
                seen.append({other: b.read32(card.regs + other) for other in block})
        zero, ones, back = ({k: r.value for k, r in s.items()} for s in seen)
        name = lambda k: R.NAMES.get(k, f"{k:#06x}")          # noqa: E731
        kept[name(reg)] = f"{ones[reg]:08x}" + (f", {zero[reg]:08x} with zeroes" if zero[reg] else "")
        changed = {name(k): f"{ones[k]:08x}" for k in block if k != reg and ones[k] != zero[k]}
        if changed:
            also[name(reg)] = changed
        if back != zero:
            t.result(f"{name(reg)} doesn't go back", {name(k): [zero[k], back[k]] for k in block if back[k] != zero[k]})
    t.result("bits that stay", kept)
    t.result("also changed", also)


OTHERS = COLOURS[9:18] + COLOURS[21:]


@test(requires=RAGE128_GL, cases=["none"] + [f"{r:04x}" for r in COLOURS + REST] + ["spec", "fog"] + [f"spec-{r:04x}" for r in OTHERS] + [f"fog-{r:04x}" for r in OTHERS], seed=1)
def r128_grad_map(t, case):
    """One register at 8 levels, the others 0: each channel's plane (start, step across, step down), and where it isn't one, its corners. spec, fog: with TEX_CNTL_C's bit for it, on grey 40 everywhere, and
    white fog."""
    on, _, reg = case.rpartition("-") if "-" in case else (case, "", "") if case in ("spec", "fog", "none") else ("", "", case)
    values = {int(reg, 16): 8 * ONE} if reg else {}
    more = {}
    if on in ("spec", "fog"):
        values.update({r: 0x40 * ONE for r in (0x1A48, 0x1A54, 0x1A60, 0x1A90)})
        more = dict(tex=S.SPEC_LIGHT_ENABLE if on == "spec" else S.FOG_ENABLE, late=[(S.FOG_COLOR_C, 0xFFFFFF)])
    got = draw(t, writes_for(values, 6, **more), (32, 32))
    x0, y0 = got.at
    t.result("planes", planes(got))
    t.result("corners", [f"{got.pixel(got.after, x0 + i, y0 + j):08x}" for i, j in ((0, 0), (1, 0), (2, 0), (31, 0), (0, 1), (0, 2), (0, 31), (31, 31))])


# ------------------------------------------------------------ the walk

WALKS = ["small", "small-2", "over", "under", "fast", "faster", "fractions", "start-fraction", "any", "any-2", "flat", "wide"]


@test(requires=RAGE128_GL, cases=WALKS, seed=1)
def r128_grad_walk(t, case):
    """Random planes. small: inside the range. over, under: past 255 and 0. fast, faster: around the 512 values several times. fractions: steps under 1/16 level. start-fraction: no steps but a start that
    ends in ones. any: 32 random bits in every register. wide: 700 pixels, for errors that add up."""
    rng, w, h = t.rng, 48, 48
    signed = lambda top: rng.randrange(-top, top)            # noqa: E731
    size, at = (64, 64), (9, 6)
    if case.startswith("small"):
        wanted = ramp(t)
    elif case in ("over", "under"):
        up = 1 if case == "over" else -1
        wanted = {c: (rng.randrange(100, 200) * ONE + signed(ONE // 2), up * rng.randrange(ONE, 3 * ONE), up * rng.randrange(ONE, 3 * ONE)) for c in CHANNELS}
    elif case.startswith("fast"):
        top = 60 * ONE if case == "fast" else 300 * ONE
        wanted = {c: (rng.randrange(256 * ONE), signed(top), signed(top)) for c in CHANNELS}
    elif case == "fractions":
        wanted = {c: (rng.randrange(40, 200) * ONE + ONE // 2, signed(ONE // 16), signed(ONE // 16)) for c in CHANNELS}
    elif case == "start-fraction":
        wanted = {c: (rng.randrange(1, 255) * ONE - 1, 0, 0) for c in CHANNELS}
    elif case.startswith("any"):
        wanted = {c: tuple(rng.getrandbits(32) - (1 << 31) for _ in range(3)) for c in CHANNELS}
    elif case == "flat":
        wanted = {c: (rng.randrange(256) * ONE, 0, 0) for c in CHANNELS}
    else:
        size, at, w, h = (768, 16), (3, 2), 700, 12
        wanted = {c: (rng.randrange(20, 60) * ONE + signed(ONE), rng.randrange(ONE // 8, ONE // 4), signed(2 * ONE)) for c in CHANNELS}
    got = draw(t, writes_for(registers(t, wanted), 6), (w, h), at, size=size)
    judge(t, got, readings_for(wanted), CARD)


HOW = {
    "scaler": {}, "height-width": dict(trigger="height-width"), "width-height": dict(trigger="width-height"), "brush": dict(trigger="height-width", gmc=R.gmc(6)),
    "brush-srccopy": dict(trigger="height-width", gmc=R.gmc(6, rop=R.ROP_SRCCOPY)), "no-brush-patcopy": dict(trigger="height-width", gmc=R.gmc(6, brush=R.BRUSH_NONE)),
    "gmc-last": dict(trigger="height-width", last=True), "gmc-last-without-bit27": dict(trigger="height-width", last=True, bit27=False), "xp": dict(trigger="width-height", xp=True),
    "xp-565": dict(trigger="width-height", xp=True, dst="565"), "xp-1555": dict(trigger="width-height", xp=True, dst="1555"),
}


@test(requires=RAGE128_GL, cases=list(HOW), seed=1)
def r128_grad_trigger(t, case):
    """A gradient by the scaler's trigger and by those of a 2D rectangle, with other brushes and ROPs in DP_GUI_MASTER_CNTL. gmc-last: that written after SCALE_3D_CNTL, with bit 27 and without. xp: the Windows XP
    driver's way: SCALE_3D_CNTL 0x82, DP_GUI_MASTER_CNTL, nine registers from 0x1A40, the rectangle."""
    o = HOW[case]
    dst = X.FORMATS[o["dst"]] if "dst" in o else SURFACE_8888
    wanted = ramp(t)
    values = registers(t, wanted)
    gmc = R.gmc(dst[1], brush=R.BRUSH_NONE, rop=R.ROP_SRCCOPY) | S.GMC_3D_FCN_EN
    if "xp" in o:
        writes = writes_for({}, dst[1]) + [(SCALE_3D_CNTL, 0x82), (TEX_CNTL_C, DITHER), (R.DP_GUI_MASTER_CNTL, gmc)] + [(reg, values.get(reg, 0)) for reg in COLOURS[:9]]
        wanted["A"] = tuple(wanted["A"][n] if values and FOUND.get(("A", k)) in COLOURS[:9] else 0 for n, k in enumerate(("start", "across", "down")))
    else:
        writes = writes_for(values, dst[1], gmc=o.get("gmc"), late=[(R.DP_GUI_MASTER_CNTL, gmc if o.get("bit27", True) else gmc & ~S.GMC_3D_FCN_EN)] if "last" in o else ())
    got = draw(t, writes, (40, 40), dst=dst, trigger=o.get("trigger", "scaler"), watch=(MISC_3D, SCALE_3D_CNTL), draws=False)
    t.result("registers afterwards", {R.NAMES.get(r, hex(r)): v for r, v in got.regs.items()})
    if "dst" in o:
        x0, y0 = got.at
        colour = shade(wanted)
        judge(t, got, {"dithered": lambda i, j: V.dithered(colour(i, j), o["dst"], x0 + i, y0 + j), **{n: (lambda i, j, cut=cut: V.shorten(colour(i, j), o["dst"], cut)) for n, cut in X.SHORTEN.items()},
                       "nothing": lambda i, j: None}, "dithered", channels=[c for c in X.LAYOUT[o["dst"]] if c[1]])
    else:
        judge(t, got, {**readings_for(wanted), "white": lambda i, j: 0xFFFFFFFF}, "white" if case == "brush" else None if case in ("no-brush-patcopy", "gmc-last-without-bit27") else CARD)


SOLID = 0xC0804020
SETUPS = {
    "cleared": dict(late=[(S.SETUP_CNTL, 0), (S.SOLID_COLOR, SOLID)]), "flat": dict(late=[(S.SETUP_CNTL, 1 << 3), (S.SOLID_COLOR, SOLID)]), "gouraud": dict(late=[(S.SETUP_CNTL, 4 << 3), (S.SOLID_COLOR, SOLID)]),
    "fn3": dict(misc=3 << 8), "fn1": dict(misc=1 << 8), "fn0": dict(misc=0), "replicate": dict(misc=SHADE | 1 << 10),
    "combine-0": dict(late=[(V.SCALE_COMBINE, 0)]), "combine-texel": dict(late=[(V.SCALE_COMBINE, S.TEXEL_ONLY)]), "map-alpha": dict(cntl=V.MAP_ALPHA), "constant": dict(late=[(S.CONSTANT_COLOR_C, SOLID)]),
}


@test(requires=RAGE128_GL, cases=list(SETUPS), seed=1)
def r128_grad_setup(t, case):
    """One thing changed in the 3D engine's state: SETUP_CNTL's colour function, SCALE_3D_FN, the combiner and others. Is it still the gradient, or SOLID_COLOR?"""
    wanted = ramp(t)
    got = draw(t, writes_for(registers(t, wanted), 6, **SETUPS[case]), (40, 40), source=random.Random(4).randbytes(16384), draws=False)
    judge(t, got, {**readings_for(wanted), "SOLID_COLOR": lambda i, j: SOLID, "alpha FF": lambda i, j: shade(wanted)(i, j) | 0xFF000000})


@test(requires=RAGE128_GL, cases=["none"] + [f"bit{n:02d}" for n in range(22)] + ["ones", "none-again"], seed=1)
def r128_grad_bits(t, case):
    """One bit of SETUP_CNTL, or all 22, and none after them. "changed": the pixels that did, wherever they are. Bit 0 has it drawn right to left and bottom to top. DP_CNTL is written before SETUP_CNTL here,
    and doesn't count until bit 0 is clear."""
    wanted = {c: (90 * ONE, dx * ONE, dy * ONE) for c, (dx, dy) in zip(CHANNELS, ((1, 0), (2, 0), (0, 2), (0, -1)))}
    value = {"ones": 0x003FFFFF}.get(case, 1 << int(case[3:]) if case.startswith("bit") else 0)
    got = draw(t, writes_for(registers(t, wanted), 6, late=[(S.SETUP_CNTL, value)]), (24, 20), rect=(0, 0, 64, 64), watch=(S.SETUP_CNTL,), hangs=True, draws=False)
    t.result("SETUP_CNTL afterwards", got.regs[S.SETUP_CNTL])
    changed = [(x, y) for y in range(64) for x in range(64) if got.pixel(got.before, x, y) != got.pixel(got.after, x, y)]
    t.result("changed", len(changed), columns=[min(x for x, _ in changed), max(x for x, _ in changed)] if changed else None, rows=[min(y for _, y in changed), max(y for _, y in changed)] if changed else None)
    got.rect = 10, 7, 33, 26
    judge(t, got, {**readings_for(wanted), "nothing in its place": lambda i, j: None}, CARD if not value & 1 and case not in ("bit01", "none-again") else "nothing in its place")


# ------------------------------------------------------------ one after the other

@test(requires=RAGE128_GL, cases=["place", "size-only", "starts", "small-first", "fn2-again"], seed=1)
def r128_grad_again(t, case):
    """20x12 at 1, 1, then 24x20 at 2, 30 with only the case's registers written (size-only: right below the first). Does it start again, or go on? "goes on": from where the first one's walk came to by some rule.
    And the registers before and after the first, and after both."""
    first, second = ((20, 12), (24, 20)) if case != "small-first" else ((3, 2), (24, 20))
    at = (2, 30) if case != "size-only" else (1, 1 + first[1])
    wanted = ramp(t)
    values = registers(t, wanted)
    writes = writes_for(values, 6)
    then = {"size-only": [], "starts": [(reg, values.get(reg, 0)) for (_, k), reg in FOUND.items() if k == "start"], "fn2-again": [(MISC_3D, SHADE)]}.get(case, [])
    then += TRIGGERS["scaler"](at, second)[1 if case == "size-only" else 0:]
    alone = draw(t, writes, first, (1, 1), name="after_first", watch=COLOURS + [R.DST_X, R.DST_Y])
    judge(t, alone, readings_for(wanted), CARD, what="fits, the first one")
    name = lambda r: {reg: f"{c} {k}" for (c, k), reg in FOUND.items()}.get(r, R.NAMES.get(r, hex(r)))       # noqa: E731
    t.result("registers after the first", {name(r): hex(v) for r, v in alone.regs.items()})
    t.result("moved by it", {name(r): hex(v - values.get(r, 0) & 0x1FFFFF0) for r, v in alone.regs.items() if r in COLOURS and (v ^ values.get(r, 0)) & 0x1FFFFF0})
    got = draw(t, writes, first, (1, 1), then=then, rect=(0, 0, 64, 64), watch=COLOURS)
    t.result("registers after both", {name(r): hex(v) for r, v in got.regs.items()})
    got.at, got.rect = at, (*at, at[0] + second[0], at[1] + second[1])

    def moved(right, down):
        cut = {c: [v >> 4 << 4 for v in vs] for c, vs in wanted.items()}
        return shade({c: (s + right * dx + down * dy, dx, dy) for c, (s, dx, dy) in cut.items()})
    w, h = first
    judge(t, got, {"starts again": moved(0, 0), "goes on, rows": moved(0, h), "goes on, rows less one": moved(0, h - 1), "goes on, columns": moved(w, 0), "goes on, columns and rows less one": moved(w, h - 1),
                   "goes on, columns and rows": moved(w, h), "goes on, all pixels": moved(w * h, 0), "goes on, both less one": moved(w - 1, h - 1)}, what="fits, the second one")


# ------------------------------------------------------------ destinations and the pixel pipeline

DSTS = {f"{d}-{how}": (d, *o) for d in ("565", "1555", "4444", "332") for how, o in {"cut": (0, 0), "round": (ROUND, 0), "table": (TABLE, DITHER)}.items()}


@test(requires=RAGE128_GL, cases=list(DSTS) + ["8888-table", "8bpp"], seed=1)
def r128_grad_dst(t, case):
    """Destination formats. round: SCALE_3D_CNTL ROUND_EN. table: dithered by the table, as 3D is."""
    name, cntl, tex = DSTS.get(case) or ({"8888-table": "8888", "8bpp": "8bpp"}[case], TABLE if "table" in case else 0, DITHER if "table" in case else 0)
    dst = {"8888": SURFACE_8888, "8bpp": ("8bpp", 2)}.get(name) or X.FORMATS[name]
    wanted = ramp(t, 60, 180, 2)
    got = draw(t, writes_for(registers(t, wanted), dst[1], cntl=cntl, tex=tex), (48, 48), dst=dst)
    x0, y0 = got.at
    colour = shade(wanted)
    if name == "8888":
        judge(t, got, readings_for(wanted), CARD)
    elif name == "8bpp":
        judge(t, got, {n: (lambda i, j, k=k: colour(i, j) >> k & 255) for n, k in (("red", 16), ("green", 8), ("blue", 0), ("alpha", 24))}, "red", channels=((0, 8),))
    else:
        judge(t, got, {**{n: (lambda i, j, cut=cut: V.shorten(colour(i, j), name, cut)) for n, cut in X.SHORTEN.items()}, "rounded": lambda i, j: rounded(colour(i, j), name), "dithered": lambda i, j: V.dithered(colour(i, j), name, x0 + i, y0 + j)},
              "dithered" if tex and name != "4444" else "rounded" if cntl == ROUND and name != "4444" else "cut", channels=[c for c in X.LAYOUT[name] if c[1]])


PIXELS = {
    "blend": dict(misc=SHADE | 4 << 16 | 5 << 20, tex=ALPHA_ENABLE), "blend-off": dict(misc=SHADE | 4 << 16 | 5 << 20), "add": dict(misc=SHADE | 1 << 16 | 1 << 20, tex=ALPHA_ENABLE),
    "alpha-test": dict(misc=SHADE | 5 << 24 | 0x60, tex=ALPHA_TEST), "xor": dict(after_gmc=[(R.DP_MIX, 0x66 << 16 | R.SRC_SOURCE_MEMORY << 8)]), "write-mask": dict(after_gmc=[(R.DP_WRITE_MASK, 0x0FF0F0FF)]),
    "compare": dict(after_gmc=[(R.CLR_CMP_CNTL, R.CLR_CMP_SRC_SOURCE | R.CMP_NE), (R.CLR_CMP_MASK, 0x00080000), (R.CLR_CMP_CLR_SRC, 0)]), "xor-height-width": dict(trigger="height-width", rop=0x66),
}


@test(requires=RAGE128_GL, cases=list(PIXELS), seed=1)
def r128_grad_pixel(t, case):
    """The rest of the pipeline on a gradient. compare: pixels with bit 19 set are drawn, by the 2D source compare."""
    o = dict(PIXELS[case])
    trigger, rop = o.pop("trigger", "scaler"), o.pop("rop", None)
    if rop:
        o["gmc"] = R.gmc(6, brush=R.BRUSH_NONE, rop=rop)
    wanted = ramp(t)
    got = draw(t, writes_for(registers(t, wanted), 6, **o), (40, 40), trigger=trigger, draws=False)
    (x0, y0), colour = got.at, shade(wanted)
    old = lambda i, j: got.pixel(got.before, x0 + i, y0 + j)            # noqa: E731
    sf, df = o.get("misc", 0) >> 16 & 15, o.get("misc", 0) >> 20 & 15

    def paired(i, j):                   # the first column's is left of the rectangle, and the pixel on its right stands in
        other = (x0 + i ^ 1) - x0
        return colour(i, j) if colour(1 if other < 0 else other, j) >> 19 & 1 else None
    judge(t, got, {"the gradient": colour, "blended": lambda i, j: V.blend(colour(i, j), old(i, j), sf, df), "above 60": lambda i, j: colour(i, j) if colour(i, j) >> 24 > 0x60 else None,
                   "xored": lambda i, j: colour(i, j) ^ old(i, j), "masked": lambda i, j: colour(i, j) & 0x0FF0F0FF | old(i, j) & ~0x0FF0F0FF & 0xFFFFFFFF,
                   "by itself": lambda i, j: colour(i, j) if colour(i, j) >> 19 & 1 else None, "by its pair": paired, "nothing": lambda i, j: None},
          {"blend": "blended", "add": "blended", "blend-off": "the gradient", "alpha-test": "above 60", "write-mask": "masked", "compare": "by its pair"}.get(case, "xored"))


CLIPS = {
    "scissor": dict(after_gmc=[(R.SC_TOP_LEFT, pair(13, 17)), (R.SC_BOTTOM_RIGHT, pair(40, 44))]), "minus": dict(at=(-6, -4)), "minus-more": dict(at=(-29, -21)), "past-the-end": dict(at=(30, 35), out=(60, 60)),
    "bottom-up": dict(after_gmc=[(R.DP_CNTL, R.DST_X_LEFT_TO_RIGHT)], at=(9, 40), hangs=True), "right-to-left": dict(after_gmc=[(R.DP_CNTL, R.DST_Y_TOP_TO_BOTTOM)], at=(45, 6), hangs=True),
    "right-to-left-height-width": dict(after_gmc=[(R.DP_CNTL, R.DST_Y_TOP_TO_BOTTOM)], at=(45, 6), hangs=True, trigger="height-width"),
    "bottom-up-height-width": dict(after_gmc=[(R.DP_CNTL, R.DST_X_LEFT_TO_RIGHT)], at=(9, 40), hangs=True, trigger="height-width"),
    "textured": dict(tex=S.TEXMAP_ENABLE, hangs=True),
}


@test(requires=RAGE128_GL, cases=list(CLIPS), seed=1)
def r128_grad_clip(t, case):
    """Does the walk go on under a scissor, and left of and above the surface? bottom-up, right-to-left: from the lower or right edge, which hangs the scaler for the second. textured: with TEX_CNTL_C bit 4. Last, as that hangs."""
    o = dict(CLIPS[case])
    at, out, hangs, trigger = o.pop("at", (9, 6)), o.pop("out", (36, 32)), o.pop("hangs", False), o.pop("trigger", "scaler")
    wanted = ramp(t)
    box = {"scissor": (17, 13, 45, 41)}.get(case)
    rect = box and (17, 13, min(45, at[0] + out[0]), min(41, at[1] + out[1])) or ((0, 0, 64, 64) if hangs else None)
    got = draw(t, writes_for(registers(t, wanted), 6, **o), out, at, rect=rect, hangs=hangs, trigger=trigger, draws=not hangs)
    if case.startswith("right"):
        got.rect = (at[0] - out[0] + 1, at[1], at[0] + 1, at[1] + out[1])
        flip = lambda f: lambda i, j: f(-i, j)          # noqa: E731
    elif case.startswith("bottom"):
        got.rect = (at[0], at[1] - out[1] + 1, at[0] + out[0], at[1] + 1)
        flip = lambda f: lambda i, j: f(i, 2 - j)       # noqa: E731
    else:
        flip = lambda f: f                              # noqa: E731
    walked = {c: (s - 0x20, dx, dy) for c, (s, dx, dy) in wanted.items()} if case.startswith("bottom") else wanted
    readings = {name: flip(f) for name, f in readings_for(walked).items()}
    x, y = max(got.rect[0] - at[0], 0), max(got.rect[1] - at[1], 0)
    readings["from the first pixel drawn"] = lambda i, j: shade(wanted)(i - x, j - y)
    readings["steps not turned round"] = shade(wanted)
    judge(t, got, readings, None if case == "textured" else CARD)
