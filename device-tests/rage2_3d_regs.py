"""RAGE II+DVD: what the 3D registers hold, and what a trapezoid leaves in them.

Next RAGE II+DVD round, item 2. Two parts, both log-only (t.result); tools/rage2_3d_regs_report.py RUN
turns a run into tables.

  rage2_3d_readback   one case per 3D register (edges, Z, texture offsets, scaler, SCALE_3D_CNTL, S/T,
                      colour/Z/alpha): every register zeroed, then all ones, 0xAAAAAAAA, 0x55555555 and
                      0 written to the one under test, all of them read back after each write. Done
                      twice, with SCALE_3D_FCN 0 (3D off) and 3 (shading): on the Rage 128 many 3D
                      registers ignore writes while the 3D function is 0. Gives each register's stored
                      bits, how a negative value reads back, and aliases. Nothing can draw (no
                      initiator is written; write mask 0, ROP D).
  rage2_3d_live       small shaded trapezoids with chosen edge terms and interpolator starts and
                      increments; every interpolator and edge register read before the start write and
                      after the trapezoid. What changed, against rows drawn and lead edge steps, is the
                      RAGE II's row stepping without pixel analysis.

86Box's model (master ed0ff7fb6), for comparison: an edge adds INC each row, then steps X (adding DEC)
while its error is > 0, or >= 0 without BRES_SIGN; with a negative DEC it first steps while its starting
error is positive, before the first row, without INC. Each row the interpolators add their Y increment,
then their X increment once per lead edge step. Afterwards DST_Y_X, DST_BRES_ERR, TRAIL_X, TRAIL_BRES_ERR
and the colour, alpha, Z and S/T starts hold where the walk ended. Colours read back as S.8.12 (sign 24,
integer 23:16, fraction 15:4), Z as S.16.12, S/T in three formats; SCALE_PITCH, SCALE_X_INC and
SCALE_Y_INC are S_Y_INC, RED_X_INC and GREEN_X_INC at a second address.

Trapezoids use the Mac OS driver's 3D set-up (SRC_CNTL 0x1024, source sizes 1: without them a trapezoid
never starts on this card), ARGB1555 at 2 MB, pitch 64, the trailing edge vertical at X 40 unless a case
says otherwise. No case is longer than 15 rows, and the exact 45-degree cases 4 rows: the stall seen in
the macrun replay (a 45-degree lead with BRES_SIGN) took 200.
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

SURF, PITCH = 0x200000, 64
ROW0, NROWS = -8, 48
WINDOW = SURF + ROW0 * PITCH * 2
SCRATCH = 0x380000
SCALE_3D_SHADE = M.SCALE_3D_SHADE           # SCALE_3D_FCN 3, as the driver writes it

# ---------------------------------------------------------------- the registers

REG3D = dict(
    [("DST_BRES_ERR", 0x124), ("DST_BRES_INC", 0x128), ("DST_BRES_DEC", 0x12C), ("DST_CNTL", 0x130),
     ("TRAIL_BRES_ERR", 0x138), ("TRAIL_BRES_INC", 0x13C), ("TRAIL_BRES_DEC", 0x140),
     ("Z_OFF_PITCH", 0x148), ("Z_CNTL", 0x14C)]
    + [(f"TEX_{i}_OFF", 0x1C0 + 4 * i) for i in range(11)]
    + [("SCALE_PITCH", 0x1EC), ("SCALE_X_INC", 0x1F0), ("SCALE_Y_INC", 0x1F4), ("SCALE_VACC", 0x1F8),
       ("SCALE_3D_CNTL", 0x1FC)]
    + [(n, 0x340 + 4 * i) for i, n in enumerate(("S_X_INC2", "S_Y_INC2", "S_XY_INC2", "S_XINC_START", "S_Y_INC",
                                                 "S_START", "T_X_INC2", "T_Y_INC2", "T_XY_INC2", "T_XINC_START",
                                                 "T_Y_INC", "T_START", "TEX_SIZE_PITCH"))]
    + [(n, 0x3C0 + 4 * i) for i, n in enumerate(("RED_X_INC", "RED_Y_INC", "RED_START", "GREEN_X_INC",
                                                 "GREEN_Y_INC", "GREEN_START", "BLUE_X_INC", "BLUE_Y_INC",
                                                 "BLUE_START", "Z_X_INC", "Z_Y_INC", "Z_START", "ALPHA_X_INC",
                                                 "ALPHA_Y_INC", "ALPHA_START"))])
SNAP = dict(REG3D, DST_X=M.DST_X, DST_Y=M.DST_Y, DST_BRES_LNTH=M.DST_BRES_LNTH, GUI_STAT=M.GUI_STAT)
PATTERNS = (0xFFFFFFFF, 0xAAAAAAAA, 0x55555555, 0x00000000)
FCN_PASSES = (("fcn0", 0), ("fcn3", SCALE_3D_SHADE))


def setup(t):
    """Engine reset only (no VRAM access): also what the runner reruns after a hang."""
    init = t.boot.get(t.device.name, {}).get("gu_init") if t.device else None
    if init and init["ok"]:
        M.Card(t).engine_reset()


def _harmless(w):
    M.base_state(w)
    w.regs_(((M.DST_OFF_PITCH, M.off_pitch(SCRATCH, PITCH)), (M.DP_PIX_WIDTH, M.PIX_2D_16),
             (M.DP_MIX, 0x00030003), (M.DP_SRC, 0x00000100), (M.DP_WRITE_MASK, 0), (M.GUI_TRAJ_CNTL, 3)))


def _snapshot(card, w):
    w.drain()
    return {n: w.b.read(card.regs + off) for n, off in SNAP.items()}


def _values(snap):
    return {n: r.value for n, r in snap.items()}


@test(requires=M.RAGE2DVD, cases=list(REG3D))
def rage2_3d_readback(t, case):
    """Zero the 3D registers, set SCALE_3D_CNTL for the pass, write each pattern to one register and
    read them all after each write; both passes (SCALE_3D_CNTL itself: one pass, from 0)."""
    card = M.Card(t)
    card.engine_reset()
    reg = REG3D[case]
    passes = (("fcn0", 0),) if reg == M.SCALE_3D_CNTL else FCN_PASSES

    def build(w):
        out = []
        for label, cntl in passes:
            _harmless(w)
            for off in REG3D.values():
                if off != M.SCALE_3D_CNTL:
                    w.reg(off, 0)
            w.reg(M.SCALE_3D_CNTL, cntl)
            out.append((label, "zeroed", None, _snapshot(card, w)))
            for p in PATTERNS:
                w.reg(reg, p)
                out.append((label, f"{p:#010x}", p, _snapshot(card, w)))
        w.reg(M.SCALE_3D_CNTL, 0)
        return out

    snaps, stuck = card.run(build)
    if stuck is not None:
        return
    for label, what, p, snap in snaps:
        t.result(f"{label} after {what}", _values(snap), written=case, value_written=p, scale_3d_cntl_pass=label)


# ---------------------------------------------------------------- live registers after a trapezoid

# Interpolators: distinct values, low 4 bits clear (S.8.12 colours keep 15:4 in 86Box).
INTERP = dict(RED_START=0x00400000, RED_X_INC=0x00010000, RED_Y_INC=0x00002000,
              GREEN_START=0x00500000, GREEN_X_INC=0x00020000, GREEN_Y_INC=0x00004000,
              BLUE_START=0x00600000, BLUE_X_INC=0x00030000, BLUE_Y_INC=0x00006000,
              ALPHA_START=0x00700000, ALPHA_X_INC=0x00008000, ALPHA_Y_INC=0x00001000,
              Z_START=0x01000000, Z_X_INC=0x00010000, Z_Y_INC=0x00100000,
              S_START=0x00100000, S_XINC_START=0x00010000, S_Y_INC=0x00020000,
              S_X_INC2=0x00000100, S_Y_INC2=0x00000200, S_XY_INC2=0x00000300,
              T_START=0x00200000, T_XINC_START=0x00030000, T_Y_INC=0x00040000,
              T_X_INC2=0x00000400, T_Y_INC2=0x00000500, T_XY_INC2=0x00000600)

LEAD_X, TRAIL_X, Y0 = 8, 40, 4
VERT = (-1, 0, -2)                          # (ERR, INC, DEC): never steps
HALF = (-3, 2, -4)                          # one X step every second row
TWO = (-1, 4, -2)                           # two X steps a row
TIE = (0, 2, -2)                            # 45 degrees, error exactly 0 after each step
BASE_CNTL = M.DST_X_DIR | M.DST_Y_DIR | M.DST_LAST_PEL | M.TRAIL_X_DIR | M.TRAP_FILL_DIR


def _case(rows, lead=VERT, trail=VERT, lead_x=LEAD_X, trail_x=TRAIL_X, y=Y0, cntl=BASE_CNTL, **interp):
    return dict(rows=rows, lead=lead, trail=trail, lead_x=lead_x, trail_x=trail_x, y=y, cntl=cntl,
                interp=dict(INTERP, **interp))


LIVE = {
    "vert_1": _case(1), "vert_3": _case(3),
    "half_1": _case(1, HALF), "half_2": _case(2, HALF), "half_3": _case(3, HALF), "half_7": _case(7, HALF),
    "half_15": _case(15, HALF),
    "two_1": _case(1, TWO), "two_3": _case(3, TWO),
    "tie_sign_4": _case(4, TIE, cntl=BASE_CNTL | M.DST_BRES_SIGN | M.TRAIL_BRES_SIGN),
    "tie_nosign_4": _case(4, TIE),
    "tie_sign_1": _case(1, TIE, cntl=BASE_CNTL | M.DST_BRES_SIGN | M.TRAIL_BRES_SIGN),
    "tie_nosign_1": _case(1, TIE),
    "left_3": _case(3, HALF, lead_x=30, cntl=BASE_CNTL & ~M.DST_X_DIR),
    "up_3": _case(3, HALF, y=20, cntl=BASE_CNTL & ~M.DST_Y_DIR),
    "init_pos_1": _case(1, (3, 0, -2)),     # 86Box: two X steps before the first row
    "init_pos_3": _case(3, (3, 0, -2)),
    "trail_half_3": _case(3, trail=HALF),
    "colour_overflow_3": _case(3, RED_START=0x00FF0000, RED_Y_INC=0x00100000, GREEN_START=0x00F00000,
                               GREEN_Y_INC=0x00080000),
    "colour_negative_3": _case(3, RED_START=0x00040000, RED_Y_INC=0x01FF0000, GREEN_Y_INC=0x01FFF000),
    "z_overflow_3": _case(3, Z_START=0x0FFFF000, Z_Y_INC=0x00100000),
    "low_bits_3": _case(3, HALF, RED_START=0x0040000F, RED_Y_INC=0x0000000F, RED_X_INC=0x00010007,
                        Z_START=0x01000007, Z_Y_INC=0x00000005),
}
LIVE_READ = [n for n in REG3D if n not in ("Z_OFF_PITCH", "Z_CNTL", "SCALE_PITCH", "SCALE_X_INC", "SCALE_Y_INC",
                                           "SCALE_VACC", "TEX_SIZE_PITCH") and not n.startswith("TEX_")]


@test(requires=M.RAGE2DVD, cases=list(LIVE))
def rage2_3d_live(t, case):
    """One trapezoid: everything but DST_BRES_LNTH written, registers read, DST_BRES_LNTH written,
    idle, registers read again; the window read back."""
    c = LIVE[case]
    card = M.Card(t)
    card.engine_reset()
    regs = {n: SNAP[n] for n in LIVE_READ + ["DST_X", "DST_Y", "DST_BRES_LNTH", "GUI_STAT"]}

    def prep(w):
        M.base_state(w)
        M.clear(w, WINDOW, NROWS * PITCH * 2)
        w.drain()

    def arm(w):
        M.trap_state(w, SURF, PITCH, lr(0, 63), tb(0, 47))
        lead_err, lead_inc, lead_dec = c["lead"]
        trail_err, trail_inc, trail_dec = c["trail"]
        w.regs_([(M.SRC_HEIGHT1, 0), (M.DST_BRES_ERR, lead_err), (M.DST_BRES_INC, lead_inc),
                 (M.DST_BRES_DEC, lead_dec), (M.DST_CNTL, c["cntl"]), (M.DST_Y_X_ALIAS, yx(c["lead_x"], c["y"]))]
                + [(REG3D[n], v) for n, v in c["interp"].items()]
                + [(M.DST_CNTL, c["cntl"]), (M.TRAIL_BRES_ERR, trail_err), (M.TRAIL_BRES_INC, trail_inc),
                   (M.TRAIL_BRES_DEC, trail_dec)])
        w.drain()
        return {n: w.b.read(card.regs + off) for n, off in regs.items()}

    def start(w):
        w.reg(M.DST_BRES_LNTH, M.LOAD_TRAIL | ((c["trail_x"] & 0x7FFF) << 16) | M.DRAW_TRAP | c["rows"])
        return w.b.read(card.regs + M.GUI_STAT)

    t.result("setup", {k: (list(v) if isinstance(v, tuple) else v) for k, v in c.items()})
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
    after, _ = card.run(lambda w: {n: w.b.read(card.regs + off) for n, off in regs.items()})
    t.result("after", {n: r.value for n, r in after.items()}, stuck=stuck)
    data = t.rig.read_block(card.ap + WINDOW, NROWS * PITCH * 2, 4)
    runs, count, values = M.runs16(data, PITCH, ROW0)
    t.result("drawn", {"pixels": count, "bbox": M.bbox(runs), "runs": runs[:64], "values": values})
    t.save("window.zlib", zlib.compress(data, 6))
