"""mach64 GT-B (RAGE II+DVD, RAGE IIC): what the error diffusion carry survives, and what moves it.

SCALE_DITHER clear ("error diffusion", the Mac driver's mode) quantizes with a carry per channel: with M
the scaled component (rage2_dither.py), s = M + carry, level = s >> 4, carry = s & 15. rage2_dither.py
concluded that the carry restarts at 0 on every span, but its flat spans were 32 and 64 pixels wide, and
a multiple of 16 equal pixels always brings the carry back to where it was: it couldn't tell. The macrun
triangles on the card can (tools/macrun_diffusion.py): the carry is never reset between spans, trapezoids
or triangles, and pixels cut by the scissor or failing the Z test advance it like drawn ones. These cases
check that with drawings of known size, and ask what macrun's streams can't show.

  rage2_carry_step     one thing done between two readings of the carry. A 3-pixel seed leaves it at a
                       different value in each channel; a probe span reads it: at v = 0x11, M & 15 is 1, so
                       every pixel adds 1 and the first brighter pixel gives the carry the span started
                       with (64 pixels: the probe leaves the carry as it was). In between: nothing, an
                       engine reset, 2D fills, register writes, DITHER_INIT, draws in the other dither
                       modes and formats, and draws whose pixels are cut or killed in every way: scissor,
                       Z, write mask, alpha mask, colour compare, crossed and empty rows, blending
  rage2_carry_draw     whole drawings, every pixel to be explained by the rule: widths that aren't a
                       multiple of 16, two trapezoids, fractional colour gradients in X and Y, sloped edges,
                       right to left, ARGB1555 and RGB565, DITHER_INIT set
  rage2_carry_narrow   spans of 1 to 16 pixels down 400 rows, flat and steep colours, Z off and on, drawn
                       three times: macrun's slivers lose the rule now and then, at rows that change from run
                       to run (one shift, then the rule goes on). Is it the narrow spans? (Not by themselves:
                       no slip in run 20261221-094135, on either card.)

Log-only; tools/rage2_dither_carry_report.py RUN explains the pixels. 16 bpp surfaces at 2 MB, Z at 2.5 MB,
textures at 3 MB.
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

SURF, ZBUF, TEX = 0x200000, 0x280000, 0x300000
FMT = {"555": 3, "565": 4}
DITHER_EN, SCALE_DITHER, DITHER_INIT = 0x4, 0x2, 0x8
MODES = {"diffuse": DITHER_EN, "ordered": DITHER_EN | SCALE_DITHER, "off": 0}
SHADE = M.SCALE_3D_SHADE & ~0x003F180E      # fcn 3 as the driver sets it, dither and blend fields clear
# fcn 2, as rage2_tex.py: PIX_EXPAND, NEAREST_TEX_VIS, mip maps off (bit 24), replace, point sampling
TEXTURE = 0x01000281
TEX_AMASK_AEN, TEX_MAP_AEN = 1 << 28, 1 << 30
BLEND_ONE_ONE = (1 << 11) | (1 << 16) | (1 << 19)
CLR_CMP_CLR, CLR_CMP_MASK = 0x300, 0x304
CMP_TEXEL_EQUAL = 0x02000005                # the driver's chroma key: discard texels equal to CLR_CMP_CLR

PROBE_V = 0x11
SEED = dict(op="draw", x=0, trail=3, y=0, rows=1, rgb=[0x110000, 0x120000, 0x130000])
# The background blended draws add black to: levels whose expansion has M & 15 = 15, 1, 1
BG_LEVELS = (10, 20, 17)


def setup(t):
    """Engine reset only (no VRAM access): also what the runner reruns after a hang."""
    init = t.boot.get(t.device.name, {}).get("gu_init") if t.device else None
    if init and init["ok"]:
        M.Card(t).engine_reset()


# ---------------------------------------------------------------- drawing

def _state(w, pitch, rows, d):
    """Everything a draw needs but its edges and colours. d: see _draw."""
    sc = d.get("scissor") or [0, pitch - 1, 0, rows - 1]
    M.trap_state(w, SURF, pitch, lr(sc[0], sc[1]), tb(sc[2], sc[3]))
    cntl = MODES[d.get("mode", "diffuse")] | (DITHER_INIT if d.get("init") else 0)
    pix = (M.PIX_3D_DRIVER & ~0xF) | FMT[d.get("fmt", "555")]
    tex = d.get("tex")
    if tex:
        cntl |= TEXTURE | (TEX_MAP_AEN | TEX_AMASK_AEN if tex.get("amask") else 0)
        pix = (pix & 0x0FFFFFFF) | (3 << 28)
    else:
        cntl |= SHADE
    if d.get("blend"):
        cntl |= BLEND_ONE_ONE
    w.regs_(((M.DP_PIX_WIDTH, pix), (M.DP_WRITE_MASK, d.get("write_mask", 0xFFFFFFFF)),
             (M.SCALE_3D_CNTL, cntl)))
    if tex:
        w.regs_(((M.TEX_SIZE_PITCH, 0x333), (M.TEX_0_OFF + 12, TEX)))
        if tex.get("key") is not None:
            w.regs_(((CLR_CMP_CLR, tex["key"]), (CLR_CMP_MASK, 0xFFFFFF), (M.CLR_CMP_CNTL, CMP_TEXEL_EQUAL)))
    if d.get("z"):
        w.regs_(((M.Z_OFF_PITCH, M.off_pitch(ZBUF, pitch)), (M.Z_CNTL, d["z"])))


def _draw(w, pitch, rows, d):
    """One trapezoid. d: x (the lead's first pixel), trail (exclusive), y, rows, rgb / x_inc / y_inc (16.16
    register values; x_inc is per pixel in the fill direction), rtl, slope ([inc, dec]: both edges step
    right by one whenever the error, from -1, passes 0); mode, init, fmt, scissor, z (Z_CNTL), z_start /
    z_x_inc / z_y_inc, write_mask, blend, tex: see _state."""
    _state(w, pitch, rows, d)
    rtl = d.get("rtl", False)
    x_inc, y_inc = d.get("x_inc", [0, 0, 0]), d.get("y_inc", [0, 0, 0])
    inc, dec = d.get("slope", [0, -2])
    cntl = (M.DST_Y_DIR | M.DST_LAST_PEL | M.DST_BRES_SIGN | M.TRAIL_BRES_SIGN | M.TRAIL_X_DIR
            | (0 if rtl else M.DST_X_DIR | M.TRAP_FILL_DIR))
    assert not (rtl and "slope" in d)       # the lead would step left
    w.regs_(((M.SRC_HEIGHT1, 0), (M.DST_BRES_ERR, 0xFFFFFFFF), (M.DST_BRES_INC, inc),
             (M.DST_BRES_DEC, dec & 0xFFFFFFFF), (M.DST_CNTL, cntl), (M.DST_Y_X_ALIAS, yx(d["x"], d["y"]))))
    regs = ((M.RED_START, M.RED_X_INC, M.RED_Y_INC), (M.GREEN_START, M.GREEN_X_INC, M.GREEN_Y_INC),
            (M.BLUE_START, M.BLUE_X_INC, M.BLUE_Y_INC))
    for k, (start, xi, yi) in enumerate(regs):
        w.regs_(((start, d["rgb"][k] & 0xFFFFFFFF), (xi, x_inc[k] & 0xFFFFFFFF), (yi, y_inc[k] & 0xFFFFFFFF)))
    w.regs_(((M.ALPHA_START, 0xFF0000), (M.ALPHA_X_INC, 0), (M.ALPHA_Y_INC, 0),
             (M.Z_START, d.get("z_start", 0)), (M.Z_X_INC, d.get("z_x_inc", 0) & 0xFFFFFFFF),
             (M.Z_Y_INC, d.get("z_y_inc", 0) & 0xFFFFFFFF)))
    if d.get("tex"):
        # one texel a pixel across the 8 x 8 map, from the lead's texel centre; every row the same texels
        texel = 1 << 23
        w.regs_(((M.S_X_INC2, 0), (M.S_Y_INC2, 0), (M.S_XY_INC2, 0), (M.S_XINC_START, texel), (M.S_Y_INC, 0),
                 (M.S_START, texel // 2), (M.T_X_INC2, 0), (M.T_Y_INC2, 0), (M.T_XY_INC2, 0), (M.T_XINC_START, 0),
                 (M.T_Y_INC, 0), (M.T_START, texel // 2)))
    w.regs_(((M.DST_CNTL, cntl), (M.TRAIL_BRES_ERR, 0xFFFFFFFF), (M.TRAIL_BRES_INC, inc),
             (M.TRAIL_BRES_DEC, dec & 0xFFFFFFFF),
             (M.DST_BRES_LNTH, M.LOAD_TRAIL | ((d["trail"] & 0x7FFF) << 16) | M.DRAW_TRAP | d["rows"])))


def _probe(fmt, y):
    return dict(op="probe", x=0, trail=64, y=y, rows=1, rgb=[PROBE_V << 16] * 3, fmt=fmt)


def _step(w, pitch, rows, s):
    """One step of a rage2_carry_step case (all but "engine_reset")."""
    op = s["op"]
    if op in ("draw", "probe"):
        _draw(w, pitch, rows, s)
    elif op == "idle":
        w.drain()
    elif op == "fill2d":
        M.fill(w, SURF, pitch, M.PIX_2D_16, lr(0, pitch - 1), tb(0, rows - 1), 40, s["y"], 7, 5, 0x1234)
    elif op == "3d_off":
        w.drain()
        w.reg(M.SCALE_3D_CNTL, 0)
        w.drain()
    elif op == "init_pulse":                # DITHER_INIT written set, then clear, with nothing drawn
        w.drain()
        w.reg(M.SCALE_3D_CNTL, SHADE | DITHER_EN | DITHER_INIT)
        w.drain()
        w.reg(M.SCALE_3D_CNTL, SHADE | DITHER_EN)
    else:
        raise ValueError(op)


# ---------------------------------------------------------------- one thing between two probes

def _act(**kw):
    """The draw a case puts between its probes: 7 x 5 pixels at (8, 4) in the seed's colours."""
    d = dict(op="draw", x=8, trail=15, y=4, rows=5, rgb=SEED["rgb"])
    d.update(kw)
    return d


def _texels(kind):
    """An 8 x 8 ARGB1555 texture, every row alike. Kept and killed texels have
    different colours, so that they would add different amounts; "amask": alpha 0 on texels 1, 2 and 5; "key": those hold the key colour."""
    out = []
    for u in range(8):
        r, g, b = 17 + u % 3, 20, 10
        alpha = 1
        if u in (1, 2, 5):
            if kind == "amask":
                alpha = 0
            elif kind == "key":
                r, g, b = 10, 17, 20
        out.append((alpha << 15) | (r << 10) | (g << 5) | b)
    return out


def _expand(c1555):
    e = [((c1555 >> s) & 31) for s in (10, 5, 0)]
    e = [(v << 3) | (v >> 2) for v in e]
    return (e[0] << 16) | (e[1] << 8) | e[2]


TEXELS = {k: _texels(k) for k in ("plain", "amask", "key")}
KEY = _expand(TEXELS["key"][1])
Z_NEVER, Z_LESS = 0x001, 0x011              # test on, no writes; the buffer's columns < 11 hold 0xFFFF, the rest 0

STEPS = {
    "nothing": [],
    "idle": [dict(op="idle")],
    "engine_reset": [dict(op="engine_reset")],
    "fill2d": [dict(op="fill2d", y=4)],
    "3d_off": [dict(op="3d_off")],
    "init_pulse": [dict(op="init_pulse")],
    "draw": [_act()],
    "draw_rtl": [_act(x=14, trail=7, rtl=True)],
    "draw_init": [_act(init=True)],
    "draw_two": [_act(rows=2), _act(y=6, rows=3)],
    "ordered": [_act(mode="ordered")],
    "dither_off": [_act(mode="off")],
    "draw_565": [_act(fmt="565")],
    "scissor_right": [_act(scissor=[0, 10, 0, 11])],
    "scissor_left": [_act(scissor=[12, 63, 0, 11])],
    "scissor_top": [_act(scissor=[0, 63, 7, 11])],
    "scissor_bottom": [_act(scissor=[0, 63, 0, 5])],
    "scissor_all": [_act(scissor=[40, 63, 0, 11])],
    "off_left": [_act(x=-7, trail=0)],
    "off_top": [_act(y=-5)],
    "z_never": [_act(z=Z_NEVER, z_start=0x8000000)],
    "z_part": [_act(z=Z_LESS, z_start=0x8000000)],
    "write_mask_0": [_act(write_mask=0)],
    "empty": [_act(trail=8)],
    "crossed": [_act(x=10, trail=3, rows=1, scissor=[0, 61, 4, 4])],
    "texture": [_act(tex=dict(kind="plain", texels=TEXELS["plain"]))],
    "texture_amask": [_act(tex=dict(kind="amask", texels=TEXELS["amask"], amask=True))],
    "texture_key": [_act(tex=dict(kind="key", texels=TEXELS["key"], key=KEY))],
    "blend": [_act(rgb=[0, 0, 0], blend=True)],
    "blend_scissor": [_act(rgb=[0, 0, 0], blend=True, scissor=[0, 10, 0, 11])],
    "blend_z": [_act(rgb=[0, 0, 0], blend=True, z=Z_LESS, z_start=0x8000000)],
}
# Run 20261221-094135: after a draw in ordered mode the carry was 13 in every channel, the rank table's entry
# for the draw's last pixel (14, 8); with dither off it had grown by 2v a pixel. These end at other entries (15,
# 4, 0; for ordered_scissor 13 if the last pixel counts drawn or not, 7 if only drawn ones do) and use other
# colours. Run 20261221-094559: the rank it is, drawn or not; with dither off 2v + (v >> 7), not 2v.
OTHER = [0x3C0000, 0xA70000, 0xEE0000]
STEPS.update({
    "ordered_to_12_8": [_act(mode="ordered", trail=13)],
    "ordered_to_11_6": [_act(mode="ordered", trail=12, rows=3)],
    "ordered_to_14_7": [_act(mode="ordered", rows=4)],
    "ordered_rtl": [_act(mode="ordered", x=14, trail=7, rtl=True)],
    "ordered_scissor": [_act(mode="ordered", scissor=[0, 9, 0, 11])],
    "ordered_init": [_act(mode="ordered", init=True)],
    "off_other": [_act(mode="off", rgb=OTHER)],
    "off_scissor": [_act(mode="off", rgb=OTHER, scissor=[0, 10, 0, 11])],
    "off_init": [_act(mode="off", rgb=OTHER, init=True)],
    "draw_other": [_act(rgb=OTHER)],
    "init_scissor": [_act(init=True, scissor=[0, 63, 0, 5])],
})
STEP_CASES = list(STEPS) + [f"565:{c}" for c in ("nothing", "draw", "engine_reset", "ordered_to_12_8", "off_other", "draw_init")]


@test(requires=M.RAGE2, cases=STEP_CASES)
def rage2_carry_step(t, case):
    """Seed (row 0), probe (row 1), the case's steps (rows 4 to 8), probe (row 10); 64 x 12 surface."""
    fmt, _, name = case.rpartition(":")
    fmt = fmt or "555"
    pitch, rows = 64, 12
    actions = [dict(s, fmt=s.get("fmt", fmt)) if s["op"] == "draw" else s for s in STEPS[name]]
    steps = [dict(SEED, fmt=fmt), _probe(fmt, 1)] + actions + [_probe(fmt, 10)]
    t.result("setup", dict(pitch=pitch, rows=rows, format=fmt, steps=steps, background=list(BG_LEVELS)))
    card = M.Card(t)
    card.engine_reset()
    texels = next((s["tex"]["texels"] for s in steps if s.get("tex")), None)
    bg = (BG_LEVELS[0] << 10) | (BG_LEVELS[1] << 5) | BG_LEVELS[2]

    def prep(w):
        M.base_state(w)
        full = lr(0, pitch - 1), tb(0, rows - 1)
        M.clear(w, SURF, pitch * rows * 2)
        M.fill(w, SURF, pitch, M.PIX_2D_16, *full, 0, 4, pitch, 5, bg)
        M.fill(w, ZBUF, pitch, M.PIX_2D_16, *full, 0, 0, pitch, rows, 0)
        M.fill(w, ZBUF, pitch, M.PIX_2D_16, *full, 0, 0, 11, rows, 0xFFFF)
        w.drain()
        if texels:
            w.b.write_block(card.ap + TEX, struct.pack("<64H", *(texels * 8)), 4)

    _, stuck = card.run(prep)
    if stuck is not None:
        return
    # an engine reset can't go in a batch: run the steps before and after it apart
    groups, resets = [[]], 0
    for s in steps:
        if s["op"] == "engine_reset":
            groups.append([])
            resets += 1
        else:
            groups[-1].append(s)
    for i, group in enumerate(groups):
        if i:
            card.engine_reset()
        _, stuck = card.run(lambda w, g=group: ([_step(w, pitch, rows, s) for s in g], w.drain()))
        if stuck is not None:
            t.result("done", None, stuck=stuck)
            return
    t.result("done", None, stuck=None)
    t.save("surface.zlib", zlib.compress(t.rig.read_block(card.ap + SURF, pitch * rows * 2, 4), 6))


# ---------------------------------------------------------------- whole drawings

FLAT = [0x110000, 0x120000, 0x130000]
RAMP = dict(rgb=[0x33A5C0, 0x7F1230, 0xC8F4E0], x_inc=[0x01CCC0, -0x01A2B0, 0x003F10], y_inc=[-0x00B350, 0x021430, 0x005A90])
FLAT_ROWS = dict(x=5, trail=42, y=0, rows=24)
DRAWINGS = {
    "flat_37": [dict(FLAT_ROWS, rgb=FLAT)],
    "flat_37_init": [dict(FLAT_ROWS, rgb=FLAT, init=True)],
    "flat_two_traps": [dict(FLAT_ROWS, rows=9, rgb=FLAT), dict(FLAT_ROWS, y=9, rows=15, rgb=FLAT)],
    "flat_two_traps_init": [dict(FLAT_ROWS, rows=9, rgb=FLAT, init=True), dict(FLAT_ROWS, y=9, rows=15, rgb=FLAT, init=True)],
    "ramp": [dict(FLAT_ROWS, **RAMP)],
    "ramp_init": [dict(FLAT_ROWS, init=True, **RAMP)],
    "ramp_rtl": [dict(FLAT_ROWS, x=41, trail=4, rtl=True, **RAMP)],
    "ramp_slope": [dict(FLAT_ROWS, slope=[3, -4], **RAMP)],
    "ramp_slow": [dict(FLAT_ROWS, rgb=RAMP["rgb"], x_inc=[0x1230, -0x0FF0, 0x0810], y_inc=[0x0450, 0x0110, -0x0770])],
}
DRAW_CASES = [f"{f}:{n}" for f in ("555", "565") for n in DRAWINGS]


@test(requires=M.RAGE2, cases=DRAW_CASES)
def rage2_carry_draw(t, case):
    """Trapezoids 37 pixels wide on a 64 x 24 surface, straight after an engine reset."""
    fmt, name = case.split(":")
    _drawing(t, 64, 24, [dict(d, op="draw", fmt=fmt) for d in DRAWINGS[name]], 1)


def _drawing(t, pitch, rows, draws, times):
    t.result("setup", dict(pitch=pitch, rows=rows, format=draws[0]["fmt"], steps=draws, times=times))
    card = M.Card(t)
    for n in range(times):
        card.engine_reset()

        def build(w):
            M.base_state(w)
            M.clear(w, SURF, pitch * rows * 2)
            M.clear(w, ZBUF, pitch * rows * 2, 0xFFFFFFFF)
            w.drain()
            for d in draws:
                _draw(w, pitch, rows, d)
            w.drain()

        _, stuck = card.run(build)
        t.result(f"done {n}", None, stuck=stuck)
        if stuck is None:
            t.save(f"surface{n}.zlib", zlib.compress(t.rig.read_block(card.ap + SURF, pitch * rows * 2, 4), 6))


# ---------------------------------------------------------------- narrow spans

NARROW_ROWS, NARROW_PITCH = 400, 320
STEEP = [0x050CA0, -0x28A130, 0x16EAD0]     # about 5, -41 and 23 a pixel, as in the macrun sliver that slips most;
                                            # wider spans get less, so that no colour leaves 0..255
Z_STEEP = 0x41849A7                         # that sliver's Z_X_INC: 16,773 a pixel
Z_ALWAYS = 0x171                            # test on (always passes), Z written


def _narrow(width, steep, z):
    # M & 15 of the flat colours is 1, 3 and 11: odd, so that a jump of any size shows
    d = dict(op="draw", fmt="555", x=1, trail=1 + width, y=0, rows=NARROW_ROWS, slope=[3, -4], rgb=[0xA54560, 0x851230, 0xC3F4E0])
    if steep:
        # the edges step 0.75 pixels a row; Y increments undo that, so the lead's colour stays about where it was
        x_inc = [int(v * min(1, 2.5 / width)) & ~15 for v in STEEP]
        d.update(x_inc=x_inc, y_inc=[-(3 * v) // 4 & ~15 for v in x_inc])
    if z:
        zx = Z_STEEP if steep else 0
        d.update(z=Z_ALWAYS, z_start=0x4000000, z_x_inc=zx, z_y_inc=-(3 * zx) // 4)
    return d


NARROW = {f"w{w}_{'steep' if s else 'flat'}_{'z' if z else 'noz'}": (w, s, z)
          for w in (1, 2, 3, 5, 8, 16) for s in (False, True) for z in (False, True)}


@test(requires=M.RAGE2, cases=list(NARROW))
def rage2_carry_narrow(t, case):
    """A sliver 1 to 16 pixels wide leaning right at 0.75 pixels a row, 400 rows on a 320-wide surface, three
    times over, each after an engine reset and a clear."""
    _drawing(t, NARROW_PITCH, NARROW_ROWS, [_narrow(*NARROW[case])], 3)
