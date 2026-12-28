"""Rage 128 GL CCE 2D packets (type 3), in PIO mode 7, against the models the
register-driven suites (rage128_2d_*.py) established.

A packet only makes the microcode write engine registers, so what's in question
is each packet's layout and which registers it ends in, not how the engine draws.
Every case works out the picture for each reading of the packet that someone
holds and logs the ones that match ("fits"):

  guide      ATI's Software Development Guide, appendix F
  microcode  what the handler in the Mac image does, read off its words
  emulation  MAME's Rage 128 before these results, which it now follows
  86box      src/video/vid_ati_rage128_2d.c at 3e3a96246

Checked is the reading the microcode points to. Cases without a clear favourite
only need some reading to fit, or just log. Pictures are saved when nothing fits.

  r128_pkt_paint      PAINT, PAINT_MULTI: is the corner drawn, empty and negative
                      rectangles, the forms without a GMC
  r128_pkt_header     GMC bits 0-3 on packets with and without a source: which
                      dwords the packet has to carry, and the registers they end in
  r128_pkt_brush      every brush type's dwords; r128_pkt_brush_size counts those of
                      the colour ones
  r128_pkt_blit       BITBLT, BITBLT_MULTI: several blits, overlaps, surfaces, ROPs;
                      0x28 (does nothing with the Mac image, a blit with Windows XP's)
  r128_pkt_trans      TRANS_BITBLT: several blits, X high or low, colour compare
  r128_pkt_polyline   ends, shared points, patterns, ties
  r128_pkt_scanlines  POLYSCANLINES, PLY_NEXTSCAN
  r128_pkt_host       HOSTDATA_BLT: several bitmaps, layouts, too much and too
                      little data
  r128_pkt_text       SMALL_TEXT: signs, the height field, spaces
  r128_pkt_next_char  NEXT_CHAR after a HOSTDATA_BLT that only sets the state
  r128_pkt_scissors   SET_SCISSORS, and what SET_MODE_24BPP does to scissors
  r128_pkt_scale      SCALING, TRANS_SCALING, LOAD_PALETTE; r128_pkt_ci4 the layout
                      of 4 bpp sources
  r128_pkt_odd        layouts the microcode shouldn't take. Last: they may leave
                      the CCE waiting

The first test reboots the rig, so that nothing an earlier suite did to the card
carries over: run 20261227-090335, straight after rage128_cce_pio.py, had VRAM
returning other addresses' data before anything was drawn.

After each case's packets comes a Type 0 write to a scratch register. "in step"
says whether it arrived: if not, a packet took more or fewer dwords than sent. A
CCE that stays busy is reset (_rage128_cce.py, stop()) before VRAM is read.

Surfaces are 64x64 pixels at offset 0, random to begin with, with the default
scissor cut to them so that a misread size can't draw past the end. Sources are
at 64 KiB. The microcode comes from the same file as for rage128_cce_pio.py, and
--opt ucode=NAME picks another. The packets here that differ in Windows XP's are 0x13,
0x14, 0x28 and 0x2C.
"""
import importlib.util
import os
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
R = C.R
H = C.models_from("rage128_2d_host")
L = C.models_from("rage128_2d_line")
REGISTER_NAMES = R.REGISTER_NAMES       # for tools/compare.py
RAGE128_GL = C.RAGE128_GL

MODE, DEPTH = 7, 64
SIZE = 64                               # surface width and height
EDGE = SIZE - 1
SOURCE = 0x10000                        # where separate sources go
CANARY = C.SCRATCH[0]
SC_REGS = [R.SC_LEFT, R.SC_TOP, R.SC_RIGHT, R.SC_BOTTOM]
MISC_3D_STATE_CNTL_REG = 0x1CA0
SCALE_3D_DATATYPE = 0x1A20
SCALE_START = 0x19D8                    # where the microcode puts the scaler block's dword 6; no known name
PALETTE_INDEX, PALETTE_DATA = 0x1968, 0x196C
R.NAMES.update({MISC_3D_STATE_CNTL_REG: "MISC_3D_STATE_CNTL_REG", SCALE_3D_DATATYPE: "SCALE_3D_DATATYPE"})
ANY = "any"


def setup(t):
    """Nothing: every case starts from stop()."""


# ------------------------------------------------------------ packet parts

def pair(high, low):
    return (high & 0xFFFF) << 16 | (low & 0xFFFF)


def pitch_offset(offset, pitch_px):
    """DST/SRC_PITCH_OFFSET: 32-byte units, 8-pixel units."""
    return pitch_px // 8 << 21 | offset >> 5


def header(gmc, src=None, dst=None, src_sc=None, sc=None, brush=(), origin=None):
    """The CNTL_ header as the guide and the microcode have it: each dword that's
    given goes in and sets its GMC bit. sc is (left, top, right, bottom)."""
    out = []
    for bit, value in ((1, src), (2, dst), (4, src_sc)):
        if value is not None:
            gmc |= bit
            out.append(value)
    if sc is not None:
        gmc |= 8
        out += [pair(sc[1], sc[0]), pair(sc[3], sc[2])]
    out += list(brush)
    if origin is not None:
        gmc |= R.GMC_LD_BRUSH_Y_X
        out.append(origin)
    return [gmc] + out


def gmc_paint(dtype=6, brush=R.BRUSH_SOLID_COLOR, rop=R.ROP_PATCOPY):
    return R.gmc(dtype, brush=brush, rop=rop)


def gmc_copy(dtype=6, brush=R.BRUSH_NONE, rop=R.ROP_SRCCOPY):
    return R.gmc(dtype, brush=brush, rop=rop)


def gmc_host(dtype=6, mono=None, byte_aligned=False, lsb=False):
    """mono: None colour, "opaque" or "transparent"."""
    kind = {None: R.SRC_DATATYPE_COLOR, "opaque": R.SRC_DATATYPE_MONO_FG_BG,
            "transparent": R.SRC_DATATYPE_MONO_FG_LA}[mono]
    return R.gmc(dtype, brush=R.BRUSH_NONE, src_datatype=kind, rop=R.ROP_SRCCOPY,
                 source=R.SRC_SOURCE_HOST_DATA_BYTE_ALIGNED if byte_aligned else R.SRC_SOURCE_HOST_DATA,
                 flags=R.GMC_DEFAULT_FLAGS | (R.GMC_BYTE_PIX_ORDER if lsb else 0))


# ------------------------------------------------------------ running packets

class Run:
    """What a case's packets left: before (Surface), after (bytes), the status when
    they were done or given up on, stuck, in_step, and the registers asked for."""


def run(t, packets, name="argb8888", before=None, sources=(), regs=(), mode=MODE):
    """Draw with packets on a random surface and read it back."""
    depth = C.PIO_MODES[mode]
    words = C.need_image(t)
    card = R.card_for(t)
    dtype, bpp = R.DATATYPE_BY_NAME[name]
    C.stop(t, card)
    C.write_ucode(card, words)
    card.engine_reset()
    before = before or bytes(t.rng.getrandbits(8) for _ in range(SIZE * SIZE * bpp))
    for at, data in [(0, before)] + list(sources):
        t.rig.write_block(card.vram + at, data, 4)
        if t.rig.read_block(card.vram + at, len(data), 4) != data:      # reading it back also helps: rage128_2d_line.py
            raise RuntimeError("VRAM doesn't hold what's written to it, before any drawing: "
                               "./pcipoke reboot, then rerun")
    card.flush_pixel_cache()            # textures are read from memory, past what's still in there
    limit = pair(EDGE, EDGE)
    with t.rig.batch() as b:
        card.queue_writes(b, [(reg, limit if reg in (R.DEFAULT_SC_BOTTOM_RIGHT, R.SC_BOTTOM_RIGHT) else value)
                              for reg, value in card.default_state(dtype, SIZE, 0)] + [(CANARY, 0)])
        card.wait_idle(b)
    canary = t.rng.getrandbits(32) | 1
    stream = [d for p in packets for d in p] + C.type0(CANARY, [canary])
    out = Run()
    out.before, out.bpp, out.stuck = R.Surface(before, SIZE * bpp, bpp), bpp, False
    C.start(card, mode)
    try:
        try:
            for at in range(0, len(stream), depth // 2):
                with t.rig.batch() as b:
                    b.poll(card.regs + C.PM4_STAT, 0xFFF, depth, 100_000)
                    for i, value in enumerate(stream[at:at + depth // 2], at):
                        b.write32(card.regs + C.FIFO_WINDOW + 4 * (i & 1), value & 0xFFFFFFFF)
            with t.rig.batch() as b:
                b.delay(100)
                b.poll(card.regs + C.PM4_STAT, C.PM4_BUSY_BITS | 1 << 17 | 0xFFF, depth, 100_000)
                card.wait_idle(b)
        except AgentError as e:
            if e.name != "TIMEOUT":
                raise
            out.stuck = True
        out.status = C.status(card)
        with t.rig.batch() as b:
            got = {reg: b.read32(card.regs + reg) for reg in [CANARY] + list(regs)}
        out.regs = {reg: r.value for reg, r in got.items()}
        out.in_step = out.regs.pop(CANARY) == canary
    finally:
        C.stop(t, card)
    card.finish()
    t.stream_note("image", format=name, pitch=SIZE * bpp)
    out.after = t.rig.read_block(card.vram, len(before), 4)
    t.result("in step", out.in_step, stuck=out.stuck, status=out.status if out.stuck else None)
    if out.regs:
        t.result("registers", {R.NAMES.get(reg, f"{reg:#06x}"): v for reg, v in out.regs.items()})
    return out


def drawn(got, *steps):
    """A copy of the surface before, with steps (functions of a Surface) drawn on it."""
    s = R.Surface(got.before.data, got.before.pitch, got.before.bpp)
    for step in steps:
        step(s)
    return s


def judge(t, got, readings, expect=None, inputs=None):
    """Log which readings ({name: Surface}) match, and check expect: a reading's
    name, ANY for at least one, None for nothing. A checked case must also have
    kept in step."""
    fits = [n for n, s in readings.items() if bytes(s.data) == got.after]
    changed = got.before.diff_box(got.after)
    t.result("fits", fits, wrong_pixels={n: s.diff_box(got.after)[0] for n, s in readings.items() if n not in fits},
             changed={"pixels": changed[0], "box": list(changed[1:])})
    if not fits or expect is None:
        t.save("before", bytes(got.before.data))
        t.save("after", got.after)
    if expect is None:
        return
    t.check("in step", True, got.in_step and not got.stuck)
    if expect == ANY:
        t.check("some reading fits", True, bool(fits), inputs=inputs)
    else:
        t.check(f"pixels ({expect})", bytes(readings[expect].data), got.after, inputs=inputs)


# ------------------------------------------------------------ models

WIDE = (0, 0, EDGE, EDGE)


def inside(x, y, clip):
    return max(clip[0], 0) <= x <= min(clip[2], EDGE) and max(clip[1], 0) <= y <= min(clip[3], EDGE)


def fill(x, y, w, h, colour, clip=WIDE):
    """A rectangle; colour may be a function of (x, y) returning None to leave a pixel."""
    def step(s):
        for yy in range(max(y, 0), min(y + h, SIZE)):
            for xx in range(max(x, 0), min(x + w, SIZE)):
                if inside(xx, yy, clip):
                    c = colour(xx, yy) if callable(colour) else colour
                    if c is not None:
                        s.set(xx, yy, c)
    return step


def corners(left, top, right, bottom, colour, extra=0, clip=WIDE):
    return fill(left, top, max(right - left + extra, 0), max(bottom - top + extra, 0), colour, clip)


def blit(sx, sy, dx, dy, w, h, source=None, rop=R.ROP_SRCCOPY, pat=0, clip=WIDE, src_edge=(EDGE, EDGE), key=None):
    """An overlap-safe copy. source: another Surface. key: (CLR_CMP_CNTL, source
    colour, destination colour)."""
    def step(s):
        src = source or R.Surface(s.data, s.pitch, s.bpp)
        for j in range(h):
            for i in range(w):
                x, y, u, v = dx + i, dy + j, sx + i, sy + j
                if not inside(x, y, clip) or not (0 <= u <= src_edge[0] and 0 <= v <= src_edge[1]):
                    continue
                sp, dp = src.get(u, v), s.get(x, y)
                if key and not R.compare_pass(key[0], 0xFFFFFFFF, key[1], key[2], sp, dp, s.bpp):
                    continue
                s.set(x, y, R.rop3(rop, pat, sp, dp))
    return step


def host(x, y, w, h, data, ring, mono=None, byte_aligned=False, lsb=False, fg=0, bg=0, last=True):
    """One bitmap through the host data registers, HOST_DATA_LAST taking its last dword."""
    def step(s):
        m = H.HostModel(s, x, y, w, h, mono=mono is not None, transparent=mono == "transparent", lsb_first=lsb,
                        byte_aligned=byte_aligned, fg=fg, bg=bg, clip=WIDE, ring=ring)
        for d in data:
            m.feed(d)
        if last:
            m.end()
        else:
            for d in m.pending:
                m._decode(d)
    return step


# ------------------------------------------------------------ paint

PAINT_CASES = ["corners", "multi", "no-gmc", "multi-no-gmc", "negative", "empty", "right-7fff"]


@test(requires=RAGE128_GL, reboot="test", cases=PAINT_CASES, seed=1)
def r128_pkt_paint(t, case):
    """PAINT takes (top << 16 | left), (bottom << 16 | right); PAINT_MULTI x << 16 | y, w << 16 | h."""
    colour = R.random_colour(t.rng, 4)
    head = header(gmc_paint(), brush=[colour])
    rects = {
        "negative": [(-5, -3, 6, 4), (50, 60, 70, 80)],
        "empty": [(10, 10, 10, 10), (40, 5, 50, 9), (30, 30, 20, 25), (3, 50, 9, 60)],
        "right-7fff": [(10, 10, 0x7FFF, 20)],
    }.get(case, [(5, 3, 22, 12), (30, 20, 41, 46), (50, 50, 51, 51)])
    tlbr = [d for le, to, r, b in rects for d in (pair(to, le), pair(b, r))]
    xywh = [d for le, to, r, b in rects for d in (pair(le, to), pair(r - le, b - to))]
    packets = {
        "multi": [C.type3(0x9A, head + xywh)],
        "no-gmc": [C.type3(0x91, head + tlbr[:2]), C.type3(0x11, tlbr[2:])],
        "multi-no-gmc": [C.type3(0x9A, head + xywh[:2]), C.type3(0x1A, xywh[2:])],
    }.get(case, [C.type3(0x91, head + tlbr)])
    got = run(t, packets)
    readings = {
        "corner not drawn": drawn(got, *[corners(*r, colour) for r in rects]),
        "corner drawn": drawn(got, *[corners(*r, colour, extra=1) for r in rects]),
    }
    if case == "right-7fff":                    # -1 in 14 bits
        readings["nothing"] = drawn(got)
    if case == "empty":                         # a negative size taken as a 14-bit one
        readings["negative runs to the scissor"] = drawn(got, *[
            fill(r[0], r[1], (r[2] - r[0]) & 0x3FFF and min((r[2] - r[0]) & 0x3FFF, SIZE),
                 (r[3] - r[1]) & 0x3FFF and min((r[3] - r[1]) & 0x3FFF, SIZE), colour) for r in rects])
    expect = {"empty": ANY, "right-7fff": ANY}.get(case, "corner not drawn")
    judge(t, got, readings, expect, {"rects": rects})


# ------------------------------------------------------------ the header

HEADER_REGS = SC_REGS + [R.DST_OFFSET, R.DST_PITCH, R.SRC_OFFSET, R.SRC_PITCH, R.SRC_SC_RIGHT, R.SRC_SC_BOTTOM]


@test(requires=RAGE128_GL, cases=["multi-src", "multi", "polyline", "scanlines", "host", "text", "blit"], seed=1)
def r128_pkt_header(t, case):
    """All of GMC bits 0-3 (multi-src: 0 and 2 only). The guide and the microcode have
    every packet carry the dwords for the bits that are set; the emulation leaves
    out the source ones for packets without a source, and would read everything
    after them wrongly."""
    colour = R.random_colour(t.rng, 4)
    sc = (8, 6, 40, 45)
    src_px = 32
    f = dict(src=pitch_offset(SOURCE, src_px), src_sc=pair(29, 27))
    if case != "multi-src":
        f.update(dst=pitch_offset(0, SIZE), sc=sc)
    clip = sc if case != "multi-src" else WIDE
    source = bytes(t.rng.getrandbits(8) for _ in range(src_px * 4 * 32))
    data = C.randoms(t, 40)
    ring = H.HostRing()
    solid = [colour]
    if case in ("multi", "multi-src"):
        packet = C.type3(0x9A, header(gmc_paint(), brush=solid, **f) + [pair(3, 2), pair(50, 30)])
        steps = [fill(3, 2, 50, 30, colour, clip)]
    elif case == "polyline":
        packet = C.type3(0x95, header(gmc_paint(), brush=solid, **f) + [pair(20, 2), pair(20, 60)])
        steps = [fill(2, 20, 58, 1, colour, clip)]
    elif case == "scanlines":
        packet = C.type3(0x98, header(gmc_paint(), brush=solid, **f) + [1, 1, pair(12, 3), pair(60, 4)])
        steps = [fill(4, 3, 56, 12, colour, clip)]
    elif case == "host":
        packet = C.type3(0x94, header(gmc_host(), **f) + [0, 0, pair(10, 12), pair(5, 8), 40] + data)
        steps = [host(12, 10, 8, 5, data, ring)]
    elif case == "text":
        packet = C.type3(0x93, header(gmc_host(mono="transparent"), **f)
                         + [colour, pair(30, 12), 12 << 24 | 16 << 16 | 12 << 8 | 0] + data[:6])
        steps = [host(12, 18, 16, 12, data[:6], ring, "transparent", fg=colour)]
    else:
        packet = C.type3(0x9B, header(gmc_copy(), **f) + [pair(1, 2), pair(5, 4), pair(31, 30)])
        steps = [blit(1, 2, 5, 4, 31, 30, R.Surface(source, src_px * 4, 4), clip=clip, src_edge=(27, 29))]
    got = run(t, [packet], sources=[(SOURCE, source)], regs=HEADER_REGS)
    judge(t, got, {"guide": drawn(got, *steps)}, "guide", {"packet": packet[:16]})
    want = {R.SC_LEFT: clip[0], R.SC_TOP: clip[1], R.SC_RIGHT: clip[2], R.SC_BOTTOM: clip[3], R.DST_OFFSET: 0,
            R.DST_PITCH: SIZE // 8, R.SRC_OFFSET: SOURCE, R.SRC_PITCH: src_px // 8, R.SRC_SC_RIGHT: 27,
            R.SRC_SC_BOTTOM: 29}
    t.check("registers", {R.NAMES[k]: v for k, v in want.items()}, {R.NAMES[k]: v for k, v in got.regs.items()})


def brush_dwords(brush, bpp):
    """A colour brush's dwords in a packet: 4 bytes a pixel at 24 bpp, and twice what they need for
    the 8-pixel ones at 24 and 32 bpp, where the second half isn't used."""
    return {1: 16, 2: 32, 3: 64, 4: 64}[bpp] if brush == 10 else {1: 2, 2: 4, 3: 16, 4: 16}[bpp]


BRUSHES = [("argb8888", b) for b in list(range(14)) + [15]] + [(n, b) for n in ("rgb565", "8bpp") for b in (10, 11, 12)]


@test(requires=RAGE128_GL, cases=[f"{n}-{b}" for n, b in BRUSHES], seed=1)
def r128_pkt_brush(t, case):
    """How many dwords each brush type takes, and BRUSH_Y_X after them (GMC bit 31).
    FG_BG mono types send the background colour first. Type 15 sends nothing and
    draws with a ROP that needs no brush."""
    name, brush = case.rsplit("-", 1)
    brush = int(brush)
    dtype, bpp = R.DATATYPE_BY_NAME[name]
    fg, bg = C.randoms(t, 2)
    n = brush_dwords(brush, bpp) if brush in (10, 11, 12) else {0: 2, 1: 2, 8: 32, 9: 32, 13: 0, 15: 0}.get(brush, 1)
    data = C.randoms(t, n)
    colours = [] if brush in (10, 11, 12, 15) else [fg] if brush & 1 else [bg, fg]
    origin = t.rng.randrange(1, 8) | t.rng.randrange(1, 8) << 8
    rects = [(5, 3, 37, 22), (40, 28, 21, 33)]
    head = header(gmc_paint(dtype, brush, 0x55 if brush == 15 else R.ROP_PATCOPY), brush=colours + data, origin=origin)
    got = run(t, [C.type3(0x9A, head + [d for x, y, w, h in rects for d in (pair(x, y), pair(w, h))])], name)
    full = data + [0] * (64 - n)

    def pixel(x, y):
        if brush == 15:
            return ~got.before.get(x, y)
        return R.brush_pixel(brush, full, origin, x, y, False, fg, bg, bpp)

    judge(t, got, {"guide": drawn(got, *[fill(*r, pixel) for r in rects])}, "guide",
          {"brush": brush, "origin": origin, "dwords": len(colours) + n})


BRUSH_SIZES = {f"{n}-{b}": brush_dwords(b, bpp)
               for n, bpp in (("rgb888", 3), ("argb8888", 4), ("rgb565", 2), ("8bpp", 1)) for b in (10, 11, 12)}


@test(requires=RAGE128_GL, cases=list(BRUSH_SIZES), seed=1)
def r128_pkt_brush_size(t, case):
    """How many dwords of a packet a colour brush takes: 80 random ones follow the GMC, and
    BRUSH_DATA0-63 afterwards show which arrived. The packet's remaining dwords are rectangles of
    any size, so the CCE may still be drawing at the end ("stuck")."""
    name, brush = case.rsplit("-", 1)
    dtype = R.DATATYPE_RGB888 if name == "rgb888" else R.DATATYPE_BY_NAME[name][0]
    data = C.randoms(t, 80)
    clear = [C.type0(R.BRUSH_DATA0 + 4 * i, [0] * 16) for i in range(0, 64, 16)]
    regs = [R.BRUSH_DATA0 + 4 * i for i in range(64)]
    got = run(t, clear + [C.type3(0x9A, header(gmc_paint(dtype, int(brush))) + data)], regs=regs)
    n = BRUSH_SIZES[case]
    t.check("BRUSH_DATA0-63", data[:n] + [0] * (64 - n), [got.regs[r] for r in regs])


# ------------------------------------------------------------ blits

OVERLAPS = [f"overlap{dx:+d}{dy:+d}" for dx in (-5, 0, 5) for dy in (-3, 0, 3) if dx or dy]


@test(requires=RAGE128_GL, cases=["two", "bitblt", "no-gmc", "surface", "pattern-rop"] + OVERLAPS + ["28"], seed=1)
def r128_pkt_blit(t, case):
    """(source x << 16 | y), (destination x << 16 | y), (w << 16 | h), repeated. The
    microcode sets the direction itself, so overlapping copies come out right."""
    colour = R.random_colour(t.rng, 4)
    blits = [(3, 4, 30, 2, 20, 13), (1, 40, 36, 33, 25, 22)]
    head, op, kw, source = header(gmc_copy()), 0x9B, {}, []
    if case.startswith("overlap"):
        dx, dy = int(case[7:9]), int(case[9:])
        blits = [(20, 20, 20 + dx, 20 + dy, 24, 21)]
    elif case == "surface":
        data = bytes(t.rng.getrandbits(8) for _ in range(48 * 4 * SIZE))
        source = [(SOURCE, data)]
        head = header(gmc_copy(), src=pitch_offset(SOURCE, 48))
        kw = {"source": R.Surface(data, 48 * 4, 4)}
    elif case == "pattern-rop":
        head, kw = header(gmc_copy(brush=R.BRUSH_SOLID_COLOR, rop=0xB8), brush=[colour]), dict(rop=0xB8, pat=colour)
    elif case in ("bitblt", "28"):
        op = 0x92 if case == "bitblt" else 0x28
    body = [[pair(sx, sy), pair(dx, dy), pair(w, h)] for sx, sy, dx, dy, w, h in blits]
    if case == "no-gmc":
        packets = [C.type3(op, head + body[0]), C.type3(0x1B, body[1])]
    else:
        packets = [C.type3(op, head + [d for b in body for d in b])]
    got = run(t, packets, sources=source)
    readings = {"microcode": drawn(got, *[blit(*b, **kw) for b in blits])}
    if case == "28":
        readings["nothing"] = drawn(got)
    judge(t, got, readings, ANY if case == "28" else "microcode", {"blits": blits})


@test(requires=RAGE128_GL, cases=["source-key", "destination-key", "both"], seed=1)
def r128_pkt_trans(t, case):
    """TRANS_BITBLT with two blits: CLR_CMP_CNTL, source and destination colours, then blits as
    in BITBLT (microcode, emulation). 86Box takes one blit; the guide one, X in the low halves."""
    keys = [R.random_colour(t.rng, 4) for _ in range(2)]
    words = C.randoms(t, SIZE * SIZE)
    for i in range(len(words)):
        k = t.rng.randrange(4)
        if k < 2:
            words[i] = keys[k]
    cntl = {"source-key": R.CLR_CMP_SRC_SOURCE | R.CMP_NE, "destination-key": R.CLR_CMP_SRC_DEST | R.CMP_EQ << 8,
            "both": R.CLR_CMP_SRC_BOTH | R.CMP_EQ << 8 | R.CMP_NE}[case]
    blits = [(3, 8, 30, 2, 20, 13), (1, 40, 36, 33, 25, 22)]
    body = [d for sx, sy, dx, dy, w, h in blits for d in (pair(sx, sy), pair(dx, dy), pair(w, h))]
    got = run(t, [C.type3(0x9C, header(gmc_copy()) + [cntl] + keys + body)],
              before=struct.pack(f"<{len(words)}I", *words))
    key = (cntl, *keys)
    sx, sy, dx, dy, w, h = blits[0]
    judge(t, got, {
        "microcode": drawn(got, *[blit(*b, key=key) for b in blits]),
        "86box": drawn(got, blit(*blits[0], key=key)),
        "guide": drawn(got, blit(sy, sx, dy, dx, h, w, key=key)),
    }, "microcode", {"cntl": cntl, "keys": keys})


# ------------------------------------------------------------ lines and spans

POLYLINES = {
    "zigzag": [(5, 5), (30, 12), (22, 40), (50, 33), (50, 10), (10, 10)],
    "ties": [(10, 10), (30, 20), (10, 30), (20, 50), (30, 30), (50, 40)],   # slopes of 1/2: zero errors
    "repeat": [(5, 5), (5, 5), (20, 9), (20, 9), (30, 40)],
}


@test(requires=RAGE128_GL, cases=["zigzag", "ties", "repeat", "zigzag-last", "zigzag-xor", "zigzag-xor-last", "ties-6",
                                  "zigzag-6", "zigzag-7", "zigzag-1", "zigzag-6-last", "zigzag-1-row"], seed=1)
def r128_pkt_polyline(t, case):
    """Points as y << 16 | x. A number is a mono brush type; last sets DP_CNTL
    DST_LAST_PEL first, as Mac OS 9 does; xor shows pixels drawn twice. The readings
    vary what the microcode sets for each segment: DST_BRES_LNTH (the segment without
    its end point, or with), DP_CNTL BRES_SIGN, and the pattern. The microcode clears
    BRUSH_Y_X first, so the origin in the header (row: with a row in it too) is lost."""
    shape, *opts = case.split("-")
    points = POLYLINES[shape]
    brush = next((int(o) for o in opts if o.isdigit()), R.BRUSH_SOLID_COLOR)
    rop = 0x5A if "xor" in opts else R.ROP_PATCOPY
    last = R.DST_LAST_PEL if "last" in opts else 0
    fg, bg = C.randoms(t, 2)
    data = C.randoms(t, {1: 2}.get(brush, 1)) if brush != R.BRUSH_SOLID_COLOR else []
    origin = (t.rng.randrange(1, 32) << 16) if data else None
    if "row" in opts:
        origin |= t.rng.randrange(1, 8) << 8 | t.rng.randrange(1, 8)
    colours = [fg] if brush & 1 else [bg, fg]
    head = header(gmc_paint(6, brush, rop), brush=colours + data, origin=origin)
    got = run(t, [C.type0(R.DP_CNTL, [R.DST_X_LEFT_TO_RIGHT | R.DST_Y_TOP_TO_BOTTOM | last]),
                  C.type3(0x95, head + [pair(y, x) for x, y in points])], regs=[R.DP_CNTL, R.BRUSH_Y_X])

    def lines(end, sign, poly, start):
        def step(s):
            state = None
            for (x0, y0), (x1, y1) in zip(points, points[1:]):
                line = L.ati_line(x0, y0, x1 - x0, y1 - y0, brush=brush, data=data + [0] * (64 - len(data)),
                                  origin=start, fg=fg, bg=bg, rop=rop,
                                  cntl=last | (R.BRES_SIGN if sign else 0) | (R.POLY_LINE if poly else 0))
                line.lnth = max(abs(x1 - x0), abs(y1 - y0)) + end
                state = state or L.new_state(line)
                L.draw_model("card", line, s, state)
        return step

    judge(t, got, {f"{'with' if end else 'without'} its end, BRES_SIGN {sign}, pattern "
                   f"{'runs on' if poly else 'restarts'} from {what}": drawn(got, lines(end, sign, poly, start))
                   for end in (0, 1) for sign in (0, 1) for poly in (0, 1)
                   for what, start in (("0", 0), ("the origin", origin or 0))},
          "without its end, BRES_SIGN 0, pattern runs on from 0",
          {"points": points, "brush": brush, "origin": origin})


SPANS = [(9, 1, [(3, 11), (20, 21), (40, 60)]), (15, 4, [(5, 30)]), (30, 7, [(1, 9), (33, 50)])]     # y, height, spans


def span_steps(entries, colour, extra=0):
    return [fill(a, y, b - a + extra, h, colour) for y, h, spans in entries for a, b in spans]


@test(requires=RAGE128_GL, cases=["one", "three", "no-spans", "next", "setup-next"], seed=1)
def r128_pkt_scanlines(t, case):
    """The guide's layout: a count of entries, then for each a count of spans,
    height << 16 | y, and end << 16 | start per span. PLY_NEXTSCAN has neither count."""
    colour = R.random_colour(t.rng, 4)
    entries = {"one": SPANS[:1], "no-spans": [SPANS[0], (20, 3, []), SPANS[2]]}.get(case, SPANS)
    head = header(gmc_paint(), brush=[colour])

    def entry(e, count=True):
        y, h, spans = e
        return ([len(spans)] if count else []) + [pair(h, y)] + [pair(b, a) for a, b in spans]

    if case == "next":
        packets = [C.type3(0x98, head + [1] + entry(entries[0]))]
        packets += [C.type3(0x1D, entry(e, False)) for e in entries[1:]]
    elif case == "setup-next":                  # as 86Box says Windows 2000 does
        packets = [C.type3(0x98, head)] + [C.type3(0x1D, entry(e, False)) for e in entries]
    else:
        packets = [C.type3(0x98, head + [len(entries)] + [d for e in entries for d in entry(e)])]
    got = run(t, packets)
    judge(t, got, {"end not drawn": drawn(got, *span_steps(entries, colour)),
                   "end drawn": drawn(got, *span_steps(entries, colour, 1))}, "end not drawn", {"entries": entries})


# ------------------------------------------------------------ host data

def bitmap(x, y, w, h, data):
    return [pair(y, x), pair(h, w), len(data)] + data


HOST_CASES = ["colour-two", "colour-565", "packed", "bytes", "lsb", "transparent", "mono-two", "too-much", "too-little",
              "mono-too-little"]


@test(requires=RAGE128_GL, cases=HOST_CASES, seed=1)
def r128_pkt_host(t, case):
    """Source foreground and background colours, then bitmaps: y << 16 | x, h << 16 | w, the number of
    data dwords, the data. The microcode sends a bitmap's last dword to HOST_DATA_LAST, which finishes
    a rectangle that is short of data from the engine's 8-dword buffer (rage128_2d_host.py)."""
    fg, bg = C.randoms(t, 2)
    name = "rgb565" if case == "colour-565" else "argb8888"
    dtype, bpp = R.DATATYPE_BY_NAME[name]
    kw = {"packed": dict(mono="opaque"), "bytes": dict(mono="opaque", byte_aligned=True),
          "lsb": dict(mono="opaque", lsb=True), "transparent": dict(mono="transparent"),
          "mono-two": dict(mono="opaque"),
          "mono-too-little": dict(mono="opaque")}.get(case, {})
    rects = {"colour-two": [(5, 3, 11, 6), (30, 20, 7, 9)], "colour-565": [(5, 3, 11, 7)], "too-much": [(5, 3, 8, 4)],
             "too-little": [(5, 3, 8, 6)], "mono-too-little": [(3, 5, 40, 13)],
             "mono-two": [(3, 5, 13, 21), (30, 5, 29, 11)]}.get(case, [(3, 5, 37, 11)])
    data = []
    for x, y, w, h in rects:
        n = H.host_dwords_needed(w, h, bpp, bool(kw), kw.get("byte_aligned", False))
        data.append(C.randoms(t, n + {"too-much": 3, "too-little": -21, "mono-too-little": -6}.get(case, 0)))
    head = header(gmc_host(dtype, **kw)) + [fg, bg]
    got = run(t, [C.type3(0x94, head + [d for r, n in zip(rects, data) for d in bitmap(*r, n)])], name)

    def steps(last):
        ring = H.HostRing()
        return [host(*r, n, ring, fg=fg, bg=bg, last=last, **kw) for r, n in zip(rects, data)]

    readings = {"microcode": drawn(got, *steps(True))}
    if case.endswith("too-little"):
        readings["stops where the data does"] = drawn(got, *steps(False))
    judge(t, got, readings, "microcode", {"rects": rects})


TEXT_CASES = ["plain", "below", "kerned", "height-33", "wide", "one-pixel", "opaque", "space"]


@test(requires=RAGE128_GL, cases=TEXT_CASES, seed=1)
def r128_pkt_text(t, case):
    """SMALL_TEXT: colour, baseline y << 16 | x, then glyphs: height << 24 | width << 16 | rise << 8 |
    step, and their bits, rows packed, MSB first. Open: whether step and rise are signed, whether the height
    is bits 31:24 (the guide's code, 86Box) or 31:25 (its table), and what a 0x0 glyph does."""
    colour, back = C.randoms(t, 2)
    glyphs = {                                  # step, rise, width, height
        "below": [(0, 9, 7, 9), (9, -1, 6, 1), (8, -3, 5, 6)],
        "kerned": [(6, 9, 12, 9), (-2, 9, 7, 9), (13, 8, 5, 8)],
        "height-33": [(2, 30, 9, 33)],
        "wide": [(1, 7, 40, 7), (42, 5, 9, 5)],
        "one-pixel": [(0, 1, 1, 1), (3, 2, 1, 2), (3, 1, 3, 1)],
        "space": [(0, 9, 7, 9), (12, 0, 0, 0), (9, 9, 7, 9)],
    }.get(case, [(0, 9, 7, 9), (9, 12, 8, 13), (10, 7, 5, 9)])
    base = (10, 34)
    mono = "opaque" if case == "opaque" else "transparent"
    body, bits = [], []
    for step, rise, w, h in glyphs:
        bits.append([d | 0x80 for d in C.randoms(t, (w * h + 31) // 32)])       # the first pixel is always set
        body += [h << 24 | w << 16 | (rise & 0xFF) << 8 | step & 0xFF] + bits[-1]
    got = run(t, [C.type0(R.DP_SRC_BKGD_CLR, [back]),
                  C.type3(0x93, header(gmc_host(mono=mono)) + [colour, pair(base[1], base[0])] + body)])

    def text(signed, short):
        ring, x, steps = H.HostRing(), base[0], []
        for (step, rise, w, h), data in zip(glyphs, bits):
            x += step if signed else step & 0xFF
            top = base[1] - (rise if signed else rise & 0xFF)
            if w and h >> short:
                steps.append(host(x, top, w, h >> short, data, ring, mono, fg=colour, bg=back))
        return steps

    judge(t, got, {f"{'signed' if s else 'unsigned'}, height 31:{25 if short else 24}": drawn(got, *text(s, short))
                   for s in (True, False) for short in (0, 1)},
          ANY if case == "space" else "signed, height 31:24", {"glyphs": glyphs})


@test(requires=RAGE128_GL, cases=["packed", "bytes", "colour", "after-paint"], seed=1)
def r128_pkt_next_char(t, case):
    """NEXT_CHAR: y << 16 | x, h << 16 | w, data, with the state an earlier packet left: a HOSTDATA_BLT
    without a bitmap, or (after-paint) a PAINT_MULTI with a host data GMC and no rectangle."""
    fg, bg = C.randoms(t, 2)
    kw = {"packed": dict(mono="transparent"), "bytes": dict(mono="opaque", byte_aligned=True)}.get(case, {})
    rects = [(5, 4, 13, 11), (30, 20, 9, 8)]
    data = [C.randoms(t, H.host_dwords_needed(w, h, 4, bool(kw), kw.get("byte_aligned", False)))
            for _, _, w, h in rects]
    head = header(gmc_host(**kw))
    first = C.type3(0x9A, head) if case == "after-paint" else C.type3(0x94, head + [fg, bg])
    got = run(t, [first] + [C.type3(0x19, [pair(y, x), pair(h, w)] + d) for (x, y, w, h), d in zip(rects, data)])
    ring = H.HostRing()
    judge(t, got, {"guide": drawn(got, *[host(*r, d, ring, fg=fg, bg=bg, **kw) for r, d in zip(rects, data)])}, "guide")


# ------------------------------------------------------------ scissors

@test(requires=RAGE128_GL, cases=["set", "set-24", "header-24", "set-24-off"], seed=1)
def r128_pkt_scissors(t, case):
    """SET_SCISSORS (top << 16 | left, bottom << 16 | right, inclusive), then a larger PAINT_MULTI.
    24: after SET_MODE_24BPP 1, which 86Box (from the microcode) has turn X into byte columns: left * 3
    and right * 3 + 2, in SET_SCISSORS and in headers."""
    colour = R.random_colour(t.rng, 4)
    sc = (4, 7, 15, 40)
    rect = [pair(1, 2), pair(60, 58)]
    corner = [pair(sc[1], sc[0]), pair(sc[3], sc[2])]
    paint = C.type3(0x9A, header(gmc_paint(), brush=[colour]) + [pair(63, 63), pair(1, 1)])
    flag = [C.type3(0x1F, [1])] if "24" in case else []
    if case == "header-24":
        packets = flag + [C.type3(0x9A, header(gmc_paint(), sc=sc, brush=[colour]) + rect)]
        first = []
    else:
        packets = [paint] + flag + ([C.type3(0x1F, [0])] if case.endswith("off") else [])
        packets += [C.type3(0x1E, corner), C.type3(0x1A, rect)]
        first = [fill(63, 63, 1, 1, colour)]
    got = run(t, packets, regs=SC_REGS)
    times3 = (sc[0] * 3, sc[1], sc[2] * 3 + 2, sc[3])
    clip = times3 if case in ("set-24", "header-24") else sc
    judge(t, got, {"as sent": drawn(got, *first, fill(1, 2, 60, 58, colour, sc)),
                   "X times 3": drawn(got, *first, fill(1, 2, 60, 58, colour, times3))},
          "X times 3" if clip is times3 else "as sent")
    t.check("SC_LEFT, TOP, RIGHT, BOTTOM", list(clip), [got.regs[r] for r in SC_REGS])


# ------------------------------------------------------------ the scaler

SCALE_CASES = ["copy", "start-2-4", "start-1-1-double", "start-3-6-double", "double", "half", "keyed", "keyed-ff",
               "ci8", "ci8-index-0000", "ci8-index-1000", "ci8-index-2000", "ci8-index-3000", "filter-double"]


@test(requires=RAGE128_GL, cases=SCALE_CASES, seed=1)
def r128_pkt_scale(t, case):
    """The 11-dword scaler block, replicating pixels unless filter. start: dword 6,
    y << 16 | x, a source position in half pixels. The scaler writes alpha as FF. keyed:
    a random key colour; keyed-ff: with alpha FF, as the scaler makes it. The key is compared
    with the pixel's neighbour (keyed_by). ci8: LOAD_PALETTE,
    whose first dword the microcode writes to SCALE_3D_DATATYPE and the emulation
    takes as the first entry to load; index: then all 256 entries again through 0x1968 = index
    and 0x196C. 0x1968's bits 13:12 choose what each entry is turned into (PALETTE_STORES); the scaler
    shows the result as RGB565. The microcode writes 0x1968 = 0x1000, Mac OS 9 0x2000. The fixed
    values in dwords 1 and 2 are the Windows 98 driver's (86Box)."""
    opts = case.split("-")
    start = (int(opts[1]), int(opts[2])) if opts[0] == "start" else (0, 0)
    step = 0x8000 if "double" in opts else 0x20000 if "half" in opts else 0x10000
    fmt = 2 if opts[0] == "ci8" else 6
    w, h = (24, 19) if step == 0x20000 else (37, 29)
    dx, dy = 9, 6
    key = R.random_colour(t.rng, 4) | (0xFF000000 if case == "keyed-ff" else 0)
    if fmt == 6:
        words = C.randoms(t, SIZE * SIZE)
        if opts[0] == "keyed":
            words = [key if t.rng.randrange(3) == 0 else v for v in words]
        source = struct.pack(f"<{len(words)}I", *words)
    else:
        source = bytes(t.rng.getrandbits(8) for _ in range(SIZE * SIZE))
    entries = C.randoms(t, 256 if fmt == 2 else 0)
    block = [0x100 if "filter" in opts else 0x500, 0x00800000, 0x02180840, fmt, SOURCE, SIZE // 8,
             pair(start[1], start[0]), step, step, pair(dx, dy), pair(h, w)]
    packets = [C.type3(0x2C, [fmt] + entries)] if entries else []
    if "index" in opts:
        entries = C.randoms(t, 256)
        packets += [C.type0(PALETTE_INDEX, [int(opts[2], 16)]), C.type0(PALETTE_DATA, entries, one_reg=True)]
    if opts[0] == "keyed":
        packets.append(C.type3(0x97, header(gmc_copy()) + [R.CLR_CMP_SRC_SOURCE | R.CMP_NE, key, 0] + block))
    else:
        packets.append(C.type3(0x96, header(gmc_copy()) + block))
    got = run(t, packets, sources=[(SOURCE, source)], regs=[SCALE_START, SCALE_3D_DATATYPE, MISC_3D_STATE_CNTL_REG])

    texels = struct.unpack(f"<{SIZE * SIZE}{'I' if fmt == 6 else 'B'}", source)

    def keyed_by(x, y):
        """The pixel whose colour decides whether (x, y) is drawn: the other one of its aligned pair on the
        destination. Where that's left of the rectangle, the last pixel
        drawn on that side of a pair, in the row before."""
        px = x ^ 1
        if dx <= px < dx + w:
            return px, y
        return max(i for i in range(dx, dx + w) if (i ^ x) & 1), y - (px < dx)

    def scaled(use_start=True, convert=None, key_after=True, paired=True):
        def at(x, y):
            u, v = (((s << 15 if use_start else 0) + i * step) >> 16 for s, i in zip(start, (x - dx, y - dy)))
            return texels[v * SIZE + u]

        def pixel(x, y):
            raw = at(x, y)
            c = (convert(raw) if convert else raw) | 0xFF000000
            if opts[0] == "keyed":
                kx, ky = keyed_by(x, y) if paired else (x, y)
                if ky < dy:                     # left over from an earlier case: take what the card did
                    return None if got.after[4 * (y * SIZE + x):][:4] == got.before.data[4 * (y * SIZE + x):][:4] else c
                if key == at(kx, ky) | (0xFF000000 if key_after else 0):
                    return None
            return c
        return fill(dx, dy, w, h, pixel)

    def filtered(x, y):                         # four texels, weights in halves, rounded once
        px, py = (x - dx) * step, (y - dy) * step
        fx, fy, at = px >> 15 & 1, py >> 15 & 1, (py >> 16) * SIZE + (px >> 16)
        q = [texels[at], texels[at + 1], texels[at + SIZE], texels[at + SIZE + 1]]
        weights = [(2 - fx) * (2 - fy), fx * (2 - fy), (2 - fx) * fy, fx * fy]
        return 0xFF000000 | sum((sum((c >> k & 255) * m for c, m in zip(q, weights)) + 2 >> 2) << k for k in (0, 8, 16))

    if "filter" in opts:
        readings, expect = {"rounded once": drawn(got, fill(dx, dy, w, h, filtered))}, "rounded once"
    elif entries:
        readings = {name: drawn(got, scaled(convert=lambda i, f=f: f(entries[i])))
                    for name, f in PALETTE_FORMATS.items()}
        readings["565, first dword is an index"] = drawn(got, scaled(convert=lambda i: to_565(entries[i - fmt])))
        expect = PALETTE_STORES[int(opts[2], 16) >> 12] if "index" in opts else "565"
    elif opts[0] == "keyed":
        readings = {"key against the pair's other pixel": drawn(got, scaled()),
                    "key against the pixel itself": drawn(got, scaled(paired=False)),
                    "key against the texel": drawn(got, scaled(key_after=False, paired=False))}
        expect = "key against the pair's other pixel"
    else:
        readings, expect = {"start in half pixels": drawn(got, scaled())}, "start in half pixels"
        if start != (0, 0):
            readings["start ignored"] = drawn(got, scaled(False))
    judge(t, got, readings, expect, {"block": block, "size": [w, h]})


def to_565(c):
    """A palette entry's top bits, widened again by repeating them."""
    r, g, b = c >> 16 & 255, c >> 8 & 255, c & 255
    return (r & 0xF8 | r >> 5) << 16 | (g & 0xFC | g >> 6) << 8 | b & 0xF8 | b >> 5


def widen(value, bits):
    out = value << 8 - bits
    return out | out >> bits | out >> 2 * bits


def show_565(v):
    return widen(v >> 11 & 31, 5) << 16 | widen(v >> 5 & 63, 6) << 8 | widen(v & 31, 5)


PALETTE_STORES = ["low half as 565", "565", "to 1555, shown as 565", "to 4444, shown as 565"]   # by 0x1968 bits 13:12
PALETTE_FORMATS = {
    "565": to_565,
    "8888": lambda c: c,
    "555": lambda c: sum((c >> k & 0xF8 | c >> k + 5 & 7) << k for k in (0, 8, 16)),
    "4444": lambda c: sum((c >> k & 0xF0 | c >> k + 4 & 15) << k for k in (0, 8, 16)),
    "low half as 565": show_565,
    "to 1555, shown as 565": lambda c: show_565(c >> 16 & 0x8000 | c >> 9 & 0x7C00 | c >> 6 & 0x3E0 | c >> 3 & 31),
    "to 4444, shown as 565": lambda c: show_565(c >> 16 & 0xF000 | c >> 12 & 0xF00 | c >> 8 & 0xF0 | c >> 4 & 15),
    "low half as 1555": lambda c: widen(c >> 10 & 31, 5) << 16 | widen(c >> 5 & 31, 5) << 8 | widen(c & 31, 5),
    "low half as 4444": lambda c: widen(c >> 8 & 15, 4) << 16 | widen(c >> 4 & 15, 4) << 8 | widen(c & 15, 4),
}


@test(requires=RAGE128_GL, cases=["x-low", "x-high", "y-low", "y-high"], seed=1)
def r128_pkt_ci4(t, case):
    """Where the scaler finds 4 bpp texels: in the low nibble of a byte each, not packed. Each source nibble
    holds four bits of its own position: bits 3:0 or 7:4 of its place in its 32-byte row (low nibble
    first) or of the row. The result is the picture as palette indices, one hex digit a pixel."""
    w, h = 48, 40
    entries = [0xFF000000 | (i * 0x11) << 16 | (i * 0x11) << 8 | (15 - i) * 0x11 for i in range(16)]
    shift = 4 if case.endswith("high") else 0
    nibbles = [((n % SIZE if case[0] == "x" else n // SIZE) >> shift) & 15 for n in range(SIZE * 128)]
    source = bytes(a | b << 4 for a, b in zip(nibbles[::2], nibbles[1::2]))
    block = [0x500, 0x00800000, 0x02180840, 1, SOURCE, SIZE // 8, 0, 0x10000, 0x10000, pair(4, 6), pair(h, w)]
    packets = [C.type3(0x2C, [1] + entries), C.type3(0x96, header(gmc_copy()) + block)]
    got = run(t, packets, sources=[(SOURCE, source)])
    after = struct.unpack(f"<{SIZE * SIZE}I", got.after)
    index = {to_565(c) | 0xFF000000: f"{i:x}" for i, c in enumerate(entries)}
    t.check("indices", ["".join(f"{source[y * SIZE + x] & 15:x}" for x in range(w)) for y in range(h)],
            ["".join(index.get(after[(6 + y) * SIZE + 4 + x], "?") for x in range(w)) for y in range(h)])


# ------------------------------------------------------------ odd layouts

@test(requires=RAGE128_GL, cases=["scanlines-emulation", "trans-guide", "palette-index"], seed=1)
def r128_pkt_odd(t, case):
    """The layouts that lose, sent on purpose (log-only):
      scanlines-emulation  (span count << 16 | y), spans: what the emulation reads from ATI's NT driver
      trans-guide          TRANS_BITBLT with X in the low halves, as the guide prints it
      palette-index        LOAD_PALETTE with a first dword of 0x10 and 8 entries: does 0x1A20 take it?"""
    colour = R.random_colour(t.rng, 4)
    regs = [SCALE_3D_DATATYPE, MISC_3D_STATE_CNTL_REG]
    if case == "scanlines-emulation":
        spans = SPANS[0][2]
        got = run(t, [C.type3(0x98, header(gmc_paint(), brush=[colour]) + [pair(len(spans), 9)]
                              + [pair(b, a) for a, b in spans])])
        judge(t, got, {"emulation": drawn(got, *span_steps(SPANS[:1], colour)), "nothing": drawn(got)})
    elif case == "trans-guide":
        b = (3, 8, 30, 2, 20, 13)
        got = run(t, [C.type3(0x9C, header(gmc_copy()) + [0, 0, 0] + [pair(b[i + 1], b[i]) for i in (0, 2, 4)])])
        judge(t, got, {"guide": drawn(got, blit(*b)),
                       "X high": drawn(got, blit(b[1], b[0], b[3], b[2], b[5], b[4]))})
    else:
        got = run(t, [C.type3(0x2C, [0x10] + C.randoms(t, 8))], regs=regs)
        judge(t, got, {"nothing drawn": drawn(got)})
