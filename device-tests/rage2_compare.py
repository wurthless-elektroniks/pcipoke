"""mach64 GT-B (RAGE II+DVD, RAGE IIC): colour compare, the chroma key, in the 3D engine, the 2D engine and the scaler.

The Mac OS 3D driver makes entry 0 of a CL8 texture transparent with it: CLR_CMP_CLR the entry's colour, CLR_CMP_MASK 0xFFFFFF,
CLR_CMP_CNTL 0x02000005 (drop the pixel if the texel is equal). CLR_CMP_CNTL has the function in 2:0 (0 never, 1 always, 4 not
equal, 5 equal, by the register guide) and what is compared in 25:24 (0 the destination, 1 the source, 2 the texel).

  rage2_compare_function  a textured draw with every function and every source
  rage2_compare_format    texel formats against a key in the texel's own bits, widened with zeros, or widened by repeating the top
                          bits; masks; whether the alpha counts
  rage2_compare_filter    which of the filtered texels can drop a pixel, for the compare and for the alpha mask, with SCALE_3D_CNTL
                          bit 9 (NEAREST_TEX_VIS) clear and set; the same in the scaler
  rage2_compare_with      the compare next to lighting, blending, the mask, Z; shaded draws and lines; 16 bpp destinations; the
                          driver's own registers with CL8
  rage2_compare_2d        fills and copies

Texture and destination are noise from eight values that differ from the key in few bits, so every case drops some pixels.
128 x 128 pixels, a 32 x 32 map four times enlarged. Log-only; tools/rage2_compare_report.py RUN says what each case compared.
"""
import importlib.util
import os
import random
import struct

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
SIZE, MAP = 128, 32
CODES = {"cl8": 2, "555": 3, "565": 4, "8888": 6, "4444": 15}
BYTES = {"cl8": 1, "555": 2, "565": 2, "8888": 4, "4444": 2}
CLR_CMP_CLR, CLR_CMP_MASK = 0x300, 0x304

FN = {"never": 0, "always": 1, "fn2": 2, "fn3": 3, "not_equal": 4, "equal": 5, "fn6": 6, "fn7": 7}
DST, SRC, TEXEL = 0 << 24, 1 << 24, 2 << 24
EQUAL = 5

# The key as a texel, and as CLR_CMP_CLR in three spellings
KEY = {"8888": 0xFF5AC639, "555": 0x8000 | 11 << 10 | 24 << 5 | 7, "565": 11 << 11 | 48 << 5 | 7, "4444": 0xF5C3, "cl8": 5}
KEYS = {
    "8888": dict(own=0xFF5AC639, repeat=0xFF5AC639, zeros=0xFF5AC639),
    "555": dict(own=KEY["555"], repeat=0xFF5AC639, zeros=0xFF58C038),
    "565": dict(own=KEY["565"], repeat=0xFF5AC339, zeros=0xFF58C038),
    "4444": dict(own=KEY["4444"], repeat=0xFF55CC33, zeros=0xF050C030),
    "cl8": dict(own=5, repeat=0xFF5AC639, zeros=0xFF58C038),
}
# bits that tell a near miss: lowest and highest bits of the channels, and the alpha
NEAR = {"8888": (1, 0x10000, 0x400, 0x01000000, 0x80000000), "555": (1, 0x400, 0x200, 0x8000), "565": (1, 0x800, 0x20, 0x400),
        "4444": (1, 0x100, 0x80, 0x1000, 0x8000)}
# CL8: entries 5 and 9 have the key's colour, 6 is one off in blue, 7 in red; the rest are far away
PALETTE = [(i * 37 & 255) << 16 | (i * 91 & 255) << 8 | (i * 53 & 255) for i in range(256)]
PALETTE[5] = PALETTE[9] = 0x5AC639
PALETTE[6], PALETTE[7] = 0x5AC638, 0x5BC639

# SCALE_3D_CNTL: fcn 2, PIX_EXPAND, bit 9, no mip maps, replace, point sampling, no dither
VIS = 1 << 9
TEXTURE = 0x01000281
BILINEAR, MASK, MAP_AEN = 1 << 25, 1 << 28, 1 << 30
MODULATE = 1 << 22
BLEND = 1 << 11 | 4 << 16 | 5 << 19
SHADE = M.SCALE_3D_SHADE & ~0x003F180E


def _c(**kw):
    return dict(dict(fmt="8888", dst="8888", cntl=TEXTURE, key="repeat", cmp=TEXEL | EQUAL, mask=0xFFFFFF), **kw)


FUNCTION = {f"{s}_{f}": _c(cmp=n << 24 | v) for n, s in enumerate(("dst", "src", "texel", "source3")) for f, v in FN.items()}

FORMAT = {f"{fmt}_{key}": _c(fmt=fmt, key=key) for fmt in ("555", "565", "4444", "cl8") for key in ("own", "zeros", "repeat")}
FORMAT.update({
    "8888_alpha": _c(mask=0xFFFFFFFF),              # does the texel's alpha count?
    "555_alpha": _c(fmt="555", mask=0xFFFFFFFF),
    "cl8_alpha": _c(fmt="cl8", mask=0xFFFFFFFF),
    "8888_blue": _c(mask=0x0000FF),
    "8888_nothing": _c(mask=0),                     # everything is equal
    "555_f8": _c(fmt="555", mask=0xF8F8F8),
    "4444_f0": _c(fmt="4444", mask=0xF0F0F0),
})

FILTER = {}
for _vis, _bit in (("vis", VIS), ("novis", 0)):
    _t = TEXTURE & ~VIS | _bit
    FILTER.update({
        f"{_vis}_compare_point": _c(cntl=_t),
        f"{_vis}_compare": _c(cntl=_t | BILINEAR),
        f"{_vis}_compare_555": _c(cntl=_t | BILINEAR, fmt="555"),
        f"{_vis}_compare_shrunk": _c(cntl=_t | BILINEAR | 2 << 26, step=1.6),
        f"{_vis}_mask": _c(cntl=_t | BILINEAR | MASK | MAP_AEN, cmp=0),
        f"{_vis}_scaler_compare": _c(cntl=0x41 | _bit, scale=True),
        f"{_vis}_scaler_compare_nearest": _c(cntl=0x141 | _bit, scale=True),
        f"{_vis}_scaler_mask": _c(cntl=0x41 | _bit | MASK | MAP_AEN, scale=True, cmp=0),
    })

WITH = {
    "modulate": _c(cntl=TEXTURE | MODULATE),
    "blend": _c(cntl=TEXTURE | BLEND),
    "mask": _c(cntl=TEXTURE | MASK | MAP_AEN),
    "z_write": _c(z=0x171),                         # is Z written where the pixel is dropped?
    "shade_src": _c(cntl=SHADE, cmp=SRC | EQUAL, ramp=True, key=0xFF404000, mask=0xC0C000),
    "shade_dst": _c(cntl=SHADE, cmp=DST | EQUAL, ramp=True),
    "shade_texel": _c(cntl=SHADE, cmp=TEXEL | EQUAL, ramp=True),
    "blend_src": _c(cntl=TEXTURE | BLEND, cmp=SRC | EQUAL, mask=0x808080, key=0x00808000),
    "line": _c(lines=True),
    "scaler_src": _c(cntl=0x141, scale=True, cmp=SRC | EQUAL),
    "scaler_dst": _c(cntl=0x141, scale=True, cmp=DST | EQUAL),
    # 16 bpp destinations: the destination's own bits or widened?
    "555_dst_own": _c(dst="555", cmp=DST | EQUAL, key=KEYS["555"]["own"], mask=0x7FFF),
    "555_dst_repeat": _c(dst="555", cmp=DST | EQUAL),
    "565_dst_own": _c(dst="565", cmp=DST | EQUAL, key=KEYS["565"]["own"], mask=0xFFFF),
    "565_dst_repeat": _c(dst="565", cmp=DST | EQUAL, key=0xFF5AC339),
    "555_src_own": _c(dst="555", fmt="555", cmp=SRC | EQUAL, key=KEYS["555"]["own"] & 0x7FFF, mask=0x7FFF),
    "555_src_repeat": _c(dst="555", fmt="555", cmp=SRC | EQUAL),
    # the driver's: CL8 on ARGB1555, SCALE_3D_CNTL 0x1290285, 0x2000005
    "driver": _c(fmt="cl8", dst="555", cntl=0x01290285),
    "driver_off": _c(fmt="cl8", dst="555", cntl=0x01290285, cmp=0x02000000),
}

TWO_D = {f"copy_{fmt}_{s}_{f}": dict(op="copy", dst=fmt, cmp=n << 24 | FN[f]) for fmt in ("8888", "555")
         for n, s in enumerate(("dst", "src")) for f in ("equal", "not_equal")}
TWO_D.update({f"copy_555_src_{f}": dict(op="copy", dst="555", cmp=SRC | FN[f]) for f in ("never", "always", "fn2", "fn3", "fn6", "fn7")})
TWO_D.update({f"fill_{fmt}_dst_{f}": dict(op="fill", dst=fmt, cmp=DST | FN[f]) for fmt in ("8888", "555") for f in ("equal", "not_equal")})
TWO_D.update({
    "copy_8888_src_alpha": dict(op="copy", dst="8888", cmp=SRC | EQUAL, mask=0xFFFFFFFF),
    "copy_555_src_mask15": dict(op="copy", dst="555", cmp=SRC | EQUAL, mask=0x7FFF),
    "copy_555_texel_equal": dict(op="copy", dst="555", cmp=TEXEL | EQUAL),
    "copy_555_src_xor": dict(op="copy", dst="555", cmp=SRC | EQUAL, mix=0x00050005),
})


def setup(t):
    """Engine reset only (no VRAM access): also what the runner reruns after a hang."""
    init = t.boot.get(t.device.name, {}).get("gu_init") if t.device else None
    if init and init["ok"]:
        M.Card(t).engine_reset()


def noise(fmt, count, seed):
    """count pixels of a format from eight values near its key; (bytes)."""
    rng = random.Random(seed)
    if fmt == "cl8":
        return bytes(rng.choice((5, 5, 9, 6, 7, 0, 77, 200)) for _ in range(count))
    top = (1 << 8 * BYTES[fmt]) - 1
    values = [KEY[fmt], KEY[fmt]] + [KEY[fmt] ^ b for b in NEAR[fmt]] + [0x35A96C17 & top]
    return struct.pack(f"<{count}{'I' if BYTES[fmt] == 4 else 'H'}", *(rng.choice(values) for _ in range(count)))


def _key(c):
    return c["key"] if isinstance(c["key"], int) else KEYS[c["fmt"]][c["key"]]


def _compare(w, c, key):
    w.regs_(((CLR_CMP_CLR, key), (CLR_CMP_MASK, c.get("mask", 0xFFFFFFFF)), (M.CLR_CMP_CNTL, c["cmp"])))


def _draw_3d(w, c):
    """The whole surface as one trapezoid, or as lines."""
    texel = (1 << 26) // MAP
    step = int(c.get("step", 0.25) * texel) & ~31
    M.trap_state(w, SURF, SIZE, lr(0, SIZE - 1), tb(0, SIZE - 1))
    w.regs_(((M.DP_PIX_WIDTH, CODES[c["fmt"]] << 28 | M.PIX_3D_DRIVER & 0x0FFFFFF0 | CODES[c["dst"]]), (M.DP_WRITE_MASK, 0xFFFFFFFF),
             (M.SCALE_3D_CNTL, c["cntl"]), (M.TEX_SIZE_PITCH, 0x555), (M.TEX_0_OFF + 20, TEX),
             (M.Z_OFF_PITCH, M.off_pitch(ZBUF, SIZE)), (M.Z_CNTL, c.get("z", 0))))
    _compare(w, c, _key(c))
    ramp = 1 << 16 if c.get("ramp") else 0
    w.regs_([(getattr(M, f"{n}_{r}"), 0) for n in "ST" for r in ("X_INC2", "Y_INC2", "XY_INC2")])
    w.regs_(((M.S_XINC_START, step), (M.S_Y_INC, 0), (M.T_XINC_START, 0), (M.T_Y_INC, step), (M.S_START, texel // 8), (M.T_START, texel // 8),
             (M.RED_X_INC, ramp), (M.RED_Y_INC, 0), (M.RED_START, 0 if ramp else 200 << 16), (M.GREEN_X_INC, 0), (M.GREEN_Y_INC, ramp),
             (M.GREEN_START, 0 if ramp else 77 << 16), (M.BLUE_X_INC, 0), (M.BLUE_Y_INC, 0), (M.BLUE_START, 13 << 16),
             (M.ALPHA_X_INC, 0), (M.ALPHA_Y_INC, 0), (M.ALPHA_START, 0x93 << 16), (M.Z_X_INC, 0), (M.Z_Y_INC, 0), (M.Z_START, 0x1234 << 12)))
    if c.get("lines"):
        cntl = M.DST_X_DIR | M.DST_Y_DIR | M.DST_LAST_PEL | M.DST_BRES_SIGN
        for y in range(0, SIZE, 4):
            w.regs_(((M.S_START, texel // 8), (M.T_START, texel // 8 + y * step & 0x3FFFFFF), (M.DST_BRES_ERR, -SIZE), (M.DST_BRES_INC, 0),
                     (M.DST_BRES_DEC, -2 * SIZE), (M.DST_CNTL, cntl), (M.DST_Y_X_ALIAS, yx(0, y)), (M.DST_BRES_LNTH, SIZE)))
        return
    cntl = M.DST_X_DIR | M.DST_Y_DIR | M.DST_LAST_PEL | M.TRAIL_X_DIR | M.TRAP_FILL_DIR
    w.regs_(((M.DST_BRES_ERR, 0xFFFFFFFF), (M.DST_BRES_INC, 0), (M.DST_BRES_DEC, 0xFFFFFFFE), (M.DST_CNTL, cntl), (M.DST_Y_X_ALIAS, 0),
             (M.TRAIL_BRES_ERR, 0xFFFFFFFF), (M.TRAIL_BRES_INC, 0), (M.TRAIL_BRES_DEC, 0xFFFFFFFE),
             (M.DST_BRES_LNTH, M.LOAD_TRAIL | SIZE << 16 | M.DRAW_TRAP | SIZE)))


def _draw_scaler(w, c):
    w.regs_(((M.DST_OFF_PITCH, M.off_pitch(SURF, SIZE)), (M.DP_PIX_WIDTH, CODES[c["fmt"]] << 28 | CODES[c["dst"]] * 0x10101),
             (M.SC_LEFT_RIGHT, lr(0, SIZE - 1)), (M.SC_TOP_BOTTOM, tb(0, SIZE - 1)), (M.DP_WRITE_MASK, 0xFFFFFFFF), (M.DP_MIX, 0x00070007),
             (M.DP_SRC, 0x500), (M.Z_CNTL, 0), (M.SCALE_3D_CNTL, c["cntl"]), (M.SCALE_OFF, TEX), (M.SCALE_WIDTH, MAP), (M.SCALE_HEIGHT, MAP),
             (M.SCALE_PITCH, MAP), (M.SCALE_X_INC, 0x4000), (M.SCALE_Y_INC, 0x4000), (M.RED_START, 0x2000), (M.SCALE_VACC, 0x2000),
             (M.ALPHA_X_INC, 0), (M.ALPHA_Y_INC, 0), (M.ALPHA_START, 0x93 << 16)))
    _compare(w, c, _key(c))
    w.regs_(((M.GUI_TRAJ_CNTL, 3), (M.DST_Y_X, 0), (M.DST_HEIGHT_WIDTH, lr(SIZE - 4, SIZE - 4))))


def _draw_2d(w, c):
    copy = c["op"] == "copy"
    w.regs_(((M.SCALE_3D_CNTL, 0), (M.DST_OFF_PITCH, M.off_pitch(SURF, SIZE)), (M.DP_PIX_WIDTH, CODES[c["dst"]] * 0x10101),
             (M.DP_MIX, c.get("mix", 0x00070007)), (M.DP_SRC, 0x300 if copy else 0x100), (M.DP_FRGD_CLR, 0x00C0A080),
             (M.DP_WRITE_MASK, 0xFFFFFFFF), (M.SC_LEFT_RIGHT, lr(0, SIZE - 1)), (M.SC_TOP_BOTTOM, tb(0, SIZE - 1)),
             (M.SRC_OFF_PITCH, M.off_pitch(TEX, SIZE)), (M.SRC_WIDTH1, SIZE), (M.SRC_HEIGHT1, SIZE)))
    _compare(w, c, KEY[c["dst"]])
    w.regs_(((M.GUI_TRAJ_CNTL, 3), (0x18C, 0), (M.DST_Y_X, 0), (M.DST_HEIGHT_WIDTH, lr(SIZE, SIZE))))


def _case(t, c):
    n, fmt = BYTES[c["dst"]], c["dst"] if "op" in c else c["fmt"]
    card = M.Card(t)
    texels = noise(fmt, SIZE * SIZE if "op" in c else MAP * MAP * 2, 3)
    uploads = [(SURF, noise(c["dst"], SIZE * SIZE, 4)), (TEX, texels)] + ([(ZBUF, bytes(2 * SIZE * SIZE))] if "z" in c else [])
    surfaces = [(SURF, SIZE * SIZE * n)] + ([(ZBUF, 2 * SIZE * SIZE)] if "z" in c else [])
    key = KEY[c["dst"]] if "op" in c else _key(c)
    t.result("setup", dict(c, key=key, size=SIZE, map=MAP, palette=PALETTE if c.get("fmt") == "cl8" else None))
    draw = _draw_2d if "op" in c else _draw_scaler if c.get("scale") else _draw_3d
    if c.get("fmt") != "cl8":
        M.recorded(card, uploads, lambda w: draw(w, c), surfaces)
        return

    # DAC_CNTL bit 11 is set for the drawing only
    with M.ScreenPalette(card) as dac:
        dac.colours(PALETTE)
        M.recorded(card, uploads, lambda w: draw(w, c), surfaces,
                   prep=lambda w: w.b.write(card.regs + M.DAC_CNTL, dac.cntl | M.DAC_8BIT | M.DAC_CL8_INDEX, 4))


@test(requires=M.RAGE2, cases=list(FUNCTION))
def rage2_compare_function(t, case):
    _case(t, FUNCTION[case])


@test(requires=M.RAGE2, cases=list(FORMAT))
def rage2_compare_format(t, case):
    _case(t, FORMAT[case])


@test(requires=M.RAGE2, cases=list(FILTER))
def rage2_compare_filter(t, case):
    _case(t, FILTER[case])


@test(requires=M.RAGE2, cases=list(WITH))
def rage2_compare_with(t, case):
    _case(t, WITH[case])


@test(requires=M.RAGE2, cases=list(TWO_D))
def rage2_compare_2d(t, case):
    _case(t, TWO_D[case])
