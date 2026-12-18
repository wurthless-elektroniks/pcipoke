"""RAGE II family: blend factor codes 6 and 7, where the RAGE II+DVD and the PCI RAGE IIC differ.

rage2_blend.py found (II+DVD run 20261216-103847, IIC run 20261218-082324): on the II+DVD both sides
are bitwise, 6 = a OR other, 7 = 255 - (a AND other) ("other" the other side's colour, a the alpha
iterator's integer); on the IIC the destination side is the same but source 6 and 7 are 4 and 5 (a,
255 - a), byte for byte. Neither reads destination alpha. ATI's SDK gives the Rage I and II codes 0-5
only (6/7 are the Rage Pro's DSTALPHA / INVDSTALPHA), and the Mac driver turns GL's DST_ALPHA into
ONE / ZERO on this family, so 6/7 are undocumented here. This suite asks where each rule holds. Log-only;
tools/rage2_blend67_report.py RUN --table BLEND_RUN makes the tables.

Every case is rage2_blend_codes' set-up unless its group says otherwise: ARGB8888 destination, 256 x 16,
background d = X drawn by 3D (alpha 0), one trapezoid over it with source colour SRC_B and alpha 17Y down
the rows, no dithering.

  rage2_blend67_tex    textured (fcn 2, TEX_MAP_AEN) from a uniform ARGB1555 texture, alpha bit clear or
                       set: codes 4..7 on one side, ZERO on the other, plus ONE/ZERO to read the texel
                       colour as drawn. Which alpha codes 6/7 take: the texel's (as 4/5 do under
                       TEX_MAP_AEN) or the iterator's.
  rage2_blend67_fog    ALPHA_FOG_EN 2 (the fog colour, DP_FRGD_CLR, in place of the destination), every
                       pair of codes 4..7: whether each card's rule holds in fog too.
  rage2_blend67_bits   source 4, 6, 7 and destination 6, 7 (other side ZERO) with SCALE_3D_CNTL bit 9
                       clear (the base value, like every RAGE II state the Mac driver writes, has it set)
                       and with bit 10 (ENHANCED_COLOR_RANGE_EN) set: whether either changes the rule.
  rage2_blend67_16bpp  ARGB1555 and RGB565 destinations, source 4..7 over ZERO: whether source 6/7 still
                       match 4/5 (IIC) or differ (II+DVD) at 16 bpp. Pixels compared case against case;
                       16 bpp blending itself isn't modelled yet.
"""
import importlib.util
import os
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

SURF, PITCH, ROWS = 0x200000, 256, 16
TEX_OFF = 0x300000
BASE = 0x000002C1                       # as rage2_blend.py: fcn 3, bit 9, bit 0, no dither
TEX_BASE = 0x01000281                   # as rage2_alpha.py: fcn 2, bit 24, bit 9, bit 0, no dither
TEX_MAP_AEN = 1 << 30
BIT9, BIT10 = 1 << 9, 1 << 10
ONE = 0x10000
A_Y_INC = 17 * ONE
FOG_COLOUR = 0xFF4C99E6
SRC_B = (0x40, 0xC0, 0x7F)              # rage2_blend_codes' source colour
# Uniform textures, R 16, G 8, B 24 in 5 bits (0x84, 0x42, 0xC6 expanded), alpha bit clear / set.
TEXEL = {"a0": 0x4118, "a1": 0xC118}
FORMATS = {"8888": (6, 4), "1555": (3, 2), "565": (4, 2)}       # DP_PIX_WIDTH destination code, bytes


def blend(fog, src, dst):
    return (fog << 11) | (src << 16) | (dst << 19)


def _cases():
    c = {}
    for a in TEXEL:
        for s, d in ((1, 0), (4, 0), (5, 0), (6, 0), (7, 0), (0, 4), (0, 5), (0, 6), (0, 7)):
            c[("tex", f"{a}_s{s}_d{d}")] = dict(fmt="8888", texel=TEXEL[a],
                                               cntl=TEX_BASE | TEX_MAP_AEN | blend(1, s, d))
    for s in range(4, 8):
        for d in range(4, 8):
            c[("fog", f"s{s}_d{d}")] = dict(fmt="8888", texel=None, cntl=BASE | blend(2, s, d))
    for name, bits in (("nobit9", lambda v: v & ~BIT9), ("bit10", lambda v: v | BIT10)):
        for s, d in ((4, 0), (6, 0), (7, 0), (0, 6), (0, 7)):
            c[("bits", f"{name}_s{s}_d{d}")] = dict(fmt="8888", texel=None, cntl=bits(BASE | blend(1, s, d)))
    for fmt in ("1555", "565"):
        for s in range(4, 8):
            c[("16bpp", f"{fmt}_s{s}_d0")] = dict(fmt=fmt, texel=None, cntl=BASE | blend(1, s, 0))
    return c


CASES = _cases()


def setup(t):
    """Engine reset only (no VRAM access): also what the runner reruns after a hang."""
    init = t.boot.get(t.device.name, {}).get("gu_init") if t.device else None
    if init and init["ok"]:
        M.Card(t).engine_reset()


def _trap(w, rgb, rgb_x_inc, a_y_inc):
    cntl = M.DST_X_DIR | M.DST_Y_DIR | M.DST_LAST_PEL | M.TRAIL_X_DIR | M.TRAP_FILL_DIR
    w.regs_(((M.SRC_HEIGHT1, 0), (M.DST_BRES_ERR, 0xFFFFFFFF), (M.DST_BRES_INC, 0), (M.DST_BRES_DEC, 0xFFFFFFFE),
             (M.DST_CNTL, cntl), (M.DST_Y_X_ALIAS, yx(0, 0)),
             (M.RED_START, rgb[0] << 16), (M.RED_X_INC, rgb_x_inc), (M.RED_Y_INC, 0),
             (M.GREEN_START, rgb[1] << 16), (M.GREEN_X_INC, rgb_x_inc), (M.GREEN_Y_INC, 0),
             (M.BLUE_START, rgb[2] << 16), (M.BLUE_X_INC, rgb_x_inc), (M.BLUE_Y_INC, 0),
             (M.ALPHA_START, 0), (M.ALPHA_X_INC, 0), (M.ALPHA_Y_INC, a_y_inc),
             (M.Z_START, 0), (M.Z_X_INC, 0), (M.Z_Y_INC, 0),
             (M.DST_CNTL, cntl), (M.TRAIL_BRES_ERR, 0xFFFFFFFF), (M.TRAIL_BRES_INC, 0),
             (M.TRAIL_BRES_DEC, 0xFFFFFFFE),
             (M.DST_BRES_LNTH, M.LOAD_TRAIL | (PITCH << 16) | M.DRAW_TRAP | ROWS)))


def _state(w, code, cntl):
    M.trap_state(w, SURF, PITCH, lr(0, PITCH - 1), tb(0, ROWS - 1))
    w.regs_(((M.DP_PIX_WIDTH, (M.PIX_3D_DRIVER & ~0xF) | code), (M.DP_WRITE_MASK, 0xFFFFFFFF),
             (M.DP_FRGD_CLR, FOG_COLOUR), (M.SCALE_3D_CNTL, cntl)))


def _read(t, card, nbytes, name):
    t.save(f"{name}.zlib", zlib.compress(t.rig.read_block(card.ap + SURF, nbytes, 4), 6))


def _run(t, group, case):
    c = CASES[(group, case)]
    code, bpp = FORMATS[c["fmt"]]
    nbytes = PITCH * ROWS * bpp
    t.result("setup", dict(group=group, format=c["fmt"], bpp=bpp, rows=ROWS, pitch=PITCH, alpha_y_inc=A_Y_INC,
                           scale_3d_cntl=c["cntl"], source=list(SRC_B), texel=c["texel"], fog_colour=FOG_COLOUR,
                           background="R = G = B = X"))
    card = M.Card(t)
    card.engine_reset()

    def background(w):
        M.base_state(w)
        M.clear(w, SURF, nbytes)
        if c["texel"] is not None:
            M.fill(w, TEX_OFF, 32, M.PIX_2D_16, lr(0, 31), tb(0, 31), 0, 0, 32, 32, c["texel"])
        w.drain()
        _state(w, code, BASE)
        _trap(w, (0, 0, 0), ONE, 0)
        w.drain()

    _, stuck = card.run(background)
    t.result("background drawn", None, stuck=stuck)
    if stuck is not None:
        return
    _read(t, card, nbytes, "background")

    def draw(w):
        _state(w, code, c["cntl"])
        if c["texel"] is not None:
            w.regs_(((M.TEX_SIZE_PITCH, 0x555), (M.TEX_0_OFF + 4 * 5, TEX_OFF)))
        _trap(w, SRC_B, 0, A_Y_INC)
        w.drain()

    _, stuck = card.run(draw)
    t.result("done", None, stuck=stuck)
    if stuck is None:
        _read(t, card, nbytes, "blended")


def _names(group):
    return [case for g, case in CASES if g == group]


@test(requires=M.RAGE2, cases=_names("tex"))
def rage2_blend67_tex(t, case):
    """Textured, TEX_MAP_AEN, texel alpha clear (a0) or set (a1); see the module docstring."""
    _run(t, "tex", case)


@test(requires=M.RAGE2, cases=_names("fog"))
def rage2_blend67_fog(t, case):
    """ALPHA_FOG_EN 2, source and destination codes 4..7."""
    _run(t, "fog", case)


@test(requires=M.RAGE2, cases=_names("bits"))
def rage2_blend67_bits(t, case):
    """SCALE_3D_CNTL bit 9 cleared or bit 10 set, codes 4/6/7 against ZERO."""
    _run(t, "bits", case)


@test(requires=M.RAGE2, cases=_names("16bpp"))
def rage2_blend67_16bpp(t, case):
    """ARGB1555 / RGB565 destination, source codes 4..7 over ZERO."""
    _run(t, "16bpp", case)
