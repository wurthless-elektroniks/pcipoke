"""mach64 GT-B (RAGE II+DVD, RAGE IIC): the wrapped part of a crossed trapezoid row, left of X 0 and past the pitch.

When the edges cross, a row runs from the lead in the fill direction, X wrapping at 13 bits, until it reaches the trail:
"everything but [trail, lead)" (rage2_fields.py, rage2_stall.py). Those runs had the scissor from 0, so whatever the row
did at negative X was cut. Here the scissor reaches left of 0 (to -64, to -4096) and past the pitch (to 4095), and a row of
256 pixels pitch sits in the middle of 48 rows of known background, so a pixel at X -n lands n pixels before its row and
one past the pitch lands in the rows below, where the readback sees it. Shaded with a red ramp along X (1/32 a pixel,
from 0, so each pixel says how far the row had walked) and a green step per row.

  rage2_crossed_rows   both fill directions, crossed by 16 and by 1 (a whole 8,192-pixel row), lead and trail both
                       left of 0, at ARGB8888 without dither; scissor from 0 (as before), -64, -4096, and -4096 to 4095
  rage2_crossed_z      two of them with the Z buffer written (test ALWAYS): does Z land where the colour does?
  rage2_crossed_555    two at ARGB1555 with error diffusion: the carry through the wrapped part, drawn this time

Log-only. Every case saves its register writes and the surface (and Z); tools/rage2_crossed_report.py RUN draws the same
with tools/rage2_render.c and compares every pixel of the 48 rows.

Run 20261221-160343 (both cards): all 13 cases exact, colour and Z. The wrapped part is drawn at row start + x like any
other pixel, left of 0 and past the pitch, clipped by the scissor only; colour, Z and the dither carry step through it.
"""
import importlib.util
import os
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

SURF, ZBUF, PITCH, ROWS, Y0, DRAWN = 0x200000, 0x280000, 256, 48, 24, 3
BACKGROUND = {"8888": 0x00405060, "555": 0x3DEF3DEF}
Z_BACKGROUND = 0x80008000
PIX = {"8888": 6, "555": 3}
SHADE = M.SCALE_3D_SHADE & ~0x4                 # dither off
DIFFUSE = M.SCALE_3D_SHADE                      # the driver's: error diffusion

# lead X, trail X, fill to the right, scissor left, scissor right
GEOMETRY = {
    "ltr_by16_sc0": (0, -16, True, 0, 255),
    "ltr_by16_left64": (0, -16, True, -64, 255),
    "ltr_by16_left4096": (0, -16, True, -4096, 255),
    "ltr_by16_full": (0, -16, True, -4096, 4095),
    "ltr_by1_full": (41, 40, True, -4096, 4095),
    "ltr_lead40_trail8_full": (40, 8, True, -4096, 4095),
    "ltr_both_negative_full": (-20, -40, True, -4096, 4095),
    "rtl_by16_left4096": (0, 16, False, -4096, 255),
    "rtl_by16_full": (0, 16, False, -4096, 4095),
}
ROW_CASES = {name: dict(geometry=g) for name, g in GEOMETRY.items()}
Z_CASES = {f"{name}_z": dict(geometry=GEOMETRY[name], z=True) for name in ("ltr_by16_left4096", "rtl_by16_full")}
DITHER_CASES = {f"{name}_555": dict(geometry=GEOMETRY[name], fmt="555", cntl=DIFFUSE)
                for name in ("ltr_by16_full", "rtl_by16_left4096")}


def setup(t):
    """Engine reset only (no VRAM access): also what the runner reruns after a hang."""
    if M.ready(t):
        M.Card(t).engine_reset()


class Recorder(M.Writer):
    def __init__(self, w):
        super().__init__(w.b, w.regs)
        self.log = []

    def reg(self, off, value, width=4):
        super().reg(off, value, width)
        self.log.append((off, value & 0xFFFFFFFF))


def _case(t, c):
    lead, trail, right, sc_left, sc_right = c["geometry"]
    fmt, z, cntl = c.get("fmt", "8888"), c.get("z", False), c.get("cntl", SHADE)
    n = 4 if fmt == "8888" else 2
    card = M.Card(t)
    card.engine_reset()

    def draw(w):
        M.base_state(w)
        M.clear(w, SURF, PITCH * ROWS * n, BACKGROUND[fmt])
        if z:
            M.clear(w, ZBUF, PITCH * ROWS * 2, Z_BACKGROUND)
        w.drain()
        w = Recorder(w)
        M.trap_state(w, SURF, PITCH, lr(sc_left, sc_right), tb(0, ROWS - 1))
        w.regs_(((M.DP_PIX_WIDTH, M.PIX_3D_DRIVER & 0xFFFFFFF0 | PIX[fmt]), (M.DP_WRITE_MASK, 0xFFFFFFFF), (M.SCALE_3D_CNTL, cntl),
                 (M.Z_OFF_PITCH, M.off_pitch(ZBUF, PITCH)), (M.Z_CNTL, 0x171 if z else 0)))
        dc = M.DST_Y_DIR | M.DST_LAST_PEL | M.TRAIL_X_DIR | (M.DST_X_DIR | M.TRAP_FILL_DIR if right else 0)
        w.regs_(((M.DST_BRES_ERR, 0xFFFFFFFF), (M.DST_BRES_INC, 0), (M.DST_BRES_DEC, 0xFFFFFFFE), (M.DST_CNTL, dc),
                 (M.DST_Y_X_ALIAS, yx(lead, Y0)),
                 (M.RED_X_INC, 0x800), (M.RED_Y_INC, 0), (M.RED_START, 0),
                 (M.GREEN_X_INC, 0), (M.GREEN_Y_INC, 0x400000), (M.GREEN_START, 0x100000),
                 (M.BLUE_X_INC, 0), (M.BLUE_Y_INC, 0), (M.BLUE_START, 0xC00000),
                 (M.ALPHA_X_INC, 0), (M.ALPHA_Y_INC, 0), (M.ALPHA_START, 0xFF0000),
                 # Z: 0x1000 a row, 1 a pixel (12 fraction bits), so a Z value says where it was walked too
                 (M.Z_X_INC, 0x1000), (M.Z_Y_INC, 0x1000000), (M.Z_START, 0x100000),
                 (M.TRAIL_BRES_ERR, 0xFFFFFFFF), (M.TRAIL_BRES_INC, 0), (M.TRAIL_BRES_DEC, 0xFFFFFFFE),
                 (M.DST_BRES_LNTH, M.LOAD_TRAIL | (trail & 0x7FFF) << 16 | M.DRAW_TRAP | DRAWN)))
        w.drain()
        return w.log

    t.result("setup", dict(lead=lead, trail=trail, fill_right=right, scissor=[sc_left, sc_right], format=fmt, z=z,
                           scale_3d_cntl=cntl, rows=ROWS, y0=Y0, drawn=DRAWN, pitch=PITCH, background=BACKGROUND[fmt],
                           z_background=Z_BACKGROUND if z else None))
    log, stuck = card.run(draw)
    t.result("done", None, stuck=stuck)
    if stuck is not None:
        return
    t.save("writes.zlib", zlib.compress(struct.pack(f"<{2 * len(log)}I", *(v for pair in log for v in pair)), 9))
    t.save("surface.zlib", zlib.compress(t.rig.read_block(card.ap + SURF, PITCH * ROWS * n, 4), 6))
    if z:
        t.save("z.zlib", zlib.compress(t.rig.read_block(card.ap + ZBUF, PITCH * ROWS * 2, 4), 6))


@test(requires=M.RAGE2, cases=list(ROW_CASES))
def rage2_crossed_rows(t, case):
    _case(t, ROW_CASES[case])


@test(requires=M.RAGE2, cases=list(Z_CASES))
def rage2_crossed_z(t, case):
    _case(t, Z_CASES[case])


@test(requires=M.RAGE2, cases=list(DITHER_CASES))
def rage2_crossed_555(t, case):
    _case(t, DITHER_CASES[case])
