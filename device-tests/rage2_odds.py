"""mach64 GT-B (RAGE II+DVD, RAGE IIC): small questions the other suites left.

  rage2_odds_range    colours, alpha and Z outside their range: the accumulators have a bit or two above the value, and somewhere
                      in there "too big" (drawn as the largest value) turns into "negative" (drawn as 0). Every value of the upper
                      half, one to a row
  rage2_odds_mix      whether DP_MIX applies to 3D pixels, as it does to the scaler's: XOR, leave, the complement or'ed, 0
  rage2_odds_line     blending, fog, alpha and Z along 3D lines; a last pixel left out by DST_LAST_PEL and the dither carry; a DEC
                      that leaves the error at exactly 0, with DST_BRES_SIGN clear and set
  rage2_odds_scaler   whether the increments of alpha and Z count in the front-end scaler, whether it writes Z, CL8 sources with
                      DAC_CNTL bit 11 clear and set, and YUV 4:2:2 sources (formats 11 and 12): every luma against 81 pairs of chroma,
                      and noise, one to one and enlarged
  rage2_odds_yuv      what run 20261222-095820 left open: whether BLUE_START and BLUE_X_INC walk the chroma or it follows the luma,
                      which rows format 12 draws (it repeated the first), colour compare, alpha mask and alpha with a YUV source,
                      SCALE_PIX_EXPAND clear; and the increments of alpha and Z drawing left or up
  rage2_odds_palette  TEX_PALETTE writes with DAC_CNTL bits 8, 10 and 11 clear and set: do they reach the DAC's palette?

Log-only; tools/rage2_odds_report.py RUN.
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

SURF, ZBUF, SRC = 0x200000, 0x280000, 0x300000
CODES = {"555": 3, "8888": 6}
SHADE = M.SCALE_3D_SHADE & ~0x003F180E          # fcn 3, no dither, no blending
DIFFUSE = 1 << 2
BLEND, FOG = 1 << 11 | 4 << 16 | 5 << 19, 2 << 11 | 4 << 16 | 5 << 19
SHOW_ALPHA = 1 << 11 | 4 << 16                  # SRCALPHA / ZERO: white becomes the alpha
FOG_COLOUR = 0xFF4C99E6
Z_WRITE = 0x171                                 # test on, function ALWAYS, write
TEX_PALETTE = 0x37C
PALETTE = [(i * 37 & 255) << 16 | (i * 91 & 255) << 8 | (i * 53 & 255) for i in range(256)]
TRAP = M.DST_X_DIR | M.DST_Y_DIR | M.DST_LAST_PEL | M.TRAIL_X_DIR | M.TRAP_FILL_DIR


def setup(t):
    """Engine reset only (no VRAM access): also what the runner reruns after a hang."""
    init = t.boot.get(t.device.name, {}).get("gu_init") if t.device else None
    if init and init["ok"]:
        M.Card(t).engine_reset()


def noise(nbytes, seed):
    return random.Random(seed).randbytes(nbytes)


def _state(w, pitch, rows, dst="8888", cntl=SHADE, z=0, mix=None):
    M.trap_state(w, SURF, pitch, lr(0, pitch - 1), tb(0, rows - 1))
    w.regs_(((M.DP_PIX_WIDTH, M.PIX_3D_DRIVER & ~0xF | CODES[dst]), (M.DP_WRITE_MASK, 0xFFFFFFFF), (M.DP_FRGD_CLR, FOG_COLOUR),
             (M.SCALE_3D_CNTL, cntl), (M.Z_OFF_PITCH, M.off_pitch(ZBUF, pitch)), (M.Z_CNTL, z)))
    if mix is not None:
        w.reg(M.DP_MIX, mix)


def _interpolators(w, start, x_inc=(0, 0, 0, 0, 0), y_inc=(0, 0, 0, 0, 0)):
    """Red, green, blue, alpha, Z."""
    for name, s, x, y in zip(("RED", "GREEN", "BLUE", "ALPHA", "Z"), start, x_inc, y_inc):
        w.regs_(((getattr(M, f"{name}_X_INC"), x), (getattr(M, f"{name}_Y_INC"), y), (getattr(M, f"{name}_START"), s)))


def _trap(w, y, width, rows):
    w.regs_(((M.DST_BRES_ERR, 0xFFFFFFFF), (M.DST_BRES_INC, 0), (M.DST_BRES_DEC, 0xFFFFFFFE), (M.DST_CNTL, TRAP), (M.DST_Y_X_ALIAS, yx(0, y)),
             (M.TRAIL_BRES_ERR, 0xFFFFFFFF), (M.TRAIL_BRES_INC, 0), (M.TRAIL_BRES_DEC, 0xFFFFFFFE),
             (M.DST_BRES_LNTH, M.LOAD_TRAIL | width << 16 | M.DRAW_TRAP | rows)))


# ---------------------------------------------------------------- range

@test(requires=M.RAGE2, cases=["colour", "alpha", "z", "z_fine"])
def rage2_odds_range(t, case):
    """Rows of 8 pixels. colour: 0x100 + row in 24:16; alpha the same, shown by blending white; z: 0x10000 + 0x100 a row in 28:12,
    then z_fine 0x17F80 + row."""
    pitch, rows = 8, 256
    t.result("setup", dict(pitch=pitch, rows=rows))

    def draw(w):
        _state(w, pitch, rows, cntl=SHADE | (SHOW_ALPHA if case == "alpha" else 0), z=Z_WRITE if case[0] == "z" else 0)
        for y in range(rows):
            v = (0x100 + y) << 16
            z = ((0x10000 + 0x100 * y) if case == "z" else 0x17F80 + y) << 12
            _interpolators(w, (v, v, v, 0, 0) if case == "colour" else (0xFF0000,) * 3 + (v if case == "alpha" else 0, z))
            _trap(w, y, pitch, 1)

    M.recorded(M.Card(t), [(SURF, noise(pitch * rows * 4, 1)), (ZBUF, bytes(pitch * rows * 2))], draw,
               [(SURF, pitch * rows * 4), (ZBUF, pitch * rows * 2)])


# ---------------------------------------------------------------- DP_MIX in 3D

MIX = {f"{dst}_{name}": (dst, v) for dst in ("8888", "555") for name, v in (("source", 7), ("xor", 5), ("leave", 3), ("not_or", 0xA), ("zero", 1))}


@test(requires=M.RAGE2, cases=list(MIX))
def rage2_odds_mix(t, case):
    """A shaded ramp over noise. The driver leaves DP_MIX at 0x70003, foreground "source"."""
    dst, mix = MIX[case]
    pitch, rows, n = 128, 32, 4 if dst == "8888" else 2
    t.result("setup", dict(pitch=pitch, rows=rows, dst=dst, mix=mix))

    def draw(w):
        _state(w, pitch, rows, dst=dst, mix=mix << 16 | 3)
        _interpolators(w, (0, 0xFF0000, 0x400000, 0, 0), (0x18000, -0x10000, 0, 0, 0), (0x20000, 0, 0x30000, 0, 0))
        _trap(w, 0, pitch, rows)

    M.recorded(M.Card(t), [(SURF, noise(pitch * rows * n, 2))], draw, [(SURF, pitch * rows * n)])


# ---------------------------------------------------------------- lines

LINE = {
    "blend": dict(cntl=SHADE | BLEND),
    "fog": dict(cntl=SHADE | FOG),
    "alpha": dict(cntl=SHADE | SHOW_ALPHA, white=True),
    "blend_555": dict(cntl=SHADE | BLEND | DIFFUSE, dst="555"),
    "z": dict(cntl=SHADE, z=0x111),
    "last_pel": dict(cntl=SHADE | DIFFUSE, dst="555", last=False),
    "last_pel_drawn": dict(cntl=SHADE | DIFFUSE, dst="555"),
    "dec_to_0": dict(cntl=SHADE, ties=True, sign=False),
    "dec_to_0_sign": dict(cntl=SHADE, ties=True, sign=True),
}
TIES = [(e, i, d) for i, d in ((6, -6), (4, -8), (5, -10), (3, -9)) for e in (0, 6, -6, 3, 4, 10, -4, 9)]    # error, INC, DEC


@test(requires=M.RAGE2, cases=list(LINE))
def rage2_odds_line(t, case):
    """32 lines of 40 pixels, flat ones and steep ones by turns, over noise. In the "ties" cases the terms are chosen so that errors
    of 0 come up, also right after a DEC."""
    c = LINE[case]
    dst = c.get("dst", "8888")
    pitch, rows, n = 256, 256, 4 if dst == "8888" else 2
    t.result("setup", dict(c, pitch=pitch, rows=rows, dst=dst))

    def draw(w):
        _state(w, pitch, rows, dst=dst, cntl=c["cntl"], z=c.get("z", 0))
        for i, (err, inc, dec) in enumerate(TIES):
            steep = i & 1
            if not c.get("ties"):
                err, inc, dec = -40, 2 * (i % 9) + 4, -80
            white = (0xFF0000,) * 3
            _interpolators(w, (white if c.get("white") else (0x514560, 0x651230, 0x73F4E0)) + (0x201230, 0x4000000),
                           ((0,) * 3 if c.get("white") else (0x00B350, 0x0040A0, -0x002310)) + (0x036540, 0x54321),
                           ((0,) * 3 if c.get("white") else (0x007130, -0x0030C0, 0x005A90)) + (0x012340, 0x23456))
            cntl = (M.DST_X_DIR | M.DST_Y_DIR | (4 if steep else 0) | (M.DST_LAST_PEL if c.get("last", True) else 0)
                    | (M.DST_BRES_SIGN if c.get("sign", True) else 0))
            w.regs_(((M.DST_BRES_ERR, err), (M.DST_BRES_INC, inc), (M.DST_BRES_DEC, dec), (M.DST_CNTL, cntl),
                     (M.DST_Y_X_ALIAS, yx(4 + 60 * (i % 4), 2 + 30 * (i // 4))), (M.DST_BRES_LNTH, 26)))

    uploads = [(SURF, noise(pitch * rows * n, 3)), (ZBUF, noise(pitch * rows * 2, 4))]
    M.recorded(M.Card(t), uploads, draw, [(SURF, pitch * rows * n), (ZBUF, pitch * rows * 2)])


# ---------------------------------------------------------------- the scaler

YUV_W, YUV_H = 256, 81
CHROMA = (0, 16, 64, 100, 128, 160, 200, 240, 255)


def _yuv(kind, u_first):
    """Pairs of pixels, four bytes: Y0 C0 Y1 C1, luma in the low byte of each 16-bit pixel. ramp: Y along, one pair of U and V a row."""
    rng, out = random.Random(6), bytearray()
    for y in range(YUV_H):
        for x in range(0, YUV_W, 2):
            if kind == "ramp":
                a, b, u, v = x, x + 1, CHROMA[y % 9], CHROMA[y // 9]
            else:
                a, b, u, v = rng.randbytes(4)
            out += bytes((a, u if u_first else v, b, v if u_first else u))
    return bytes(out)


SCALER = {
    "alpha_x": dict(cntl=0x141 | BLEND, x_inc=(0, 0, 0, 0x8000, 0)),
    "alpha_y": dict(cntl=0x141 | BLEND, y_inc=(0, 0, 0, 0x18000, 0)),
    "z_write": dict(cntl=0x141, z=Z_WRITE),
    "z_x": dict(cntl=0x141, z=Z_WRITE, x_inc=(0, 0, 0, 0, 0x7000)),
    "z_y": dict(cntl=0x141, z=Z_WRITE, y_inc=(0, 0, 0, 0, 0x9000)),
    "cl8": dict(cntl=0x141, fmt=2, palette=0x800),
    "cl8_no_bit11": dict(cntl=0x141, fmt=2, palette=0),
    "cl8_filtered": dict(cntl=0x41, fmt=2, palette=0x800, zoom=True),
    **{f"yuv{f}_{k}": dict(cntl=0x141, fmt=f, yuv=k) for f in (11, 12) for k in ("ramp", "noise")},
    "yuv11_double": dict(cntl=0x41, fmt=11, yuv="noise", zoom=True),
    "yuv11_double_nearest": dict(cntl=0x141, fmt=11, yuv="noise", zoom=True),
    "yuv11_ramp_bit10": dict(cntl=0x141 | 1 << 10, fmt=11, yuv="ramp"),     # 86Box: signed chroma
}


MASK, MAP_AEN = 1 << 28, 1 << 30
_N = dict(cntl=0x141, fmt=11, yuv="noise")
YUV = {
    "chroma_inc": dict(_N, blue=(0, 0x10000)),                      # start and increment of the chroma, in pairs of pixels
    "chroma_still": dict(_N, blue=(0, 0)),
    "chroma_start": dict(_N, blue=(0x50000, 0x8000)),
    "chroma_filtered": dict(_N, cntl=0x41, zoom=True, blue=(0x12340, 0x3000)),
    "fmt12_vacc": dict(_N, fmt=12, vacc=0x50000),                   # the first row, or the one SCALE_VACC starts at?
    "fmt12_y_inc": dict(_N, fmt=12, y_step=0x30000, rows=27),
    "fmt12_filtered": dict(_N, fmt=12, cntl=0x41, zoom=True),
    "fmt12_chroma": dict(_N, fmt=12, blue=(0x50000, 0x8000)),
    "no_expand": dict(_N, cntl=0x140),
    "compare": dict(_N, compare=(0x808000, 0x808080, 0x02000005)),  # the texel's top bits: a third or so of the noise is yellow
    "mask": dict(_N, cntl=0x141 | MASK | MAP_AEN),
    "map_alpha": dict(_N, cntl=0x141 | BLEND | MAP_AEN),
    "alpha_left": dict(cntl=0x141 | BLEND, x_inc=(0, 0, 0, 0x8000, 0), dirs=2),
    "alpha_up": dict(cntl=0x141 | BLEND, y_inc=(0, 0, 0, 0x18000, 0), dirs=1),
    "z_left": dict(cntl=0x141, z=Z_WRITE, x_inc=(0, 0, 0, 0, 0x7000), dirs=2),
    # after run 20261222-105853: the chroma's two registers are loaded from the luma's place, so what if that jumps by pairs?
    "shrunk": dict(_N, inc=0x18000),
    "shrunk_3_filtered": dict(_N, cntl=0x41, inc=0x30000),
    "shrunk_7": dict(_N, inc=0x70000),
    "start": dict(_N, start=0x30000, blue=(0x18000, 0x8000)),
    "compare_filtered": dict(_N, cntl=0x41, zoom=True, compare=(0x808000, 0x808080, 0x02000005)),
    "compare_filtered_vis": dict(_N, cntl=0x241, zoom=True, compare=(0x808000, 0x808080, 0x02000005)),
    "mask_filtered": dict(_N, cntl=0x41 | MASK | MAP_AEN, zoom=True),
    "map_alpha_filtered": dict(_N, cntl=0x41 | BLEND | MAP_AEN, zoom=True),
    "z_up": dict(cntl=0x141, z=Z_WRITE, y_inc=(0, 0, 0, 0, 0x9000), dirs=1),
}


@test(requires=M.RAGE2, cases=list(SCALER))
def rage2_odds_scaler(t, case):
    """One to one, or doubled (zoom). BLUE_X_INC and BLUE_START walk the chroma by 86Box's model: half the luma's step."""
    _scaler(t, SCALER[case])


@test(requires=M.RAGE2, cases=list(YUV))
def rage2_odds_yuv(t, case):
    _scaler(t, YUV[case])


def _scaler(t, c):
    """dirs: GUI_TRAJ_CNTL's direction bits; the rectangle starts at the corner they draw away from."""
    fmt, width, height = c.get("fmt", 6), YUV_W, YUV_H
    source = _yuv(c["yuv"], fmt == 11) if "yuv" in c else noise(width * height * (1 if fmt == 2 else 4), 5)
    inc = c.get("inc", 0x8000 if c.get("zoom") else 0x10000)
    chroma, chroma_inc = c.get("blue", (0, inc // 2))
    rows, dirs = c.get("rows", height), c.get("dirs", 3)
    first = yx(0 if dirs & 1 else width - 1, 0 if dirs & 2 else rows - 1)
    size = width * height * 4
    t.result("setup", dict(c, width=width, height=height, inc=inc, fmt=fmt, palette_colours=PALETTE if fmt == 2 else None))
    card = M.Card(t)

    def draw(w):
        w.regs_(((M.DST_OFF_PITCH, M.off_pitch(SURF, width)), (M.DP_PIX_WIDTH, fmt << 28 | 0x060606), (M.SC_LEFT_RIGHT, lr(0, width - 1)),
                 (M.SC_TOP_BOTTOM, tb(0, height - 1)), (M.DP_WRITE_MASK, 0xFFFFFFFF), (M.DP_MIX, 0x00070007), (M.DP_SRC, 0x500),
                 (M.Z_OFF_PITCH, M.off_pitch(ZBUF, width)), (M.Z_CNTL, c.get("z", 0)), (M.SCALE_3D_CNTL, c["cntl"])))
        _interpolators(w, (0, 0, 0, 0x201230, 0x1234567), c.get("x_inc", (0,) * 5), c.get("y_inc", (0,) * 5))
        w.regs_(((M.SCALE_OFF, SRC), (M.SCALE_WIDTH, width), (M.SCALE_HEIGHT, height), (M.SCALE_PITCH, width), (M.SCALE_X_INC, inc),
                 (M.SCALE_Y_INC, c.get("y_step", inc)), (M.BLUE_X_INC, chroma_inc), (M.RED_START, c.get("start", 0)), (M.BLUE_START, chroma),
                 (M.SCALE_VACC, c.get("vacc", 0))))
        if "compare" in c:
            w.regs_(zip((0x300, 0x304, M.CLR_CMP_CNTL), c["compare"]))
        w.regs_(((M.GUI_TRAJ_CNTL, dirs), (M.DST_Y_X, first), (M.DST_HEIGHT_WIDTH, lr(rows, width))))

    uploads = [(SURF, noise(size, 7)), (ZBUF, bytes(size // 2)), (SRC, source)]
    surfaces = [(SURF, size), (ZBUF, size // 2)]
    if fmt != 2:
        M.recorded(card, uploads, draw, surfaces)
        return
    with M.ScreenPalette(card) as dac:
        dac.colours(PALETTE)
        M.recorded(card, uploads, draw, surfaces,
                   prep=lambda w: w.b.write(card.regs + M.DAC_CNTL, dac.cntl & ~0x800 | 0x100 | c["palette"], 4))


# ---------------------------------------------------------------- palette

@test(requires=M.RAGE2, cases=["000", "100", "400", "800", "500", "900", "C00", "D00"])
def rage2_odds_palette(t, case):
    """The DAC's palette loaded with 0x55 everywhere, then entries 0 to 255 written through TEX_PALETTE with these DAC_CNTL bits of
    8, 10 and 11 set, then read through the DAC's ports."""
    card, bits = M.Card(t), int(case, 16)
    with M.ScreenPalette(card) as dac:
        dac.colours([0x555555] * 256)

        def go(w):
            w.b.write(w.regs + M.DAC_CNTL, dac.cntl & ~0xD00 | bits, 4)
            for i, v in enumerate(PALETTE):
                w.reg(TEX_PALETTE, i << 24 | v)
            w.drain()
        card.run(go)
        now = dac.read()
        card.rig.write32(card.regs + M.DAC_CNTL, dac.cntl & ~0xD00 | 0x100)
        t.result("palette", dict(same_bits=now, eight_bit=dac.read()), dac_cntl=dac.cntl, bits=bits)
