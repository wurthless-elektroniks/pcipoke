"""RAGE II+DVD: blend arithmetic, blend factor codes and fog (next round, item 6a).

Item 5 (rage2_alpha.py, run 20261216-101734) left three open points. SRCALPHA blending gave the same
colour at alpha 127 and 128, and no simple formula fitted it exactly; factor codes 6 and 7 (the Rage Pro's
DSTALPHA / INVDSTALPHA) don't read destination alpha but do something; and fog (ALPHA_FOG_EN 2) drew black.
The Mac driver's fog contexts (macrun fog, fog2, fog3, fogorder streams) are SCALE_3D_CNTL 0x012C12C5 and
the like: ALPHA_FOG_EN 2 *with* SRCALPHA / INVSRCALPHA in the blend factor fields, and the fog colour in
DP_FRGD_CLR. Item 5's fog cases had both factors ZERO; here fog is tried as "a blend with the fog colour
in place of the destination". Log-only; tools/rage2_blend_report.py RUN makes the tables.

ARGB8888 destination (no dithering, so every value is exact), 256 pixels wide. Each case draws a
background with a shaded trapezoid, R = G = B = d = X (RED/GREEN/BLUE_X_INC 1.0, no blending), reads it,
then draws one blended trapezoid over all of it with a constant source colour and alpha stepping down the
rows (ALPHA_Y_INC), and reads it again.

  rage2_blend_full    256 rows, alpha = Y (0..255): every (s, d, alpha) for three source values a
                      case. Single terms (SRCALPHA/ZERO, ZERO/INVSRCALPHA, DSTCOLOR/ZERO, ZERO/SRCCOLOR,
                      ONE/ZERO, ZERO/ONE), the driver's SRCALPHA/INVSRCALPHA with two source colours,
                      INVSRCALPHA/SRCALPHA, ONE/ONE (saturation); and fog with the driver's factors and
                      the single terms, fog colour 0x4C99E6 (one of the driver's)
  rage2_blend_codes   16 rows, alpha = 17Y (0..255): every source x destination factor code 0..7
                      (ALPHA_FOG_EN 1), to name codes 6 and 7

SCALE_3D_CNTL as rage2_alpha.py (the driver's 0x2902C5 without dither bits or blend factors, 0x2C1) with
ALPHA_FOG_EN 12:11 and the factors 18:16 / 21:19.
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

SURF, PITCH = 0x200000, 256
BASE = 0x000002C1
ONE = 0x10000
FOG_COLOUR = 0xFF4C99E6                 # DP_FRGD_CLR as the driver writes it (macrun fog streams)
SRC_A = (0xFF, 0x80, 0x33)              # 255 gives the factor curve directly
SRC_B = (0x40, 0xC0, 0x7F)
CODES = {"ZERO": 0, "ONE": 1, "OTHER": 2, "INVOTHER": 3, "SRCALPHA": 4, "INVSRCALPHA": 5}


def _cntl(fog, src, dst):
    return BASE | (fog << 11) | (src << 16) | (dst << 19)


# name: (ALPHA_FOG_EN, source factor, destination factor, source colour)
FULL = {
    "srcalpha_zero": (1, 4, 0, SRC_A),
    "zero_invsrcalpha": (1, 0, 5, SRC_A),
    "other_zero": (1, 2, 0, SRC_A),
    "zero_other": (1, 0, 2, SRC_A),
    "one_zero": (1, 1, 0, SRC_A),
    "zero_one": (1, 0, 1, SRC_A),
    "srcalpha_invsrcalpha_a": (1, 4, 5, SRC_A),
    "srcalpha_invsrcalpha_b": (1, 4, 5, SRC_B),
    "invsrcalpha_srcalpha": (1, 5, 4, SRC_B),
    "one_one": (1, 1, 1, SRC_B),
    "fog_srcalpha_invsrcalpha": (2, 4, 5, SRC_B),
    "fog_srcalpha_zero": (2, 4, 0, SRC_A),
    "fog_zero_invsrcalpha": (2, 0, 5, SRC_A),
    "fog_one_zero": (2, 1, 0, SRC_A),
    "fog_zero_one": (2, 0, 1, SRC_A),
    "fog_one_one": (2, 1, 1, SRC_B),
}
CODE_CASES = [f"s{s}_d{d}" for s in range(8) for d in range(8)]


def setup(t):
    """Engine reset only (no VRAM access): also what the runner reruns after a hang."""
    init = t.boot.get(t.device.name, {}).get("gu_init") if t.device else None
    if init and init["ok"]:
        M.Card(t).engine_reset()


def _trap(w, rows, rgb, rgb_x_inc, a_start, a_y_inc):
    cntl = M.DST_X_DIR | M.DST_Y_DIR | M.DST_LAST_PEL | M.TRAIL_X_DIR | M.TRAP_FILL_DIR
    w.regs_(((M.SRC_HEIGHT1, 0), (M.DST_BRES_ERR, 0xFFFFFFFF), (M.DST_BRES_INC, 0), (M.DST_BRES_DEC, 0xFFFFFFFE),
             (M.DST_CNTL, cntl), (M.DST_Y_X_ALIAS, yx(0, 0)),
             (M.RED_START, rgb[0] << 16), (M.RED_X_INC, rgb_x_inc), (M.RED_Y_INC, 0),
             (M.GREEN_START, rgb[1] << 16), (M.GREEN_X_INC, rgb_x_inc), (M.GREEN_Y_INC, 0),
             (M.BLUE_START, rgb[2] << 16), (M.BLUE_X_INC, rgb_x_inc), (M.BLUE_Y_INC, 0),
             (M.ALPHA_START, a_start), (M.ALPHA_X_INC, 0), (M.ALPHA_Y_INC, a_y_inc),
             (M.Z_START, 0), (M.Z_X_INC, 0), (M.Z_Y_INC, 0),
             (M.DST_CNTL, cntl), (M.TRAIL_BRES_ERR, 0xFFFFFFFF), (M.TRAIL_BRES_INC, 0),
             (M.TRAIL_BRES_DEC, 0xFFFFFFFE),
             (M.DST_BRES_LNTH, M.LOAD_TRAIL | (PITCH << 16) | M.DRAW_TRAP | rows)))


def _state(w, rows, cntl):
    M.trap_state(w, SURF, PITCH, lr(0, PITCH - 1), tb(0, rows - 1))
    w.regs_(((M.DP_PIX_WIDTH, (M.PIX_3D_DRIVER & ~0xF) | 6), (M.DP_WRITE_MASK, 0xFFFFFFFF),
             (M.DP_FRGD_CLR, FOG_COLOUR), (M.SCALE_3D_CNTL, cntl)))


def _read(t, card, rows, name):
    data = t.rig.read_block(card.ap + SURF, PITCH * rows * 4, 4)
    t.save(f"{name}.zlib", zlib.compress(data, 6))


def _case(t, rows, a_y_inc, cntl, src):
    t.result("setup", dict(rows=rows, pitch=PITCH, alpha_y_inc=a_y_inc, scale_3d_cntl=cntl, source=list(src),
                           fog_colour=FOG_COLOUR, background="R = G = B = X"))
    card = M.Card(t)
    card.engine_reset()

    def background(w):
        M.base_state(w)
        M.clear(w, SURF, PITCH * rows * 4)
        w.drain()
        _state(w, rows, BASE)
        _trap(w, rows, (0, 0, 0), ONE, 0, 0)
        w.drain()

    _, stuck = card.run(background)
    t.result("background drawn", None, stuck=stuck)
    if stuck is not None:
        return
    _read(t, card, rows, "background")

    def blend(w):
        _state(w, rows, cntl)
        _trap(w, rows, src, 0, 0, a_y_inc)
        w.drain()

    _, stuck = card.run(blend)
    t.result("done", None, stuck=stuck)
    if stuck is None:
        _read(t, card, rows, "blended")


@test(requires=M.RAGE2DVD, cases=list(FULL))
def rage2_blend_full(t, case):
    """256 x 256: d = X, alpha = Y; see the module docstring."""
    fog, s, d, src = FULL[case]
    _case(t, 256, ONE, _cntl(fog, s, d), src)


@test(requires=M.RAGE2DVD, cases=CODE_CASES)
def rage2_blend_codes(t, case):
    """256 x 16: d = X, alpha = 17Y, source SRC_B; factor codes from the case name."""
    s, d = (int(p[1:]) for p in case.split("_"))
    _case(t, 16, 17 * ONE, _cntl(1, s, d), SRC_B)
