"""mach64 GT-B (RAGE II+DVD, RAGE IIC): TEX_BLEND_FCN 1 and 3, the two that go between mip levels, on real textures.

The Mac OS driver answers a trilinear filter with TEX_BLEND_FCN 3 and one pass (SCALE_3D_CNTL 0x5E290285). The one macrun case
that asks for it (mipsweep/int104=2703) never minifies, so it can't show what that draws. What rage2_tex.py measured of the
two functions was on flat levels: which level, and the weight between two. Open: whether each filters inside a level, what
the alpha mask and the blender get while TEX_BLEND_FCN 3 puts its weight in the texel's alpha, and whether all this holds for
steps that change along the span. Along the way: maps that aren't square, and CL8, minified and filtered.

A 64 x 64 chain of noise, each level its own, on an ARGB8888 surface without dithering: the engine's 8-bit result. S and T
move at an angle, twelve bands from a step of 0.55 texels a pixel to 100 (past the last level).

  rage2_trilinear_levels   the four functions, with BILINEAR_TEX_EN clear and set
  rage2_trilinear_ramp     the step growing along the span: by X_INC2, by XY_INC2, and by XY_INC2 with the span running
                           against the direction the increments count in
  rage2_trilinear_alpha    who gets the texel's alpha and who the weight: mask, blender, fog, the light functions
  rage2_trilinear_shape    64 x 16 and 16 x 64, with known noise past the maps
  rage2_trilinear_cl8      a palette of (i, 255 - i, i XOR 0x5A) loaded through the DAC, DAC_CNTL bit 11 set while drawing
  rage2_trilinear_driver   the driver's own values: ARGB1555, error diffusion, the alpha mask on, opaque and transparent;
                           and whether an unwritten magnified pixel (FCN 2 without BILINEAR_TEX_EN) moves the dither carry

Log-only. Every case saves the register writes of its drawing and the maps; tools/rage2_trilinear_report.py RUN draws the
same with tools/rage2_render.c and compares. Run 20261221-150805 settled most of what the suite asked (see the report); the
fill, the ARGB4444 mask, unwritten_carry and the three last shape cases came after it, and runs 20261221-152149 and -155358
settled them: every case exact on both cards, but for the RAGE II+DVD's flaky bilinear fetches (rage2_vram_weak.py).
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

SURF, TEX, WIDTH = 0x200000, 0x300000, 256
BAND = 12
STEPS = (0.55, 1.03, 1.2, 1.45, 1.8, 2.3, 3.3, 5.6, 11, 23, 47, 100)       # level-0 texels a pixel
TEXEL_CODES = {"555": 3, "8888": 6, "cl8": 2, "4444": 15}
TEXEL_BYTES = {"555": 2, "8888": 4, "cl8": 1, "4444": 2}
# Past a map's short side the card reads far beyond the level (rage2_render.c, texel()): non-square cases fill this much
# from TEX with noise of this seed first, so that what they read there is known
FILL, FILL_SEED = 320 << 10, 11
# fcn 2, PIX_EXPAND, NEAREST_TEX_VIS, mip maps on; dither, blend, light and filter clear
TEXTURE = 0x00000281
BILINEAR, MASK, MAP_AEN = 1 << 25, 1 << 28, 1 << 30
DIFFUSE = 1 << 2                                # DITHER_EN, error diffusion
SHOW_ALPHA = 1 << 11 | 4 << 16                  # blend SRCALPHA / ZERO: a white pixel becomes the alpha
FOG = 2 << 11 | 4 << 16 | 5 << 19               # SRCALPHA / INVSRCALPHA with DP_FRGD_CLR
FOG_COLOUR = 0xFF4C99E6
BACKGROUND = {"8888": 0x00405060, "555": 0x3DEF3DEF}         # what the surface is filled with, 32 bits at a time
DAC_W_INDEX, DAC_DATA, DAC_R_INDEX, DAC_CNTL = 0xC0, 0xC1, 0xC3, 0xC4
DAC_8BIT, DAC_CL8_INDEX = 0x100, 0x800
PALETTE = [v for i in range(256) for v in (i, 255 - i, i ^ 0x5A)]
ST = [f"{c}_{r}" for c in "ST" for r in ("X_INC2", "Y_INC2", "XY_INC2", "XINC_START", "Y_INC", "START")]


def fcn(n):
    return n << 26


def light(n):
    return n << 22


LEVELS = {f"fcn{n}{'_bilinear' if b else ''}": dict(cntl=fcn(n) | (BILINEAR if b else 0)) for n in range(4) for b in (False, True)}
RAMP = {f"{name}_{ramp}": dict(cntl=cntl, ramp=ramp, texel=texel)
        for name, cntl, texel in (("fcn1", fcn(1), "noise"), ("fcn2", fcn(2), "noise"), ("fcn3", fcn(3) | BILINEAR, "noise"),
                                  ("weight", fcn(3) | SHOW_ALPHA, "white"))
        for ramp in ("x", "xy", "xy_back")}
WEIGHT = fcn(3) | BILINEAR
ALPHA = {
    "weight": dict(cntl=WEIGHT | SHOW_ALPHA, texel="white"),
    "weight_map_aen": dict(cntl=WEIGHT | SHOW_ALPHA | MAP_AEN, texel="white"),
    "weight_mask": dict(cntl=WEIGHT | SHOW_ALPHA | MAP_AEN | MASK, texel="white"),
    "mask": dict(cntl=WEIGHT | MAP_AEN | MASK),
    "fog": dict(cntl=WEIGHT | FOG),
    "fog_map_aen": dict(cntl=WEIGHT | FOG | MAP_AEN),
    "modulate_alpha": dict(cntl=WEIGHT | light(1) | SHOW_ALPHA | MAP_AEN, texel="white"),
    "decal": dict(cntl=WEIGHT | light(2)),
    "decal_map_aen": dict(cntl=WEIGHT | light(2) | MAP_AEN),
    "decal_alpha": dict(cntl=WEIGHT | light(2) | SHOW_ALPHA | MAP_AEN, texel="white"),
    "function3": dict(cntl=WEIGHT | light(3)),
    "function3_map_aen": dict(cntl=WEIGHT | light(3) | MAP_AEN),
    "fcn1_alpha": dict(cntl=fcn(1) | SHOW_ALPHA | MAP_AEN, texel="white"),
    "fcn1_mask": dict(cntl=fcn(1) | MAP_AEN | MASK),
    "mask_4444": dict(cntl=WEIGHT | MAP_AEN | MASK, fmt="4444"),     # which bit of a 4-bit alpha the mask reads
}
SHAPE = {f"{w}x{h}_fcn{n}": dict(cntl=fcn(n) | (BILINEAR if n > 1 else 0), size=(w, h), fill=True)
         for w, h in ((64, 16), (16, 64)) for n in range(4)}
# The row pitch of a level one past the short side (16 x 64: 1664 texels, run 20261221-152149): with another height, another
# width, and 2-byte texels
SHAPE.update({"16x128_fcn0": dict(cntl=0, size=(16, 128), fill=True), "8x64_fcn0": dict(cntl=0, size=(8, 64), fill=True),
              "16x64_fcn0_555": dict(cntl=0, size=(16, 64), fill=True, fmt="555")})
CL8 = {f"fcn{n}": dict(cntl=fcn(n) | (BILINEAR if n > 1 else 0), fmt="cl8") for n in range(4)}
DRIVER = {"opaque": dict(raw_cntl=0x5E290285, fmt="555", dst="555"), "transparent": dict(raw_cntl=0x5E290A85, fmt="555", dst="555"),
          "bilinear": dict(raw_cntl=0x5A290285, fmt="555", dst="555"),
          # magnified with FCN 2 and no BILINEAR_TEX_EN: nothing is written. Does the dither carry still move?
          "unwritten_carry": dict(cntl=fcn(2) | DIFFUSE, fmt="555", dst="555")}


def setup(t):
    """Engine reset only (no VRAM access): also what the runner reruns after a hang."""
    init = t.boot.get(t.device.name, {}).get("gu_init") if t.device else None
    if init and init["ok"]:
        M.Card(t).engine_reset()


def chain(width, height, fmt, texel):
    """The levels, largest first, one after the other from TEX on: (bytes, {k: VRAM offset}), k the log2 of a level's larger
    side. Noise is the same on every run; white has noise in the alpha only."""
    rng, data, offsets = random.Random(7), b"", {}
    n = TEXEL_BYTES[fmt]
    for level in range(max(width, height).bit_length()):
        w, h = max(1, width >> level), max(1, height >> level)
        offsets[max(w, h).bit_length() - 1] = TEX + len(data)
        for _ in range(w * h):
            v = rng.getrandbits(8 * n)
            if texel == "white":
                v |= 0xFFFFFF if n == 4 else 0x0FFF if fmt == "4444" else 0x7FFF
            data += v.to_bytes(n, "little")
        data += bytes(-len(data) % 64)
    return data, offsets


def fill():
    return random.Random(FILL_SEED).randbytes(FILL)


def bands(size, ramp):
    """[(first row, rows, S/T registers, back)]: the trapezoids of a case."""
    texel = (1 << 26) / size
    whole = lambda **v: {k: int(x * texel) & 0xFFFFFFFF for k, x in v.items()}      # noqa: E731
    if ramp is None:
        return [(i * BAND, BAND, whole(S_START=3.3 + i, T_START=5.7 + 2 * i, S_XINC_START=s, T_XINC_START=-0.371 * s,
                                       S_Y_INC=0.413 * s, T_Y_INC=0.829 * s), False) for i, s in enumerate(STEPS)]
    start = dict(S_START=3.3, T_START=5.7, S_Y_INC2=0.0011, T_Y_INC2=-0.0017)
    if ramp == "x":
        return [(0, 32, whole(S_XINC_START=0.8, S_X_INC2=0.0751, S_XY_INC2=0.0013, S_Y_INC=0.31, T_XINC_START=0.27,
                              T_X_INC2=0.0113, T_XY_INC2=-0.0007, T_Y_INC=0.62, **start), False)]
    return [(0, 32, whole(S_XINC_START=0.21, S_X_INC2=0.0003, S_XY_INC2=0.0013, S_Y_INC=0.31, T_XINC_START=0.27,
                          T_X_INC2=-0.0009, T_XY_INC2=-0.0457 if ramp == "xy_back" else 0.0457, T_Y_INC=0.83, **start),
             ramp == "xy_back")]


class Recorder(M.Writer):
    """A writer that also keeps what it writes."""

    def __init__(self, w):
        super().__init__(w.b, w.regs)
        self.log = []

    def reg(self, off, value, width=4):
        super().reg(off, value, width)
        self.log.append((off, value & 0xFFFFFFFF))


def _case(t, c):
    fmt, dst, (width, height) = c.get("fmt", "8888"), c.get("dst", "8888"), c.get("size", (64, 64))
    cntl = c.get("raw_cntl", TEXTURE | c.get("cntl", 0))
    maps, offsets = chain(width, height, fmt, c.get("texel", "noise"))
    traps, n = bands(max(width, height), c.get("ramp")), TEXEL_BYTES[dst]
    rows, log2 = sum(r for _, r, _, _ in traps), lambda v: v.bit_length() - 1
    card = M.Card(t)
    card.engine_reset()

    def draw(w):
        M.base_state(w)
        M.clear(w, SURF, WIDTH * rows * n, BACKGROUND[dst])
        w.drain()
        if c.get("fill"):
            w.b.write_block(card.ap + TEX, fill(), 4)
        w.b.write_block(card.ap + TEX, maps, 4)
        if fmt == "cl8":
            w.b.write(card.regs + DAC_CNTL, c["dac_cntl"], 4)
        w = Recorder(w)
        M.trap_state(w, SURF, WIDTH, lr(0, WIDTH - 1), tb(0, rows - 1))
        w.regs_(((M.DP_PIX_WIDTH, TEXEL_CODES[fmt] << 28 | M.PIX_3D_DRIVER & 0x0FFFFFF0 | TEXEL_CODES[dst]),
                 (M.DP_WRITE_MASK, 0xFFFFFFFF), (M.DP_FRGD_CLR, FOG_COLOUR), (M.SCALE_3D_CNTL, cntl),
                 (M.TEX_SIZE_PITCH, log2(height) << 8 | log2(max(width, height)) << 4 | log2(width))))
        w.regs_((M.TEX_0_OFF + 4 * k, offset) for k, offset in offsets.items())
        for y, height_, st, back in traps:
            # back: the lead on the right, the span to the left, but DST_X_DIR still to the right
            cntl_d = M.DST_X_DIR | M.DST_Y_DIR | M.DST_LAST_PEL | M.TRAIL_X_DIR | (0 if back else M.TRAP_FILL_DIR)
            lead, trail = (WIDTH - 1, -1) if back else (0, WIDTH)
            w.regs_(((M.DST_BRES_ERR, 0xFFFFFFFF), (M.DST_BRES_INC, 0), (M.DST_BRES_DEC, 0xFFFFFFFE), (M.DST_CNTL, cntl_d),
                     (M.DST_Y_X_ALIAS, yx(lead, y))))
            w.regs_((getattr(M, k), st.get(k, 0)) for k in ST)
            w.regs_((r, 0) for r in (M.RED_X_INC, M.RED_Y_INC, M.GREEN_X_INC, M.GREEN_Y_INC, M.BLUE_X_INC, M.BLUE_Y_INC,
                                     M.ALPHA_X_INC, M.ALPHA_Y_INC))
            w.regs_(((M.RED_START, 200 << 16), (M.GREEN_START, 77 << 16), (M.BLUE_START, 13 << 16), (M.ALPHA_START, 0x93 << 16),
                     (M.TRAIL_BRES_ERR, 0xFFFFFFFF), (M.TRAIL_BRES_INC, 0), (M.TRAIL_BRES_DEC, 0xFFFFFFFE),
                     (M.DST_BRES_LNTH, M.LOAD_TRAIL | (trail & 0x7FFF) << 16 | M.DRAW_TRAP | height_)))
        w.drain()
        return w.log

    t.result("setup", dict(format=fmt, dst=dst, scale_3d_cntl=cntl, size=[width, height], rows=rows, ramp=c.get("ramp"),
                           steps=list(STEPS) if c.get("ramp") is None else None, band=BAND, texel=c.get("texel", "noise"),
                           background=BACKGROUND[dst], fill=[FILL_SEED, FILL] if c.get("fill") else None))
    log, stuck = card.run(draw)
    t.result("done", None, stuck=stuck)
    if stuck is not None:
        return
    data = t.rig.read_block(card.ap + SURF, WIDTH * rows * n, 4)
    t.save("writes.zlib", zlib.compress(struct.pack(f"<{2 * len(log)}I", *(v for pair in log for v in pair)), 9))
    t.save("maps.zlib", zlib.compress(maps, 6))
    t.save("surface.zlib", zlib.compress(data, 6))


@test(requires=M.RAGE2, cases=list(LEVELS))
def rage2_trilinear_levels(t, case):
    _case(t, LEVELS[case])


@test(requires=M.RAGE2, cases=list(RAMP))
def rage2_trilinear_ramp(t, case):
    _case(t, RAMP[case])


@test(requires=M.RAGE2, cases=list(ALPHA))
def rage2_trilinear_alpha(t, case):
    _case(t, ALPHA[case])


@test(requires=M.RAGE2, cases=list(SHAPE))
def rage2_trilinear_shape(t, case):
    _case(t, SHAPE[case])


@test(requires=M.RAGE2, cases=list(CL8))
def rage2_trilinear_cl8(t, case):
    """The texture palette is the screen's: it's read first and put back afterwards."""
    card = M.Card(t)
    card.engine_reset()

    def read(w):
        cntl = w.b.read(card.regs + DAC_CNTL, 4)
        w.b.write(card.regs + DAC_R_INDEX, 0, 1)
        return cntl, [w.b.read(card.regs + DAC_DATA, 1) for _ in range(768)]

    def load(w, cntl, values):
        # with bit 11 clear, as the Windows driver loads it; it's set for the drawing only
        w.b.write(card.regs + DAC_CNTL, cntl, 4)
        w.b.write(card.regs + DAC_W_INDEX, 0, 1)
        for v in values:
            w.b.write(card.regs + DAC_DATA, v, 1)

    (cntl, screen), _ = card.run(read)
    cntl, screen = cntl.value, [v.value for v in screen]
    t.result("DAC before", {"DAC_CNTL": cntl, "palette": screen})
    try:
        card.run(lambda w: load(w, (cntl | DAC_8BIT) & ~DAC_CL8_INDEX, PALETTE))
        _case(t, dict(CL8[case], dac_cntl=cntl | DAC_8BIT | DAC_CL8_INDEX))
    finally:
        card.run(lambda w: load(w, cntl, screen))


@test(requires=M.RAGE2, cases=list(DRIVER))
def rage2_trilinear_driver(t, case):
    _case(t, DRIVER[case])
