"""RAGE II+DVD: what the 3D engine writes to a pixel's alpha (next round, item 5).

From the macrun replay (yosemite-slop atirage/rage2dvd-86box.md, "Leads followed"): the card's 3D pixels
had the ARGB1555 alpha bit and the ARGB8888 alpha byte clear where 86Box writes the interpolated alpha (bit
set from 128). Those surfaces had been cleared to 0, so "writes 0" and "leaves the destination's alpha
alone" look the same there; and the driver's alpha iterator was mostly 0 or 255. These cases put a known
alpha in the destination first and draw rows with known iterator values. Log-only;
tools/rage2_alpha_report.py RUN makes the tables.

Every case: a 64 x 8 destination at 2 MB filled (2D) with a background colour whose alpha is clear or set
(ARGB1555 bit 15; ARGB8888 byte 0xAA; ARGB4444 nibble 0xA), read back, then eight one-row shaded
trapezoids, one a row, colour (0x80, 0x40, 0x20) with no dithering, each with its own ALPHA_START and
ALPHA_X_INC (ROWS), read back again.

  rage2_alpha_dst   ARGB1555, ARGB8888 and ARGB4444 (DP_PIX_WIDTH 15: run 20261216-101734 says the RAGE
                    II has none, the 3D engine stalls on every 4444 case and an engine reset clears it) x
                    background alpha clear / set x seven SCALE_3D_CNTL set-ups (MODES): no blending,
                    diffusion dither, blends ONE/ZERO, ZERO/ONE, SRCALPHA/INVSRCALPHA, codes 6/7 (the Rage
                    Pro's DSTALPHA/INVDSTALPHA: does the RAGE II read destination alpha?), and fog
  rage2_alpha_tex   ARGB1555 destination, a uniform 32 x 32 ARGB1555 texture with the alpha bit clear or set,
                    x background alpha clear / set x five texture set-ups (TEX_MODES): macrun's
                    TEX_MAP_AEN + TEX_AMASK_AEN, the same with TEX_AMASK_MODE, TEX_MAP_AEN alone, neither,
                    and TEX_MAP_AEN with SRCALPHA/INVSRCALPHA blending

Trapezoids as in rage2_dither.py (the driver's set-up, both edges vertical, no Z); DP_WRITE_MASK all ones.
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

SURF, PITCH, NROWS = 0x200000, 64, 8
SURF_BYTES = PITCH * NROWS * 4          # read 4 bytes a pixel whatever the format: an unknown one may be wider
TEX_OFF = 0x300000
COLOUR = (0x80, 0x40, 0x20)

# Destination formats: DP_PIX_WIDTH destination code, bytes a pixel, background with alpha clear / set.
# Background colour (7, 7, 7) in 5 bits, 0x38 in 8, 3 in 4: distinct from COLOUR and from 0.
FORMATS = {
    "1555": dict(code=3, bpp=2, bg={"clear": 0x1CE7, "set": 0x9CE7}),
    "8888": dict(code=6, bpp=4, bg={"clear": 0x00383838, "set": 0xAA383838}),
    "4444": dict(code=15, bpp=2, bg={"clear": 0x0333, "set": 0xA333}),
}

# (label, ALPHA_START, ALPHA_X_INC): 16.16 in bits 23:0, as the driver writes them
ROWS = [("0", 0x000000, 0), ("127", 0x7F0000, 0), ("128", 0x800000, 0), ("255", 0xFF0000, 0),
        ("127.5", 0x7F8000, 0), ("ramp 0+4x", 0x000000, 0x40000), ("ramp 2+4x", 0x020000, 0x40000),
        ("255.5", 0xFF8000, 0)]

# SCALE_3D_CNTL: the driver's shading value 0x2902C5 without its dither bits and blend factors (PIX_EXPAND,
# fcn 3, NEAREST_TEX_VIS); ALPHA_FOG 12:11 (1 blend, 2 fog), source factor 18:16, destination 21:19.
BASE = 0x000002C1
DITHER_EN = 0x4


def _blend(src, dst):
    return (1 << 11) | (src << 16) | (dst << 19)


MODES = {
    "plain": BASE,
    "diffuse": BASE | DITHER_EN,
    "one_zero": BASE | _blend(1, 0),
    "zero_one": BASE | _blend(0, 1),
    "srcalpha": BASE | _blend(4, 5),
    "dstalpha": BASE | _blend(6, 7),
    "fog": BASE | (2 << 11),
}

# Texturing: macrun tex/size32x32's 0x51290285 is fcn 2, PIX_EXPAND, DITHER_EN, NEAREST_TEX_VIS,
# MIP_MAP_DISABLE, TEX_AMASK_AEN, TEX_MAP_AEN (blend fields unused with ALPHA_FOG 0). Dither off here.
TEX_BASE = 0x01000281
TEX_AMASK_AEN, TEX_AMASK_MODE, TEX_MAP_AEN = 1 << 28, 1 << 29, 1 << 30
TEX_MODES = {
    "aen_amask": TEX_BASE | TEX_MAP_AEN | TEX_AMASK_AEN,
    "aen_amask_mode": TEX_BASE | TEX_MAP_AEN | TEX_AMASK_AEN | TEX_AMASK_MODE,
    "aen": TEX_BASE | TEX_MAP_AEN,
    "none": TEX_BASE,
    "aen_srcalpha": TEX_BASE | TEX_MAP_AEN | _blend(4, 5),
}
TEXEL = {"a0": 0x7C1F, "a1": 0xFC1F}


def setup(t):
    """Engine reset only (no VRAM access): also what the runner reruns after a hang."""
    init = t.boot.get(t.device.name, {}).get("gu_init") if t.device else None
    if init and init["ok"]:
        M.Card(t).engine_reset()


def _row(w, y, a_start, a_inc):
    cntl = M.DST_X_DIR | M.DST_Y_DIR | M.DST_LAST_PEL | M.TRAIL_X_DIR | M.TRAP_FILL_DIR
    w.regs_(((M.SRC_HEIGHT1, 0), (M.DST_BRES_ERR, 0xFFFFFFFF), (M.DST_BRES_INC, 0), (M.DST_BRES_DEC, 0xFFFFFFFE),
             (M.DST_CNTL, cntl), (M.DST_Y_X_ALIAS, yx(0, y)),
             (M.RED_START, COLOUR[0] << 16), (M.RED_X_INC, 0), (M.RED_Y_INC, 0),
             (M.GREEN_START, COLOUR[1] << 16), (M.GREEN_X_INC, 0), (M.GREEN_Y_INC, 0),
             (M.BLUE_START, COLOUR[2] << 16), (M.BLUE_X_INC, 0), (M.BLUE_Y_INC, 0),
             (M.ALPHA_START, a_start), (M.ALPHA_X_INC, a_inc), (M.ALPHA_Y_INC, 0),
             (M.Z_START, 0), (M.Z_X_INC, 0), (M.Z_Y_INC, 0),
             (M.DST_CNTL, cntl), (M.TRAIL_BRES_ERR, 0xFFFFFFFF), (M.TRAIL_BRES_INC, 0),
             (M.TRAIL_BRES_DEC, 0xFFFFFFFE),
             (M.DST_BRES_LNTH, M.LOAD_TRAIL | (PITCH << 16) | M.DRAW_TRAP | 1)))


def _read(t, card, name):
    data = t.rig.read_block(card.ap + SURF, SURF_BYTES, 4)
    t.save(f"{name}.zlib", zlib.compress(data, 6))
    return data


def _case(t, fmt, bg, cntl, texel=None):
    f = FORMATS[fmt]
    background = f["bg"][bg]
    t.result("setup", dict(format=fmt, code=f["code"], bpp=f["bpp"], pitch=PITCH, rows=NROWS,
                           background=background, scale_3d_cntl=cntl, colour=list(COLOUR), texel=texel,
                           alpha_rows=[[label, a, inc] for label, a, inc in ROWS]))
    card = M.Card(t)
    card.engine_reset()

    def prep(w):
        M.base_state(w)
        M.clear(w, SURF, SURF_BYTES)
        w.drain()
        pix, px_w = (M.PIX_2D_32, PITCH) if f["bpp"] == 4 else (M.PIX_2D_16, PITCH)
        M.fill(w, SURF, px_w, pix, lr(0, PITCH - 1), tb(0, NROWS - 1), 0, 0, PITCH, NROWS, background)
        if texel is not None:
            M.fill(w, TEX_OFF, 32, M.PIX_2D_16, lr(0, 31), tb(0, 31), 0, 0, 32, 32, texel)
        w.drain()

    _, stuck = card.run(prep)
    t.result("prepared", None, stuck=stuck)
    if stuck is not None:
        return
    _read(t, card, "background")

    def draw(w):
        M.trap_state(w, SURF, PITCH, lr(0, PITCH - 1), tb(0, NROWS - 1))
        w.regs_(((M.DP_PIX_WIDTH, (M.PIX_3D_DRIVER & ~0xF) | f["code"]), (M.DP_WRITE_MASK, 0xFFFFFFFF),
                 (M.SCALE_3D_CNTL, cntl)))
        if texel is not None:
            w.regs_(((M.TEX_SIZE_PITCH, 0x555), (M.TEX_0_OFF + 4 * 5, TEX_OFF)))
        for y, (_, a, inc) in enumerate(ROWS):
            _row(w, y, a, inc)
        w.drain()

    _, stuck = card.run(draw)
    t.result("done", None, stuck=stuck)
    if stuck is None:
        _read(t, card, "drawn")


DST = [f"{fmt}_{bg}_{mode}" for fmt in FORMATS for bg in ("clear", "set") for mode in MODES]


@test(requires=M.RAGE2DVD, cases=DST)
def rage2_alpha_dst(t, case):
    """Shaded rows over a background with alpha clear or set; see the module docstring."""
    fmt, bg, mode = case.split("_", 2)
    _case(t, fmt, bg, MODES[mode])


TEX = [f"{mode}_{a}_{bg}" for mode in TEX_MODES for a in TEXEL for bg in ("clear", "set")]


@test(requires=M.RAGE2DVD, cases=TEX)
def rage2_alpha_tex(t, case):
    """Textured rows (a uniform texture, so S/T 0 is enough) over an ARGB1555 background."""
    mode, a, bg = case.rsplit("_", 2)
    _case(t, "1555", bg, TEX_MODES[mode], texel=TEXEL[a])
