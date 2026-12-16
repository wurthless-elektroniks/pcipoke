"""RAGE II+DVD: Z per pixel, shaded against textured (next round, item 6b).

The macrun replay through 86Box (yosemite-slop atirage/rage2dvd-86box.md, "Results") left 445 Z surfaces
differing in value. Untextured triangles (geom) give the card's Z exactly; the differences are where
textured triangles overlap untextured ones at nearly the same depth (mipsweep, tex, multitex2, ...). There
the card's textured triangles come out nearer in some places and farther in others than 86Box's, which
gives them the same Z as untextured ones. Item 2 (rage2_3d_regs.py) checked Z stepping only while
shading, and S/T showed that the two modes step some interpolators differently (rage2_3d_st.py). These
cases draw the same trapezoids shaded and textured, with the Z buffer on, and log every Z value written.
Log-only; tools/rage2_z_report.py RUN makes the tables.

  rage2_z_plane   mode (shade; tex, a uniform texture with S/T 0; tex_st, the same with S and T moving)
                  x lead pattern (vertical, one or two steps right, half a pixel a row, steps left, steps
                  before the first row, longer slopes) x Z set (whole, fractional and negative increments)

Shaded: the driver's SCALE_3D_CNTL 0x2902C5. Textured: macrun tex/size32x32's 0x51290285 (fcn 2,
TEX_MAP_AEN, TEX_AMASK_AEN) over a 32 x 32 ARGB1555 texture with the alpha bit set (so nothing is masked),
TEX_SIZE_PITCH 0x555 at TEX_5_OFF. Z_CNTL 0x171: Z on, test ALWAYS, Z written. The colour surface and the
Z buffer are 64 pixels wide, 16 rows from 2 MB and 2.5 MB; the Z buffer is cleared to 0x5A5A first.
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

SURF, ZBUF, PITCH, NROWS = 0x200000, 0x280000, 64, 16
TEX_OFF, TEXEL = 0x300000, 0xFC1F
ZONE = 0x1000                       # 1.0 in a Z register (integer at 27:12)
ZMASK = 0x1FFFFFFF
Y0, TRAIL_X = 4, 40

BASE_CNTL = M.DST_X_DIR | M.DST_Y_DIR | M.DST_LAST_PEL | M.TRAIL_X_DIR | M.TRAP_FILL_DIR
VERT, HALF, TWO = (-1, 0, -2), (-3, 2, -4), (-1, 4, -2)
# lead edge (ERR, INC, DEC), as in rage2_3d_st.py, plus longer slopes
PATTERNS = {
    "vert3": dict(rows=3, lead=VERT, lead_x=8, cntl=BASE_CNTL),
    "right1": dict(rows=1, lead=(0, 2, -2), lead_x=8, cntl=BASE_CNTL | M.DST_BRES_SIGN | M.TRAIL_BRES_SIGN),
    "half3": dict(rows=3, lead=HALF, lead_x=8, cntl=BASE_CNTL),
    "half8": dict(rows=8, lead=HALF, lead_x=4, cntl=BASE_CNTL),
    "left3": dict(rows=3, lead=HALF, lead_x=30, cntl=BASE_CNTL & ~M.DST_X_DIR),
    "left8": dict(rows=8, lead=TWO, lead_x=30, cntl=BASE_CNTL & ~M.DST_X_DIR),
    "two1": dict(rows=1, lead=TWO, lead_x=8, cntl=BASE_CNTL),
    "two6": dict(rows=6, lead=TWO, lead_x=4, cntl=BASE_CNTL),
    "init1": dict(rows=1, lead=(3, 0, -2), lead_x=8, cntl=BASE_CNTL),
}
ZSETS = {
    "whole": dict(Z_START=1000 * ZONE, Z_X_INC=3 * ZONE + ZONE // 4, Z_Y_INC=17 * ZONE + ZONE // 2),
    "frac": dict(Z_START=0x0123456, Z_X_INC=0x0ABC, Z_Y_INC=0x1F0F3),
    "neg": dict(Z_START=30000 * ZONE, Z_X_INC=(-(2 * ZONE + ZONE // 2)) & ZMASK,
                Z_Y_INC=(-(7 * ZONE + 3 * ZONE // 4)) & ZMASK),
}
MODES = {
    "shade": dict(cntl=M.SCALE_3D_SHADE, tex=False, st={}),
    "tex": dict(cntl=0x51290285, tex=True, st={}),
    "tex_st": dict(cntl=0x51290285, tex=True, st=dict(S_XINC_START=0x40000, S_Y_INC=0x20000,
                                                      T_XINC_START=0x20000, T_Y_INC=0x40000)),
}
READ = ("Z_START", "Z_X_INC", "Z_Y_INC", "DST_X", "DST_Y", "GUI_STAT")
INTERP = ("S_X_INC2", "S_Y_INC2", "S_XY_INC2", "S_XINC_START", "S_Y_INC", "S_START",
          "T_X_INC2", "T_Y_INC2", "T_XY_INC2", "T_XINC_START", "T_Y_INC", "T_START",
          "RED_X_INC", "RED_Y_INC", "RED_START", "GREEN_X_INC", "GREEN_Y_INC", "GREEN_START",
          "BLUE_X_INC", "BLUE_Y_INC", "BLUE_START", "ALPHA_X_INC", "ALPHA_Y_INC", "ALPHA_START")


def setup(t):
    """Engine reset only (no VRAM access): also what the runner reruns after a hang."""
    init = t.boot.get(t.device.name, {}).get("gu_init") if t.device else None
    if init and init["ok"]:
        M.Card(t).engine_reset()


CASES = [f"{m}:{p}:{z}" for m in MODES for p in PATTERNS for z in ZSETS]


@test(requires=M.RAGE2DVD, cases=CASES)
def rage2_z_plane(t, case):
    """One trapezoid, Z buffer on (test ALWAYS); every Z value of the window logged."""
    mode, pattern, zset = case.split(":")
    md, p, zs = MODES[mode], PATTERNS[pattern], ZSETS[zset]
    card = M.Card(t)
    card.engine_reset()
    values = {n: 0 for n in INTERP}
    values.update(md["st"])
    values.update(RED_START=0x800000, GREEN_START=0x400000, BLUE_START=0x200000, ALPHA_START=0xFF0000)
    values.update(zs)

    def prep(w):
        M.base_state(w)
        M.clear(w, SURF, NROWS * PITCH * 2)
        M.clear(w, ZBUF, NROWS * PITCH * 2, 0x5A5A5A5A)
        if md["tex"]:
            M.fill(w, TEX_OFF, 32, M.PIX_2D_16, lr(0, 31), tb(0, 31), 0, 0, 32, 32, TEXEL)
        w.drain()

    def draw(w):
        M.trap_state(w, SURF, PITCH, lr(0, PITCH - 1), tb(0, NROWS - 1))
        w.reg(M.SCALE_3D_CNTL, md["cntl"])
        if md["tex"]:
            w.regs_(((M.TEX_SIZE_PITCH, 0x555), (M.TEX_0_OFF + 4 * 5, TEX_OFF)))
        w.regs_(((M.Z_OFF_PITCH, M.off_pitch(ZBUF, PITCH)), (M.Z_CNTL, 0x171)))
        err, inc, dec = p["lead"]
        w.regs_([(M.SRC_HEIGHT1, 0), (M.DST_BRES_ERR, err & 0xFFFFFFFF), (M.DST_BRES_INC, inc),
                 (M.DST_BRES_DEC, dec & 0xFFFFFFFF), (M.DST_CNTL, p["cntl"]), (M.DST_Y_X_ALIAS, yx(p["lead_x"], Y0))]
                + [(getattr(M, n), v) for n, v in values.items()]
                + [(M.DST_CNTL, p["cntl"]), (M.TRAIL_BRES_ERR, 0xFFFFFFFF), (M.TRAIL_BRES_INC, 0),
                   (M.TRAIL_BRES_DEC, 0xFFFFFFFE),
                   (M.DST_BRES_LNTH, M.LOAD_TRAIL | (TRAIL_X << 16) | M.DRAW_TRAP | p["rows"])])
        w.drain()

    t.result("setup", dict(mode=mode, pattern=pattern, zset=zset, rows=p["rows"], lead=list(p["lead"]),
                           lead_x=p["lead_x"], trail_x=TRAIL_X, y=Y0, dst_cntl=p["cntl"], scale_3d_cntl=md["cntl"],
                           z=zs, pitch=PITCH, z_clear=0x5A5A))
    _, stuck = card.run(prep)
    if stuck is not None:
        t.result("prepared", None, stuck=stuck)
        return
    _, stuck = card.run(draw)
    if stuck is None:
        stuck = card.settle()
    after, _ = card.run(lambda w: {n: w.b.read(card.regs + getattr(M, n)) for n in READ})
    t.result("after", {n: r.value for n, r in after.items()}, stuck=stuck)
    for name, base in (("colour", SURF), ("z", ZBUF)):
        data = t.rig.read_block(card.ap + base, NROWS * PITCH * 2, 4)
        t.save(f"{name}.zlib", zlib.compress(data, 6))
        if name == "z":
            px = struct.unpack(f"<{len(data) // 2}H", data)
            t.result("z", {str(y): [v for v in px[y * PITCH:(y + 1) * PITCH]] for y in range(Y0, Y0 + p["rows"])})
