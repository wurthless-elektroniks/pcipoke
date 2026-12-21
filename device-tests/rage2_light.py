"""mach64 GT-B (RAGE II+DVD, RAGE IIC): how a texel is combined with the shaded colour (TEX_LIGHT_FCN).

SCALE_3D_CNTL 23:22: 0 replace, 1 modulate, 2 alpha decal, by what the Mac OS driver sets for each texture op. The other
texture suites all draw with replace. Here an ARGB8888 map of 256 x 256 is drawn 1:1 on an ARGB8888 surface without
dithering, so a pixel shows the engine's 8-bit result, and texel and shaded colour each run over all 256 values:

  rage2_light_colour   the colour: every texel value against every shaded one, modulate and function 3; decal with
                       the texel's alpha along X and either colour down the rows; and noise in everything
  rage2_light_alpha    the alpha the blender gets, read through SRCALPHA/ZERO from a white pixel: the texel's alpha
                       along X, the iterator's down the rows, each function, TEX_MAP_AEN clear and set
  rage2_light_texels   what ARGB1555, RGB565 and ARGB4444 texels expand to, colour and alpha
  rage2_light_filter   bilinear: is alpha filtered like the colours, and does the light function come after the filter

Log-only; tools/rage2_light_report.py RUN.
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

SURF, TEX, SIZE = 0x200000, 0x300000, 256
TEXEL_CODES = {"555": 3, "565": 4, "8888": 6, "4444": 15}
# fcn 2, PIX_EXPAND, NEAREST_TEX_VIS, mip maps off; dither, blend, light and filter clear
TEXTURE = 0x01000281
BILINEAR, MAP_AEN = 1 << 25, 1 << 30
SHOW_ALPHA = 1 << 11 | 4 << 16                  # blend SRCALPHA / ZERO: 255 times the alpha
FOG = 2 << 11 | 4 << 16 | 5 << 19               # SRCALPHA / INVSRCALPHA with DP_FRGD_CLR
FOG_COLOUR = 0xFF4C99E6
ONE = 0x10000


def light(n):
    return n << 22


# Colours and alphas are functions of X (= u) and Y (= v): "x", "y", "-x" (255 - x), "-y" or a number; texel="noise": a map
# of noise. iter: R, G, B, A of the shaded colour, which can only follow Y here ("y", "-y", a number) or run in X and Y ("xy").
RAMPS = dict(texel=("x", "-x", "x", 255), iter=("y", "y", "-y", 255))
COLOUR = {
    "modulate": dict(RAMPS, cntl=light(1)),
    "function3": dict(RAMPS, cntl=light(3)),
    "decal_iter": dict(texel=(255, 0, 0x9D, "x"), iter=("y", "y", "y", 255), cntl=light(2)),
    "decal_iter_map_aen": dict(texel=(255, 0, 0x9D, "x"), iter=("y", "y", "y", 255), cntl=light(2) | MAP_AEN),
    "decal_texel": dict(texel=("y", "y", "y", "x"), iter=(200, 77, 13, 255), cntl=light(2)),
    "decal_texel_map_aen": dict(texel=("y", "y", "y", "x"), iter=(200, 77, 13, 255), cntl=light(2) | MAP_AEN),
    "function3_alpha": dict(texel=(255, 0, 0x9D, "x"), iter=("y", "y", "y", 255), cntl=light(3) | MAP_AEN),
    "modulate_noise": dict(texel="noise", iter=("xy", "xy", "xy", "xy"), cntl=light(1) | MAP_AEN),
    "decal_noise": dict(texel="noise", iter=("xy", "xy", "xy", "xy"), cntl=light(2) | MAP_AEN),
    "modulate_fog": dict(texel="noise", iter=("xy", "xy", "xy", "y"), cntl=light(1) | FOG),
    "decal_fog": dict(texel="noise", iter=("xy", "xy", "xy", "y"), cntl=light(2) | FOG),
}
WHITE = dict(texel=(255, 255, 255, "x"), iter=(255, 255, 255, "y"))
ALPHA = {f"function{n}{'_map_aen' if m else ''}": dict(WHITE, cntl=light(n) | SHOW_ALPHA | (MAP_AEN if m else 0))
         for n in range(4) for m in (False, True)}
TEXELS = {f"{fmt}_{what}": dict(texel="noise" if what == "colour" else "white noise", iter=(255, 255, 255, 255), fmt=fmt,
                                cntl=0 if what == "colour" else SHOW_ALPHA | MAP_AEN)
          for fmt, what in (("555", "colour"), ("565", "colour"), ("4444", "colour"), ("555", "alpha"), ("4444", "alpha"))}
# magnified 16 times: 16 texels across
FILTER = {
    "colour_8888": dict(texel="noise", iter=(255, 255, 255, 255), cntl=BILINEAR),
    "alpha_8888": dict(texel="white noise", iter=(255, 255, 255, 255), cntl=BILINEAR | SHOW_ALPHA | MAP_AEN),
    "alpha_4444": dict(texel="white noise", iter=(255, 255, 255, 255), fmt="4444", cntl=BILINEAR | SHOW_ALPHA | MAP_AEN),
    "modulate": dict(texel="noise", iter=("xy", "xy", "xy", 255), cntl=BILINEAR | light(1)),
    "decal": dict(texel="noise", iter=("xy", "xy", "xy", 255), cntl=BILINEAR | light(2) | MAP_AEN),
}
# the "xy" iterators: START and increments, 16.16, never past 255
XY = ((0x052340, 0x6E1C, 0x7F31), (0xF9D250, -0x7A15, -0x6C40), (0x801230, 0x7341, -0x7123), (0xF01770, -0x4E61, -0x9010))


def setup(t):
    """Engine reset only (no VRAM access): also what the runner reruns after a hang."""
    init = t.boot.get(t.device.name, {}).get("gu_init") if t.device else None
    if init and init["ok"]:
        M.Card(t).engine_reset()


def _value(f, x, y):
    return {"x": x, "-x": 255 - x, "y": y, "-y": 255 - y}.get(f, f)


def texels(texel, fmt="8888"):
    """The map, row by row, as raw texels. Noise is the same on every run."""
    rng, out = random.Random(3), []
    for v in range(SIZE):
        for u in range(SIZE):
            if texel == "noise":
                p = rng.getrandbits(32)
            elif texel == "white noise":
                p = rng.getrandbits(8) << 24 | 0xFFFFFF if fmt == "8888" else rng.getrandbits(4) << 12 | 0xFFF if fmt == "4444" \
                    else rng.getrandbits(1) << 15 | 0x7FFF
            else:
                r, g, b, a = (_value(f, u, v) for f in texel)
                p = a << 24 | r << 16 | g << 8 | b
            out.append(p & (0xFFFFFFFF if fmt == "8888" else 0xFFFF))
    return out


def _iterator(f, k):
    """(START, X_INC, Y_INC) of the shaded colour's channel k."""
    if f == "xy":
        return XY[k]
    return (_value(f, 0, 0) << 16, 0, ONE if f == "y" else -ONE if f == "-y" else 0)


def _case(t, c, step=1.0):
    fmt = c.get("fmt", "8888")
    iters = [_iterator(f, k) for k, f in enumerate(c["iter"])]
    cntl = TEXTURE | c["cntl"]
    inc, start = int(step * (1 << 18)), 1 << 17
    t.result("setup", dict(size=SIZE, format=fmt, scale_3d_cntl=cntl, texel=c["texel"], iterators=iters, st_inc=inc, st_start=start,
                           fog_colour=FOG_COLOUR))
    raw = texels(c["texel"], fmt)
    data = struct.pack(f"<{len(raw)}{'I' if fmt == '8888' else 'H'}", *raw)
    card = M.Card(t)
    card.engine_reset()

    def draw(w):
        M.base_state(w)
        M.clear(w, SURF, SIZE * SIZE * 4)
        w.drain()
        w.b.write_block(card.ap + TEX, data, 4)
        M.trap_state(w, SURF, SIZE, lr(0, SIZE - 1), tb(0, SIZE - 1))
        w.regs_(((M.DP_PIX_WIDTH, TEXEL_CODES[fmt] << 28 | M.PIX_3D_DRIVER & 0x0FFFFFF0 | 6), (M.DP_WRITE_MASK, 0xFFFFFFFF),
                 (M.DP_FRGD_CLR, FOG_COLOUR), (M.SCALE_3D_CNTL, cntl), (M.TEX_SIZE_PITCH, 0x888), (M.TEX_0_OFF + 4 * 8, TEX)))
        cntl_d = M.DST_X_DIR | M.DST_Y_DIR | M.DST_LAST_PEL | M.TRAIL_X_DIR | M.TRAP_FILL_DIR
        w.regs_([(M.SRC_HEIGHT1, 0), (M.DST_BRES_ERR, 0xFFFFFFFF), (M.DST_BRES_INC, 0), (M.DST_BRES_DEC, 0xFFFFFFFE),
                 (M.DST_CNTL, cntl_d), (M.DST_Y_X_ALIAS, yx(0, 0))]
                + [(getattr(M, n), 0) for n in ("S_X_INC2", "S_Y_INC2", "S_XY_INC2", "T_X_INC2", "T_Y_INC2", "T_XY_INC2")]
                + [(M.S_XINC_START, inc), (M.S_Y_INC, 0), (M.S_START, start), (M.T_XINC_START, 0), (M.T_Y_INC, inc), (M.T_START, start)]
                + [(getattr(M, f"{n}_{r}"), v & 0xFFFFFFFF) for n, i in zip(("RED", "GREEN", "BLUE", "ALPHA"), iters)
                   for r, v in zip(("X_INC", "Y_INC", "START"), (i[1], i[2], i[0]))]
                + [(M.Z_X_INC, 0), (M.Z_Y_INC, 0), (M.Z_START, 0), (M.DST_CNTL, cntl_d), (M.TRAIL_BRES_ERR, 0xFFFFFFFF),
                   (M.TRAIL_BRES_INC, 0), (M.TRAIL_BRES_DEC, 0xFFFFFFFE),
                   (M.DST_BRES_LNTH, M.LOAD_TRAIL | SIZE << 16 | M.DRAW_TRAP | SIZE)])
        w.drain()

    _, stuck = card.run(draw)
    t.result("done", None, stuck=stuck)
    if stuck is None:
        t.save("surface.zlib", zlib.compress(t.rig.read_block(card.ap + SURF, SIZE * SIZE * 4, 4), 6))


@test(requires=M.RAGE2, cases=list(COLOUR))
def rage2_light_colour(t, case):
    _case(t, COLOUR[case])


@test(requires=M.RAGE2, cases=list(ALPHA))
def rage2_light_alpha(t, case):
    _case(t, ALPHA[case])


@test(requires=M.RAGE2, cases=list(TEXELS))
def rage2_light_texels(t, case):
    _case(t, TEXELS[case])


@test(requires=M.RAGE2, cases=list(FILTER))
def rage2_light_filter(t, case):
    _case(t, FILTER[case], step=1 / 16)
