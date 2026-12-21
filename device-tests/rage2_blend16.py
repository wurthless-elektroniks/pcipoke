"""mach64 GT-B (RAGE II+DVD, RAGE IIC): blending into 16 bpp surfaces.

The rules it should follow are all measured apart: the destination expanded to 8 bits by bit replication (rage2_dither.py),
the two products from the measured table, added and saturated (rage2_blend.py), then the dither, whose carry runs on
through everything drawn (rage2_dither_carry.py). Together they give the macrun replay's transparent triangles exactly
(ARGB1555, error diffusion, ONE / INVSRCALPHA). These cases cover the rest, over a surface of noise:

  rage2_blend16_mode     ARGB1555 and RGB565, error diffusion, DITHER_INIT, ordered and no dither, three factor pairs; fog
  rage2_blend16_factor   every pair of factor codes 0 to 5, and 6 and 7 on either side, ARGB1555, error diffusion
  rage2_blend16_cut      pixels that are blended but not drawn, which still add to the carry: left and right of the
                         scissor, above and below it, and failing Z. What do they read as their destination? The noise
                         reaches 64 KB past the surface on either side
  rage2_blend16_again    small trapezoids drawn over each other at once: does each see what the one before wrote?
  rage2_blend16_tex      textured: alpha from ARGB1555 and ARGB4444 texels, and multiplying by the destination

Colours and alpha are ramps in X and Y with fractions. Log-only; tools/rage2_blend16_report.py RUN.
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

WIDTH, HEIGHT = 256, 64
SURF, NOISE_FROM, NOISE_BYTES = 0x200000, 0x1F0000, 0x28000
ZBUF, TEX = 0x280000, 0x300000
FMT = {"555": 3, "565": 4}
SHADE = M.SCALE_3D_SHADE & ~0x003F180E          # fcn 3 as the driver sets it, dither and blend fields clear
TEXTURE = 0x01000281                            # fcn 2, as rage2_light.py
MAP_AEN = 1 << 30
DITHER = {"diffusion": 4, "init": 0xC, "ordered": 6, "off": 0}
FOG_COLOUR = 0xFF4C99E6
Z_LESS = 0x11
# R, G, B, A: START, X_INC, Y_INC (16.16), staying within 0..255 inside the surface
RAMP = ((0x043210, 0x5A17, 0x1C3F1), (0xF80120, -0x6F31, -0x1A2B3), (0x7F4560, 0x3C2D, 0x0F1E2), (0x0123A0, 0x9E37, 0x15555))


def blend(src, dst, fog=False):
    return (2 if fog else 1) << 11 | src << 16 | dst << 19


def _draw(**kw):
    """A trapezoid of the ramps: x, y, width, rows; the ramps start at its first pixel. flat: no X increments."""
    return dict(dict(x=0, y=0, width=WIDTH, rows=HEIGHT, cntl=SHADE | DITHER["diffusion"] | blend(4, 5)), **kw)


MODE = {f"{fmt}_{mode}_{s}{d}{'_fog' if fog else ''}": dict(fmt=fmt, draws=[_draw(cntl=SHADE | DITHER[mode] | blend(s, d, fog))])
        for fmt in FMT for mode in DITHER for s, d, fog in ((4, 5, 0), (1, 1, 0), (2, 3, 0), (4, 5, 1))}
ODD_CODES = ((6, 0), (7, 0), (6, 5), (7, 4), (1, 6), (1, 7), (6, 7), (7, 6))
FACTOR = {f"s{s}_d{d}": dict(draws=[_draw(cntl=SHADE | DITHER["diffusion"] | blend(s, d))])
          for s in range(8) for d in range(8) if s < 6 and d < 6 or (s, d) in ODD_CODES}
PLAIN = _draw(x=0, y=48, rows=16)               # shows the carry the cut pixels left
CUT = {
    "left": [_draw(x=-90, width=200, rows=40), PLAIN],
    "right": [_draw(x=200, width=300, rows=40), PLAIN],
    "far_right": [_draw(x=100, width=3000, rows=40, flat=True), PLAIN],
    "above": [_draw(y=-20, rows=50), PLAIN],
    "below": [_draw(y=30, rows=80), _draw(y=0, rows=16)],
    "scissor": [_draw(rows=40, scissor=[60, 180, 5, 30]), PLAIN],
    "z_fail": [_draw(rows=40, z=Z_LESS, z_start=0x7F80000, z_x_inc=0x1000), PLAIN],
    "fog_right": [_draw(x=200, width=300, rows=40, cntl=SHADE | DITHER["diffusion"] | blend(4, 5, True)), PLAIN],
}
AGAIN = {
    "1x1": [_draw(x=8 * i, y=4, width=1, rows=1) for i in range(16) for _ in range(6)],
    "3x2": [_draw(x=8 * i, y=4, width=3, rows=2) for i in range(16) for _ in range(6)],
    "1x20": [_draw(x=8 * i, y=4, width=1, rows=20) for i in range(16) for _ in range(6)],
    "20x1": [_draw(x=24 * i, y=4, width=20, rows=1) for i in range(8) for _ in range(6)],
    "whole": [_draw(), _draw(cntl=SHADE | DITHER["diffusion"] | blend(1, 1)), _draw()],
}
TEXTURED = {f"{texel}_{s}{d}": dict(texel=texel, draws=[_draw(cntl=TEXTURE | MAP_AEN | DITHER["diffusion"] | blend(s, d))])
            for texel in ("555", "4444") for s, d in ((4, 5), (1, 1), (2, 0), (0, 2), (2, 2))}


def setup(t):
    """Engine reset only (no VRAM access): also what the runner reruns after a hang."""
    init = t.boot.get(t.device.name, {}).get("gu_init") if t.device else None
    if init and init["ok"]:
        M.Card(t).engine_reset()


def noise(seed, nbytes):
    return random.Random(seed).randbytes(nbytes)


def _trapezoid(w, d, fmt, texel):
    sc = d.get("scissor") or [0, WIDTH - 1, 0, HEIGHT - 1]
    M.trap_state(w, SURF, WIDTH, lr(sc[0], sc[1]), tb(sc[2], sc[3]))
    code = {"555": 3, "4444": 15}.get(texel, 3)
    w.regs_(((M.DP_PIX_WIDTH, code << 28 | M.PIX_3D_DRIVER & 0x0FFFFFF0 | FMT[fmt]), (M.DP_WRITE_MASK, 0xFFFFFFFF),
             (M.DP_FRGD_CLR, FOG_COLOUR), (M.SCALE_3D_CNTL, d["cntl"]), (M.Z_OFF_PITCH, M.off_pitch(ZBUF, WIDTH)),
             (M.Z_CNTL, d.get("z", 0))))
    if texel:                                   # 1:1, a 256 x 256 map
        w.regs_([(M.TEX_SIZE_PITCH, 0x888), (M.TEX_0_OFF + 4 * 8, TEX)]
                + [(getattr(M, n), 0) for n in ("S_X_INC2", "S_Y_INC2", "S_XY_INC2", "T_X_INC2", "T_Y_INC2", "T_XY_INC2")]
                + [(M.S_XINC_START, 1 << 18), (M.S_Y_INC, 0), (M.S_START, 1 << 17), (M.T_XINC_START, 0), (M.T_Y_INC, 1 << 18),
                   (M.T_START, 1 << 17)])
    cntl = M.DST_X_DIR | M.DST_Y_DIR | M.DST_LAST_PEL | M.TRAIL_X_DIR | M.TRAP_FILL_DIR
    w.regs_([(M.SRC_HEIGHT1, 0), (M.DST_BRES_ERR, 0xFFFFFFFF), (M.DST_BRES_INC, 0), (M.DST_BRES_DEC, 0xFFFFFFFE), (M.DST_CNTL, cntl),
             (M.DST_Y_X_ALIAS, yx(d["x"], d["y"]))]
            + [(getattr(M, f"{n}_{r}"), v & 0xFFFFFFFF) for n, i in zip(("RED", "GREEN", "BLUE", "ALPHA"), RAMP)
               for r, v in zip(("X_INC", "Y_INC", "START"), (0 if d.get("flat") else i[1], i[2], i[0]))]
            + [(M.Z_X_INC, d.get("z_x_inc", 0)), (M.Z_Y_INC, 0), (M.Z_START, d.get("z_start", 0)), (M.DST_CNTL, cntl),
               (M.TRAIL_BRES_ERR, 0xFFFFFFFF), (M.TRAIL_BRES_INC, 0), (M.TRAIL_BRES_DEC, 0xFFFFFFFE),
               (M.DST_BRES_LNTH, M.LOAD_TRAIL | (d["x"] + d["width"] & 0x7FFF) << 16 | M.DRAW_TRAP | d["rows"])])


def _case(t, c):
    fmt, texel = c.get("fmt", "555"), c.get("texel")
    t.result("setup", dict(format=fmt, texel=texel, width=WIDTH, height=HEIGHT, draws=c["draws"], ramp=RAMP, fog_colour=FOG_COLOUR,
                           surface=SURF, noise_from=NOISE_FROM, noise_bytes=NOISE_BYTES, noise_seed=1, texture_seed=2))
    card = M.Card(t)

    def draw(w):
        M.base_state(w)
        M.clear(w, ZBUF, WIDTH * HEIGHT * 2, 0x80008000)
        w.drain()
        w.b.write_block(card.ap + NOISE_FROM, noise(1, NOISE_BYTES), 4)
        if texel:
            w.b.write_block(card.ap + TEX, noise(2, 256 * 256 * 2), 4)
        for d in c["draws"]:
            _trapezoid(w, d, fmt, texel)
        w.drain()

    card.engine_reset()                         # also clears the dither carry
    _, stuck = card.run(draw)
    t.result("done", None, stuck=stuck)
    if stuck is None:
        t.save("noise.zlib", zlib.compress(t.rig.read_block(card.ap + NOISE_FROM, NOISE_BYTES, 4), 6))


@test(requires=M.RAGE2, cases=list(MODE))
def rage2_blend16_mode(t, case):
    _case(t, MODE[case])


@test(requires=M.RAGE2, cases=list(FACTOR))
def rage2_blend16_factor(t, case):
    _case(t, FACTOR[case])


@test(requires=M.RAGE2, cases=list(CUT))
def rage2_blend16_cut(t, case):
    """The second trapezoid lies inside the scissor and shows the carry that the first left."""
    _case(t, dict(draws=CUT[case]))


@test(requires=M.RAGE2, cases=list(AGAIN))
def rage2_blend16_again(t, case):
    """Six times the same trapezoid at each place, one straight after the other."""
    _case(t, dict(draws=AGAIN[case]))


@test(requires=M.RAGE2, cases=list(TEXTURED))
def rage2_blend16_tex(t, case):
    _case(t, TEXTURED[case])
