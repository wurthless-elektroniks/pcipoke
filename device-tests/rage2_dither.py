"""RAGE II+DVD: the dither leftovers (next round, item 4).

From the macrun replay (yosemite-slop atirage/rage2dvd-86box.md, "Dithering"): with SCALE_DITHER set
(SCALE_3D_CNTL bit 1, with DITHER_EN bit 2) the RAGE II uses the Rage Pro's 4 x 8 rank table and
arithmetic, measured at ARGB1555 only; with SCALE_DITHER clear ("error diffusion", the Mac driver's usual
mode) the output averages to plain truncation with +-1 moves that no position pattern or 1D diffusion
model explained. 86Box also keeps a blended component's destination bits when the blend left it equal
(ordered mode only). These cases use flat, controlled colours instead of macrun's triangles.
Log-only; tools/rage2_dither_report.py RUN makes the tables.

  rage2_dither_ordered   every v = 0..255 as a flat 4 x 8 block (one rank-table cell each), R = G = B = v,
                         at ARGB1555 and RGB565: the table and the 6-bit green rule, measured directly
  rage2_dither_diffuse   SCALE_DITHER clear: flat single rows and 8-row blocks at several v, with
                         DITHER_INIT clear and set; the same row started at X 1, 2, 3, 16; filled right
                         to left; drawn three times over (once after an engine reset) to see whether the
                         pattern repeats; a slow ramp; RGB565; green alone
  rage2_dither_blend     a background of every level (4 x 8 blocks, ARGB1555 / RGB565) blended over with a
                         colour that leaves it unchanged (black added, or alpha 0 with SRCALPHA /
                         INVSRCALPHA), in ordered, diffusion and no-dither modes: does the card keep the
                         destination's bits (86Box) or re-dither (the Rage Pro)?

Shaded trapezoids with both edges vertical, the driver's set-up (SRC_CNTL 0x1024, source sizes 1), no Z,
on a 64 or 256-pixel-wide 16 bpp surface at 2 MB; colour registers take v in bits 23:16.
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

SURF = 0x200000
FMT = {"555": 3, "565": 4}
# SCALE_3D_CNTL: the driver's shading value 0x2902C5 is fcn 3, bit 9, PIX_EXPAND, DITHER_EN and blend
# fields that ALPHA_FOG 0 leaves unused. Dither bits 3:1 (DITHER_INIT, DITHER_EN, SCALE_DITHER) replaced.
SHADE = M.SCALE_3D_SHADE & ~0xE
DITHER_EN, SCALE_DITHER, DITHER_INIT = 0x4, 0x2, 0x8
MODES = {"ordered": DITHER_EN | SCALE_DITHER, "diffuse": DITHER_EN, "off": 0}
ONE = 0x10000


def setup(t):
    """Engine reset only (no VRAM access): also what the runner reruns after a hang."""
    init = t.boot.get(t.device.name, {}).get("gu_init") if t.device else None
    if init and init["ok"]:
        M.Card(t).engine_reset()


def _state(w, pitch, rows, fmt, cntl):
    M.trap_state(w, SURF, pitch, lr(0, pitch - 1), tb(0, rows - 1))
    w.regs_(((M.DP_PIX_WIDTH, (M.PIX_3D_DRIVER & ~0xF) | FMT[fmt]), (M.SCALE_3D_CNTL, cntl)))


def _span(w, x0, x1, y, rows, rgb, x_inc=(0, 0, 0), alpha=0xFF, rtl=False):
    """A flat (or X-ramped) trapezoid over columns [x0, x1), rows y..y+rows-1, both edges vertical.
    rgb are 8-bit levels (ints) or raw register values (> 255); right to left: lead at x1 - 1."""
    raw = [c << 16 if c <= 255 else c for c in rgb]
    cntl = M.DST_Y_DIR | M.DST_LAST_PEL | M.TRAIL_X_DIR | (M.DST_X_DIR | M.TRAP_FILL_DIR if not rtl else 0)
    lead, trail = (x0, x1) if not rtl else (x1 - 1, x0 - 1)
    w.regs_(((M.SRC_HEIGHT1, 0), (M.DST_BRES_ERR, 0xFFFFFFFF), (M.DST_BRES_INC, 0), (M.DST_BRES_DEC, 0xFFFFFFFE),
             (M.DST_CNTL, cntl), (M.DST_Y_X_ALIAS, yx(lead, y)),
             (M.RED_START, raw[0]), (M.RED_X_INC, x_inc[0]), (M.RED_Y_INC, 0),
             (M.GREEN_START, raw[1]), (M.GREEN_X_INC, x_inc[1]), (M.GREEN_Y_INC, 0),
             (M.BLUE_START, raw[2]), (M.BLUE_X_INC, x_inc[2]), (M.BLUE_Y_INC, 0),
             (M.ALPHA_START, alpha << 16), (M.ALPHA_X_INC, 0), (M.ALPHA_Y_INC, 0),
             (M.Z_START, 0), (M.Z_X_INC, 0), (M.Z_Y_INC, 0),
             (M.DST_CNTL, cntl), (M.TRAIL_BRES_ERR, 0xFFFFFFFF), (M.TRAIL_BRES_INC, 0),
             (M.TRAIL_BRES_DEC, 0xFFFFFFFE),
             (M.DST_BRES_LNTH, M.LOAD_TRAIL | ((trail & 0x7FFF) << 16) | M.DRAW_TRAP | rows)))


def _read(t, card, pitch, rows, name="surface"):
    data = t.rig.read_block(card.ap + SURF, pitch * rows * 2, 4)
    t.save(f"{name}.zlib", zlib.compress(data, 6))
    return data


def _run(t, pitch, rows, draws, label, background=None):
    """Clear (or fill the background), run each draw(w) in turn, read the surface."""
    card = M.Card(t)
    card.engine_reset()

    def build(w):
        M.base_state(w)
        M.clear(w, SURF, pitch * rows * 2)
        w.drain()
        if background:
            background(w)
            w.drain()
        for d in draws:
            d(w)
        w.drain()

    _, stuck = card.run(build)
    t.result("done", None, stuck=stuck, label=label)
    if stuck is None:
        return card, _read(t, card, pitch, rows)
    return card, None


# ---------------------------------------------------------------- ordered: the table, 555 and 565

@test(requires=M.RAGE2DVD, cases=list(FMT))
def rage2_dither_ordered(t, case):
    """v = 0..255 as 4 x 8 blocks at X 4(v mod 64), Y 8(v div 64) on a 256 x 32 surface, R = G = B = v."""
    pitch, rows = 256, 32

    def draw(w):
        _state(w, pitch, rows, case, SHADE | MODES["ordered"])
        for v in range(256):
            x, y = 4 * (v % 64), 8 * (v // 64)
            _span(w, x, x + 4, y, 8, (v, v, v))

    t.result("setup", dict(format=case, pitch=pitch, rows=rows, layout="v at X 4(v%64), Y 8(v//64), 4x8"))
    _run(t, pitch, rows, [draw], case)


# ---------------------------------------------------------------- error diffusion

FLAT_V = (0x40, 0x42, 0x44, 0x46, 0x47, 0x84, 0xC3)


def _diffuse(fmt="555", init=False, **span):
    return dict(fmt=fmt, init=init, span=span)


DIFFUSE = {}
for _v in FLAT_V:
    DIFFUSE[f"flat_{_v:02x}"] = _diffuse(spans=[dict(x0=0, x1=64, y=0, rows=1, rgb=(_v, _v, _v))])
    DIFFUSE[f"flat_{_v:02x}_init"] = _diffuse(init=True, spans=[dict(x0=0, x1=64, y=0, rows=1, rgb=(_v, _v, _v))])
for _v in (0x44, 0x46):
    DIFFUSE[f"rows_{_v:02x}"] = _diffuse(spans=[dict(x0=0, x1=64, y=0, rows=8, rgb=(_v, _v, _v))])
    DIFFUSE[f"rows_{_v:02x}_init"] = _diffuse(init=True, spans=[dict(x0=0, x1=64, y=0, rows=8, rgb=(_v, _v, _v))])
DIFFUSE["startx"] = _diffuse(spans=[dict(x0=x, x1=x + 32, y=y, rows=1, rgb=(0x44,) * 3)
                                    for y, x in enumerate((0, 1, 2, 3, 16))])
DIFFUSE["rtl_44"] = _diffuse(spans=[dict(x0=0, x1=64, y=0, rows=1, rgb=(0x44,) * 3, rtl=True),
                                    dict(x0=0, x1=64, y=1, rows=1, rgb=(0x44,) * 3)])
DIFFUSE["separate_rows_44"] = _diffuse(spans=[dict(x0=0, x1=64, y=y, rows=1, rgb=(0x44,) * 3) for y in range(8)])
DIFFUSE["ramp"] = _diffuse(spans=[dict(x0=0, x1=64, y=0, rows=4, rgb=(0x40,) * 3, x_inc=(ONE // 8,) * 3)])
DIFFUSE["565_flat_44"] = _diffuse(fmt="565", spans=[dict(x0=0, x1=64, y=0, rows=4, rgb=(0x44,) * 3)])
DIFFUSE["green_only_44"] = _diffuse(spans=[dict(x0=0, x1=64, y=0, rows=4, rgb=(0, 0x44, 0))])
DIFFUSE["channels_differ"] = _diffuse(spans=[dict(x0=0, x1=64, y=0, rows=4, rgb=(0x42, 0x44, 0x46))])
DIFFUSE["repeat_44"] = None             # special: drawn three times, read after each


@test(requires=M.RAGE2DVD, cases=list(DIFFUSE))
def rage2_dither_diffuse(t, case):
    """SCALE_DITHER clear (the driver's mode); 64 x 8 surface. See the module docstring."""
    pitch, rows = 64, 8
    if case == "repeat_44":
        _repeat(t, pitch, rows)
        return
    c = DIFFUSE[case]
    cntl = SHADE | MODES["diffuse"] | (DITHER_INIT if c["init"] else 0)

    def draw(w):
        _state(w, pitch, rows, c["fmt"], cntl)
        for s in c["span"]["spans"]:
            _span(w, **s)

    t.result("setup", dict(format=c["fmt"], dither_init=c["init"], scale_3d_cntl=cntl, pitch=pitch, rows=rows,
                           spans=[dict(s, rgb=list(s["rgb"]), x_inc=list(s.get("x_inc", (0, 0, 0)))) for s in c["span"]["spans"]]))
    _run(t, pitch, rows, [draw], case)


def _repeat(t, pitch, rows):
    """The same 64-pixel row of v 0x44 at Y 0: drawn, read; drawn again over it, read; engine reset,
    drawn again, read."""
    cntl = SHADE | MODES["diffuse"]

    def draw(w):
        _state(w, pitch, rows, "555", cntl)
        _span(w, 0, 64, 0, 1, (0x44,) * 3)

    t.result("setup", dict(format="555", scale_3d_cntl=cntl, pitch=pitch, rows=1, spans=[dict(x0=0, x1=64, y=0, rows=1,
                                                                                         rgb=[0x44] * 3)]))
    card, first = _run(t, pitch, rows, [draw], "first")
    if first is None:
        return
    _, stuck = card.run(lambda w: (draw(w), w.drain()))
    t.result("second draw", None, stuck=stuck)
    _read(t, card, pitch, 1, "second")
    card.engine_reset()
    _, stuck = card.run(lambda w: (draw(w), w.drain()))
    t.result("third draw (after an engine reset)", None, stuck=stuck)
    _read(t, card, pitch, 1, "third")


# ---------------------------------------------------------------- blending over an equal destination

def _blend_cntl(recipe):
    # ALPHA_FOG 1 (bits 12:11) = blend; source factor 18:16, destination 21:19 (1 ONE, 4 SRCALPHA, 5 INVSRCALPHA)
    return (1 << 11) | ((1 << 16) | (1 << 19) if recipe == "add_black" else (4 << 16) | (5 << 19))


BLEND = {f"{fmt}_{recipe}_{mode}": (fmt, recipe, mode)
         for fmt in FMT for recipe in ("add_black", "alpha0") for mode in MODES}


@test(requires=M.RAGE2DVD, cases=list(BLEND))
def rage2_dither_blend(t, case):
    """A background of every level as 4 x 8 blocks (2D fills: ARGB1555 level L in all three channels at
    X 4L; RGB565 red/blue L, green 2L), blended over by one shaded trapezoid that leaves it equal."""
    fmt, recipe, mode = BLEND[case]
    pitch, rows = 128, 8
    levels = 32

    def background(w):
        for L in range(levels):
            colour = (L << 10) | (L << 5) | L if fmt == "555" else (L << 11) | ((2 * L) << 5) | L
            M.fill(w, SURF, pitch, (M.PIX_2D_16 & ~0xFFF) | (FMT[fmt] * 0x101), lr(0, pitch - 1), tb(0, rows - 1),
                   4 * L, 0, 4, rows, colour)

    rgb = (0, 0, 0) if recipe == "add_black" else (0x5A, 0xA5, 0x3C)
    cntl = (SHADE & ~(0x3F << 16)) | MODES[mode] | _blend_cntl(recipe)

    def draw(w):
        _state(w, pitch, rows, fmt, cntl)
        _span(w, 0, 4 * levels, 0, rows, rgb, alpha=0 if recipe == "alpha0" else 0xFF)

    t.result("setup", dict(format=fmt, recipe=recipe, mode=mode, scale_3d_cntl=cntl, pitch=pitch, rows=rows,
                           levels=levels, rgb=list(rgb)))
    card = M.Card(t)
    card.engine_reset()

    def build(w):
        M.base_state(w)
        M.clear(w, SURF, pitch * rows * 2)
        w.drain()
        background(w)
        w.drain()

    _, stuck = card.run(build)
    if stuck is not None:
        return
    _read(t, card, pitch, rows, "background")
    _, stuck = card.run(lambda w: (draw(w), w.drain()))
    t.result("done", None, stuck=stuck)
    if stuck is None:
        _read(t, card, pitch, rows, "blended")
