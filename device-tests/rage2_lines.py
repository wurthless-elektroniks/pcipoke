"""mach64 GT-B (RAGE II+DVD, RAGE IIC): Bresenham lines and points, 3D (SCALE_3D_FCN 2 and 3) and 2D.

A write of DST_BRES_LNTH with bit 15 (DRAW_TRAP) clear draws a line of LNTH pixels from DST_Y_X, by DST_CNTL's
octant bits and DST_BRES_ERR/INC/DEC. The Mac OS 3D driver draws RAVE points and lines that way, and its
macrun cases, already drawn on both cards, give the plain rule exactly (prims lines_w1, points, vgouraud_mode0 to
2: 1,257 pixels, position, colour and dither): plot, step the major axis, add INC; if the error is then above 0
step the minor axis and add DEC; X_INC per pixel on X-major lines, Y_INC on Y-major ones. It always sets
DST_LAST_PEL and DST_BRES_SIGN, never has a colour increment on the minor axis, and draws no 2D lines. These cases
cover the rest, along the lines of the Rage 128 suite (rage128_2d_line.py):

  rage2_line_octants   all eight octants, 3D and 2D: flat, 45 degrees, a slope without ties, a slope whose
                       error hits exactly 0, with DST_BRES_SIGN clear and set. The 3D lines have a colour
                       channel that steps in X only, one in Y only and one in both
  rage2_line_free      random ERR/INC/DEC, a start error of 0 or above, INC + DEC above 0
  rage2_line_length    LNTH 0, 1, 2 and 5 with DST_LAST_PEL clear and set, LNTH bit 31, a line carried on from
                       where the one before ended (no DST_Y_X write), long lines cut by the scissor
  rage2_line_clip      scissors, negative starts; and what cut and Z-failed pixels do to the colour and the dither
                       carry; DITHER_INIT along a line; Z written along a line
  rage2_line_texture   fcn 2: S and T stepping in X only and Y only, X-major, Y-major and 45 degrees
  rage2_line_2d        XOR, write mask, mono patterns (along the line, or by screen position?), a second
                       line carrying a pattern on, DST_POLYGON_EN

Every line's registers (position, error, length, interpolators) are read back after it. Log-only;
tools/rage2_lines_report.py RUN fits the readings. Surfaces are 128 x 128, 32 bpp without dither (so a pixel
is its 8-bit colour) unless a case says otherwise, at 2 MB; Z at 2.5 MB, the texture at 3 MB.
"""
import importlib.util
import os
import random
import struct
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

SURF, ZBUF, TEX = 0x200000, 0x280000, 0x300000
SIZE = 128
BPP = {"8888": 4, "555": 2}
FMT = {"8888": 6, "555": 3}
SHADE = M.SCALE_3D_SHADE & ~0x003F180E      # fcn 3 as the driver sets it, dither and blend fields clear
TEXTURE = 0x01000281                        # fcn 2: PIX_EXPAND, NEAREST_TEX_VIS, no mip maps, replace, point sampling
DITHER_EN, DITHER_INIT = 0x4, 0x8
DST_Y_MAJOR, DST_POLYGON_EN = 0x4, 0x40
PAT_REG0, PAT_REG1 = 0x280, 0x284
# PAT_CNTL [N]: bit 0, an 8 x 8 mono pattern from the pattern registers
PATTERNS = {"mono": 1}
Z_ALWAYS_WRITE, Z_LESS = 0x171, 0x011

RGB = [0x400000, 0x500000, 0x600000]
# red steps in X only, green in Y only, blue in both; whole and fractional steps
X_INC, Y_INC = [0x018000, 0, 0x008000], [0, 0x00C000, 0x010000]

AFTER = ("DST_X", "DST_Y", "DST_BRES_ERR", "DST_BRES_LNTH", "RED_START", "GREEN_START", "BLUE_START", "Z_START",
         "S_START", "T_START", "GUI_STAT")


def setup(t):
    """Engine reset only (no VRAM access): also what the runner reruns after a hang."""
    init = t.boot.get(t.device.name, {}).get("gu_init") if t.device else None
    if init and init["ok"]:
        M.Card(t).engine_reset()


# ---------------------------------------------------------------- drawing

def line(x, y, dx, dy, **kw):
    """A line set up the usual way: ERR -major, INC 2 minor, DEC -2 major, LNTH major + 1."""
    major, minor = max(abs(dx), abs(dy)), min(abs(dx), abs(dy))
    ln = dict(x=x, y=y, xs=1 if dx >= 0 else -1, ys=1 if dy >= 0 else -1, ymaj=abs(dy) > abs(dx),
              err=-major, inc=2 * minor, dec=-2 * major, lnth=major + 1)
    ln.update(kw)
    return ln


def _state(w, ln):
    fmt = ln.get("fmt", "8888")
    sc = ln.get("scissor") or [0, SIZE - 1, 0, SIZE - 1]
    if ln.get("mode", "3d") == "2d":
        w.regs_(((M.SCALE_3D_CNTL, 0), (M.Z_CNTL, 0), (M.GUI_TRAJ_CNTL, 0), (M.DST_OFF_PITCH, M.off_pitch(SURF, SIZE)),
                 (M.DP_PIX_WIDTH, FMT[fmt] * 0x10101), (M.DP_MIX, ln.get("mix", 0x00070007)),
                 (M.DP_SRC, ln.get("src", 0x100)), (M.DP_FRGD_CLR, ln.get("fg", 0x00C0A080)),
                 (M.DP_BKGD_CLR, ln.get("bg", 0x00203040)), (M.DP_WRITE_MASK, ln.get("write_mask", 0xFFFFFFFF)),
                 (M.CLR_CMP_CNTL, 0), (M.SC_LEFT_RIGHT, lr(sc[0], sc[1])), (M.SC_TOP_BOTTOM, tb(sc[2], sc[3])),
                 (M.PAT_CNTL, PATTERNS.get(ln.get("pattern"), 0))))
        if ln.get("pattern"):
            w.regs_(((PAT_REG0, ln["pat"][0]), (PAT_REG1, ln["pat"][1])))
        return
    M.trap_state(w, SURF, SIZE, lr(sc[0], sc[1]), tb(sc[2], sc[3]))
    pix, cntl = (M.PIX_3D_DRIVER & ~0xF) | FMT[fmt], SHADE
    if ln.get("tex"):
        pix, cntl = (pix & 0x0FFFFFFF) | (3 << 28), TEXTURE
    if ln.get("dither"):
        cntl |= DITHER_EN | (DITHER_INIT if ln.get("init") else 0)
    w.regs_(((M.DP_PIX_WIDTH, pix), (M.DP_WRITE_MASK, 0xFFFFFFFF), (M.SCALE_3D_CNTL, cntl)))
    if ln.get("tex"):
        w.regs_(((M.TEX_SIZE_PITCH, 0x555), (M.TEX_0_OFF + 20, TEX)))
    if ln.get("z"):
        w.regs_(((M.Z_OFF_PITCH, M.off_pitch(ZBUF, SIZE)), (M.Z_CNTL, ln["z"])))


def _draw(w, ln):
    """Draw one line. x, y, err, inc, dec, lnth, xs, ys, ymaj: see line(); last, sign, poly: DST_LAST_PEL,
    DST_BRES_SIGN (both set unless given) and DST_POLYGON_EN; go_on: don't write DST_Y_X or the colours; the rest
    in _state(). Returns the registers read after it."""
    _state(w, ln)
    cntl = ((M.DST_X_DIR if ln["xs"] > 0 else 0) | (M.DST_Y_DIR if ln["ys"] > 0 else 0) | (DST_Y_MAJOR if ln["ymaj"] else 0)
            | (M.DST_LAST_PEL if ln.get("last", True) else 0) | (M.DST_BRES_SIGN if ln.get("sign", True) else 0)
            | (DST_POLYGON_EN if ln.get("poly") else 0) | (M.TRAIL_BRES_SIGN if ln.get("mode", "3d") == "3d" else 0))
    mask = 0xFFFFFFFF
    if ln.get("mode", "3d") == "3d" and not ln.get("go_on"):
        w.reg(M.SRC_HEIGHT1, 0)
        rgb, xi, yi = ln.get("rgb", RGB), ln.get("x_inc", X_INC), ln.get("y_inc", Y_INC)
        for k, (start, x_inc, y_inc) in enumerate(((M.RED_START, M.RED_X_INC, M.RED_Y_INC),
                                                   (M.GREEN_START, M.GREEN_X_INC, M.GREEN_Y_INC),
                                                   (M.BLUE_START, M.BLUE_X_INC, M.BLUE_Y_INC))):
            w.regs_(((x_inc, xi[k] & mask), (y_inc, yi[k] & mask), (start, rgb[k] & mask)))
        w.regs_(((M.ALPHA_X_INC, 0), (M.ALPHA_Y_INC, 0), (M.ALPHA_START, 0xFF0000), (M.Z_X_INC, ln.get("z_x_inc", 0x5000)),
                 (M.Z_Y_INC, ln.get("z_y_inc", 0x30000)), (M.Z_START, ln.get("z_start", 0x4000000))))
        tex = ln.get("tex") or {}
        w.regs_([(getattr(M, n), 0) for n in ("S_X_INC2", "S_Y_INC2", "S_XY_INC2", "T_X_INC2", "T_Y_INC2", "T_XY_INC2")]
                + [(getattr(M, n), tex.get(n, 0) & mask)
                   for n in ("S_XINC_START", "S_Y_INC", "S_START", "T_XINC_START", "T_Y_INC", "T_START")])
    w.regs_(((M.DST_BRES_ERR, ln["err"] & mask), (M.DST_BRES_INC, ln["inc"] & mask), (M.DST_BRES_DEC, ln["dec"] & mask),
             (M.DST_CNTL, cntl)))
    if not ln.get("go_on"):
        w.reg(M.DST_Y_X_ALIAS, yx(ln["x"], ln["y"]))
    w.reg(M.DST_BRES_LNTH, ln["lnth"])
    w.drain()
    return {n: w.b.read(w.regs + getattr(M, n), 4) for n in AFTER}


def _images(t, images, before=None):
    """images: lists of lines; each image is cleared, drawn and read on its own."""
    fmt = images[0][0].get("fmt", "8888")
    t.result("setup", dict(format=fmt, size=SIZE, images=images, before=before))
    card = M.Card(t)
    card.engine_reset()
    nbytes = SIZE * SIZE * BPP[fmt]
    texels = [(1 << 15) | (u << 10) | (v << 5) | (u ^ v) for v in range(32) for u in range(32)]

    def prep(w):
        M.base_state(w)
        w.b.write_block(card.ap + TEX, struct.pack("<1024H", *texels), 4)

    _, stuck = card.run(prep)
    for i, lines in enumerate(images):
        if stuck is not None:
            return

        def build(w):
            M.clear(w, SURF, nbytes, (before or 0) & 0xFFFFFFFF)
            M.clear(w, ZBUF, SIZE * SIZE * 2, 0x48004800)
            w.drain()
            return [_draw(w, ln) for ln in lines]

        card.engine_reset()                 # clears the dither carry
        regs, stuck = card.run(build)
        t.result(f"image {i}", None, stuck=stuck)
        if stuck is not None:
            stuck = None                    # the engine was reset; go on with the next image
            continue
        t.result(f"after {i}", [{n: r.value for n, r in one.items()} for one in regs])
        t.save(f"image{i}.zlib", zlib.compress(t.rig.read_block(card.ap + SURF, nbytes, 4), 6))


# ---------------------------------------------------------------- octants

OCTANTS = {"e_s": (1, 1, False), "e_n": (1, -1, False), "w_s": (-1, 1, False), "w_n": (-1, -1, False),
           "s_e": (1, 1, True), "s_w": (-1, 1, True), "n_e": (1, -1, True), "n_w": (-1, -1, True)}
SLOPES = {"flat": (40, 0), "diag": (37, 37), "slope": (41, 16), "ties": (40, 10), "ties2": (36, 30)}


def _octant(name, slope, **kw):
    xs, ys, ymaj = OCTANTS[name]
    major, minor = SLOPES[slope]
    dx, dy = (minor, major) if ymaj else (major, minor)
    return line(64, 64, xs * dx, ys * dy, xs=xs, ys=ys, ymaj=ymaj, **kw)


@test(requires=M.RAGE2, cases=[f"{m}-{o}" for m in ("3d", "2d") for o in OCTANTS])
def rage2_line_octants(t, case):
    """Image order: the slopes, each with DST_BRES_SIGN clear and then set."""
    mode, octant = case.split("-")
    _images(t, [[_octant(octant, s, mode=mode, sign=sign)] for s in SLOPES for sign in (False, True)])


# ---------------------------------------------------------------- other Bresenham terms

def _free(rng, kind):
    xs, ys, ymaj = OCTANTS[rng.choice(list(OCTANTS))]
    dec = -rng.randrange(2, 200)
    err, inc = -rng.randrange(1, 200), rng.randrange(0, -dec + 1)
    if kind == "err0":
        err = 0
    elif kind == "errpos":
        err = rng.randrange(1, 60)
    elif kind == "runaway":                 # the error never comes back below 0
        inc = -dec + rng.randrange(1, 40)
    return dict(x=64, y=64, xs=xs, ys=ys, ymaj=ymaj, err=err, inc=inc, dec=dec, lnth=rng.randrange(10, 50),
                sign=rng.random() < 0.5)


@test(requires=M.RAGE2, cases=[f"{m}-{k}" for m in ("3d", "2d") for k in ("random", "err0", "errpos", "runaway")])
def rage2_line_free(t, case):
    mode, kind = case.split("-")
    rng = random.Random(f"rage2_line_free {kind}")      # the same lines in 3D and 2D
    _images(t, [[dict(_free(rng, kind), mode=mode)] for _ in range(12)])


# ---------------------------------------------------------------- length and last pixel

def _lengths(mode):
    out = []
    for last in (False, True):
        for lnth in (0, 1, 2, 5):
            for o in ("e_s", "s_w"):
                xs, ys, ymaj = OCTANTS[o]
                out.append([dict(x=64, y=64, xs=xs, ys=ys, ymaj=ymaj, err=-3, inc=2, dec=-6, lnth=lnth, last=last, mode=mode)])
    return out


def _chains(mode):
    """Two lines, the second without a position of its own."""
    return [[_octant("e_s", "slope", mode=mode, last=last), dict(_octant("n_w", "slope", mode=mode, last=last), go_on=True, lnth=20)]
            for last in (False, True)]


LENGTHS = {
    "short": _lengths,
    "bit31": lambda mode: [[dict(_octant("e_s", "slope", mode=mode, last=last), lnth=0x80000000 | (9 << 16) | 20)]
                           for last in (False, True)],
    "chain": _chains,
    # cut by the scissor to the surface; the registers afterwards tell how many pixels were walked
    "long": lambda mode: [[dict(x=5, y=9, xs=1, ys=1, ymaj=False, err=-8000, inc=2, dec=-16000, lnth=n, mode=mode)]
                          for n in (0x0FFF, 0x1005, 0x2005, 0x4005, 0x7FFF)],
}


@test(requires=M.RAGE2, cases=[f"{m}-{k}" for m in ("3d", "2d") for k in LENGTHS])
def rage2_line_length(t, case):
    mode, kind = case.split("-")
    _images(t, LENGTHS[kind](mode))


# ---------------------------------------------------------------- clipping, Z, dither

def _clip(mode):
    return [[_octant("e_s", "slope", mode=mode, scissor=[70, 90, 0, 127])], [_octant("s_w", "slope", mode=mode, scissor=[0, 127, 80, 95])],
            [line(-10, 5, 50, 20, mode=mode)], [line(20, -12, 15, 60, mode=mode)], [line(110, 100, 40, 11, mode=mode)]]


# colours whose dither shows any change of the carry, ARGB1555
DITHERED = dict(fmt="555", dither=True, rgb=[0x514560, 0x651230, 0x73F4E0], x_inc=[0x00B350, 0x0040A0, -0x002310],
                y_inc=[0x007130, -0x0030C0, 0x005A90])


def _dither(second=None, **kw):
    """A line, then a plain one that shows the carry it left."""
    return [[dict(_octant(o, "slope", **DITHERED), **kw), dict(line(4, 120, 100, -7, **DITHERED), **(second or {}))]
            for o in ("e_s", "s_w", "e_n", "n_w")]


CLIP = {
    "3d": lambda: _clip("3d"),
    "2d": lambda: _clip("2d"),
    "dither": lambda: _dither(),
    "dither_scissor": lambda: _dither(scissor=[60, 80, 58, 80]),
    "dither_z": lambda: _dither(z=Z_LESS, z_start=0x4700000, z_x_inc=0x10000, z_y_inc=0x10000),
    "dither_init": lambda: _dither(init=True),
    "z": lambda: [[_octant(o, "slope", z=Z_LESS, z_start=0x4700000, z_x_inc=0x10000, z_y_inc=0x8000)] for o in ("e_s", "s_w", "w_n")],
}


@test(requires=M.RAGE2, cases=list(CLIP))
def rage2_line_clip(t, case):
    """The Z buffer holds 0x4800 everywhere; the Z cases start at 0x4700 and climb past it."""
    _images(t, CLIP[case]())


# ---------------------------------------------------------------- texture

TEXEL = 1 << 21                             # one texel of the 32 x 32 map


@test(requires=M.RAGE2, cases=list(OCTANTS))
def rage2_line_texture(t, case):
    """32 x 32 ARGB1555, texel (u, v, u ^ v). S steps 1/2 texel per X, T 3/4 per Y; then the other way round."""
    half, three = TEXEL // 2, TEXEL * 3 // 4
    start = dict(S_START=4 * TEXEL + 0x4000, T_START=6 * TEXEL + 0x4000)
    _images(t, [[_octant(case, s, tex=dict(start, S_XINC_START=a, S_Y_INC=b, T_XINC_START=c, T_Y_INC=d))]
                for s in ("slope", "diag") for a, b, c, d in ((half, 0, 0, three), (0, half, three, 0), (half, half, three, 0))])


# ---------------------------------------------------------------- 2D only

FG_PATTERN = 0x00010100                     # DP_SRC: mono source the pattern, foreground and background their colours
MONO = [0x0F35A1C7, 0x9B62E813]             # eight different rows, no symmetry


def _pat(o, **kw):
    return _octant(o, "slope", mode="2d", src=FG_PATTERN, pattern="mono", pat=MONO, **kw)


LINES_2D = {
    "xor": lambda: [[_octant(o, "slope", mode="2d", mix=0x00050005, fg=0x00FF00FF)] for o in ("e_s", "n_w")],
    "write_mask": lambda: [[_octant("e_s", "slope", mode="2d", write_mask=0x00FF00F0)]],
    "mono": lambda: [[_pat(o)] for o in OCTANTS],
    "mono_start": lambda: [[dict(_pat("e_s"), x=x, y=y)] for x, y in ((64, 64), (65, 64), (67, 64), (64, 65), (64, 67))],
    "mono_flat": lambda: [[_octant(o, "flat", mode="2d", src=FG_PATTERN, pattern="mono", pat=MONO)] for o in ("e_s", "w_s", "s_e", "n_e")],
    "mono_leave_bg": lambda: [[_pat("e_s", mix=0x00070003)]],
    "mono_chain": lambda: [[dict(_pat("e_s", last=last), x=20, y=20), dict(_pat("e_s", last=last), go_on=True)] for last in (False, True)],
    "poly": lambda: [[_octant(o, s, mode="2d", poly=True, sign=sign)] for o in OCTANTS for s in ("slope", "ties")
                     for sign in (False, True)],
    "poly_last": lambda: [[_octant(o, "slope", mode="2d", poly=True, last=False)] for o in ("e_s", "s_w", "n_e")],
}


@test(requires=M.RAGE2, cases=list(LINES_2D))
def rage2_line_2d(t, case):
    _images(t, LINES_2D[case](), before=0x00336699)


@test(requires=M.RAGE2)
def rage2_line_pattern_fill(t):
    """The mono pattern in a 2D fill of 32 x 16 at (40, 40): how the pattern lies on the screen, to read the
    line cases against."""
    card = M.Card(t)
    card.engine_reset()

    def build(w):
        M.base_state(w)
        M.clear(w, SURF, SIZE * SIZE * 4)
        _state(w, dict(mode="2d", src=FG_PATTERN, pattern="mono", pat=MONO))
        w.regs_(((M.GUI_TRAJ_CNTL, 3), (M.DST_Y_X, yx(40, 40)), (M.DST_HEIGHT_WIDTH, lr(16, 32))))
        w.drain()

    _, stuck = card.run(build)
    t.result("done", None, stuck=stuck, pat=MONO, x=40, y=40, width=32, height=16, size=SIZE)
    if stuck is None:
        t.save("fill.zlib", zlib.compress(t.rig.read_block(card.ap + SURF, SIZE * SIZE * 4, 4), 6))
