"""RAGE II+DVD: S/T stepping one register at a time, and interpolators past their range.

Follow-up to rage2_3d_regs.py (run 20261216-093741). In a shaded trapezoid there, S_START, S_XINC_START and
S_Y_INC never changed, and T stepped per row as 86Box does but not per lead step: a single step right
after row k took 0x10000 - (k - 1) x 0x100 off T_START, the values written to S_XINC_START and S_X_INC2.
Log-only; tools/rage2_3d_st_report.py RUN makes the tables.

  rage2_st_isolate  every S/T register zero but one (0x40000, inside every S/T field), a small trapezoid
                    with each of six lead patterns, every S/T register read before the start write and
                    after; under shading (SCALE_3D_FCN 3, the driver's 0x2902C5) and texturing
                    (SCALE_3D_FCN 2, the driver's 0x51290285 with a 32 x 32 ARGB1555 texture, TEX_5_OFF,
                    TEX_SIZE_PITCH 0x555, as macrun's tex/size32x32 case), plus a case with all of them
                    zero. Which registers move, and by how much, for which lead steps.
  rage2_3d_overflow colours going below 0 and past 255, down the rows and along a span (X_INC applies
                    per pixel along the span), and Z past 65535 and below 0 along a span and down the
                    rows with the Z buffer on (Z_CNTL 0x171: enabled, always passes, written). Logs every
                    pixel's channels and Z value.

Lead patterns (trailing edge vertical at X 40; lead at X 8 unless stated):
  vert3   vertical lead, 3 rows                 right1  one step right after row 1 (45-degree tie, BRES_SIGN)
  half3   one step right after row 2, 3 rows    left3   lead at X 30, one step left after row 2
  two1    two steps right after row 1           init1   two steps right before row 1 (starting error 3)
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

SURF, PITCH = 0x200000, 64
ROW0, NROWS = -8, 48
WINDOW = SURF + ROW0 * PITCH * 2
ZBUF = 0x280000                     # Z buffer: 16 bits a pixel, pitch 64
ZWINDOW = ZBUF + ROW0 * PITCH * 2
TEX_OFF = 0x300000                  # 32 x 32 ARGB1555
TEX_COLOUR = 0x7C1F

ST = ("S_X_INC2", "S_Y_INC2", "S_XY_INC2", "S_XINC_START", "S_Y_INC", "S_START",
      "T_X_INC2", "T_Y_INC2", "T_XY_INC2", "T_XINC_START", "T_Y_INC", "T_START")
COLOUR = ("RED_X_INC", "RED_Y_INC", "RED_START", "GREEN_X_INC", "GREEN_Y_INC", "GREEN_START",
          "BLUE_X_INC", "BLUE_Y_INC", "BLUE_START", "Z_X_INC", "Z_Y_INC", "Z_START",
          "ALPHA_X_INC", "ALPHA_Y_INC", "ALPHA_START")
READ = {n: getattr(M, n) for n in ST + COLOUR + ("DST_X", "DST_Y", "DST_BRES_ERR", "TRAIL_BRES_ERR",
                                                 "DST_BRES_LNTH", "GUI_STAT")}
VALUE = 0x00040000

BASE_CNTL = M.DST_X_DIR | M.DST_Y_DIR | M.DST_LAST_PEL | M.TRAIL_X_DIR | M.TRAP_FILL_DIR
VERT, HALF, TWO = (-1, 0, -2), (-3, 2, -4), (-1, 4, -2)
PATTERNS = {
    "vert3": dict(rows=3, lead=VERT, lead_x=8, cntl=BASE_CNTL),
    "right1": dict(rows=1, lead=(0, 2, -2), lead_x=8, cntl=BASE_CNTL | M.DST_BRES_SIGN | M.TRAIL_BRES_SIGN),
    "half3": dict(rows=3, lead=HALF, lead_x=8, cntl=BASE_CNTL),
    "left3": dict(rows=3, lead=HALF, lead_x=30, cntl=BASE_CNTL & ~M.DST_X_DIR),
    "two1": dict(rows=1, lead=TWO, lead_x=8, cntl=BASE_CNTL),
    "init1": dict(rows=1, lead=(3, 0, -2), lead_x=8, cntl=BASE_CNTL),
}
TRAIL_X, Y0 = 40, 4

MODES = {
    "shade": dict(scale_3d_cntl=M.SCALE_3D_SHADE),
    "tex": dict(scale_3d_cntl=0x51290285),          # fcn 2, TEX_MAP_AEN, MIP_MAP_DISABLE ... (macrun)
}


def setup(t):
    """Engine reset only (no VRAM access): also what the runner reruns after a hang."""
    init = t.boot.get(t.device.name, {}).get("gu_init") if t.device else None
    if init and init["ok"]:
        M.Card(t).engine_reset()


def _trapezoid(t, mode, pattern, interp, z=False, extra_setup=None):
    """Clear the window (and Z buffer, texture), set up one trapezoid with interp (every S/T and colour
    register not named is 0), read READ before and after; log them, the pixels and (z) the Z buffer."""
    p = PATTERNS[pattern]
    card = M.Card(t)
    card.engine_reset()
    values = {n: 0 for n in ST + COLOUR}
    values.update(interp)

    def prep(w):
        M.base_state(w)
        M.clear(w, WINDOW, NROWS * PITCH * 2)
        if z:
            M.clear(w, ZWINDOW, NROWS * PITCH * 2, 0x5A5A5A5A)
        if mode == "tex":
            M.fill(w, TEX_OFF, 32, M.PIX_2D_16, lr(0, 31), tb(0, 31), 0, 0, 32, 32, TEX_COLOUR)
        w.drain()

    def arm(w):
        M.trap_state(w, SURF, PITCH, lr(0, 63), tb(0, 47))
        w.reg(M.SCALE_3D_CNTL, MODES[mode]["scale_3d_cntl"])
        if mode == "tex":
            w.regs_(((M.TEX_SIZE_PITCH, 0x555), (M.TEX_0_OFF + 4 * 5, TEX_OFF)))
        if z:
            w.regs_(((M.Z_OFF_PITCH, M.off_pitch(ZBUF, PITCH)), (M.Z_CNTL, 0x171)))
        err, inc, dec = p["lead"]
        w.regs_([(M.SRC_HEIGHT1, 0), (M.DST_BRES_ERR, err), (M.DST_BRES_INC, inc), (M.DST_BRES_DEC, dec),
                 (M.DST_CNTL, p["cntl"]), (M.DST_Y_X_ALIAS, yx(p["lead_x"], Y0))]
                + [(getattr(M, n), v) for n, v in values.items()]
                + [(M.DST_CNTL, p["cntl"]), (M.TRAIL_BRES_ERR, 0xFFFFFFFF), (M.TRAIL_BRES_INC, 0),
                   (M.TRAIL_BRES_DEC, 0xFFFFFFFE)])
        w.drain()
        return {n: w.b.read(card.regs + off) for n, off in READ.items()}

    def start(w):
        w.reg(M.DST_BRES_LNTH, M.LOAD_TRAIL | (TRAIL_X << 16) | M.DRAW_TRAP | p["rows"])
        return w.b.read(card.regs + M.GUI_STAT)

    t.result("setup", dict(mode=mode, pattern=pattern, rows=p["rows"], lead=list(p["lead"]), lead_x=p["lead_x"],
                           trail_x=TRAIL_X, y=Y0, cntl=p["cntl"], z=z, interp=interp))
    _, stuck = card.run(prep)
    if stuck is not None:
        return
    before, stuck = card.run(arm)
    if stuck is not None:
        return
    t.result("before", {n: r.value for n, r in before.items()})
    started, stuck = card.run(start)
    if stuck is None:
        t.result("GUI_STAT after the start", started.value)
        stuck = card.settle()
    after, _ = card.run(lambda w: {n: w.b.read(card.regs + off) for n, off in READ.items()})
    t.result("after", {n: r.value for n, r in after.items()}, stuck=stuck)
    data = t.rig.read_block(card.ap + WINDOW, NROWS * PITCH * 2, 4)
    runs, count, values_ = M.runs16(data, PITCH, ROW0)
    t.result("drawn", {"pixels": count, "bbox": M.bbox(runs), "runs": runs[:64], "values": values_})
    t.save("window.zlib", zlib.compress(data, 6))
    rows = range(Y0, Y0 + p["rows"])
    px = struct.unpack(f"<{len(data) // 2}H", data)
    t.result("pixels", {str(y): list(px[(y - ROW0) * PITCH:(y - ROW0 + 1) * PITCH]) for y in rows})
    if z:
        zd = t.rig.read_block(card.ap + ZWINDOW, NROWS * PITCH * 2, 4)
        zp = struct.unpack(f"<{len(zd) // 2}H", zd)
        t.result("z", {str(y): list(zp[(y - ROW0) * PITCH:(y - ROW0 + 1) * PITCH]) for y in rows})
        t.save("z.zlib", zlib.compress(zd, 6))


ISOLATE = [f"{m}:{reg}:{pat}" for m in MODES for reg in ("none",) + ST for pat in PATTERNS]


@test(requires=M.RAGE2DVD, cases=ISOLATE)
def rage2_st_isolate(t, case):
    """One S/T register at VALUE (or none), all the others and the colours 0; see the module docstring."""
    mode, reg, pattern = case.split(":")
    _trapezoid(t, mode, pattern, {} if reg == "none" else {reg: VALUE})


ONE = 0x10000                       # 1.0 in a colour register (integer at 23:16)
ZONE = 0x1000                       # 1.0 in a Z register (integer at 27:12)
OVERFLOW = {
    # colours down the rows (vertical lead, 3 rows): 4, 0, -4 / 8, 0, -8 / 255, 271, 287
    "colour_rows": ("vert3", dict(RED_START=4 * ONE, RED_Y_INC=(-4 * ONE) & 0x1FFFFF0,
                                  GREEN_START=8 * ONE, GREEN_Y_INC=(-8 * ONE) & 0x1FFFFF0,
                                  BLUE_START=255 * ONE, BLUE_Y_INC=16 * ONE), False),
    # along a span (32 pixels): blue 16 down by 1 a pixel, red 240 up by 1, green 0 down by 0.5
    "colour_span": ("vert3", dict(BLUE_START=16 * ONE, BLUE_X_INC=(-ONE) & 0x1FFFFF0,
                                  RED_START=240 * ONE, RED_X_INC=ONE,
                                  GREEN_START=0, GREEN_X_INC=(-ONE // 2) & 0x1FFFFF0), False),
    # far out: red from 300 (bit 24 set) down by 8 a pixel through 255 and below 0; green 256 and
    # blue 0x1FF0000 (-1, or 511 if bit 24 isn't a sign) held across the span
    "colour_far": ("vert3", dict(RED_START=300 * ONE, RED_X_INC=(-8 * ONE) & 0x1FFFFF0,
                                 GREEN_START=256 * ONE, BLUE_START=(-1 * ONE) & 0x1FFFFF0), False),
    # Z along a span: 65520 up by 1 a pixel, and 4 down by 1 a pixel (row 2), Z buffer on
    "z_span_up": ("vert3", dict(Z_START=65520 * ZONE, Z_X_INC=ZONE), True),
    "z_span_down": ("vert3", dict(Z_START=4 * ZONE, Z_X_INC=(-ZONE) & 0x1FFFFFFF), True),
    # Z down the rows: 65530 up by 4 a row
    "z_rows_up": ("vert3", dict(Z_START=65530 * ZONE, Z_Y_INC=4 * ZONE), True),
}


@test(requires=M.RAGE2DVD, cases=list(OVERFLOW))
def rage2_3d_overflow(t, case):
    """Interpolators past their range; logs every pixel of the trapezoid's rows (and the Z buffer's)."""
    pattern, interp, z = OVERFLOW[case]
    _trapezoid(t, "shade", pattern, interp, z=z)
