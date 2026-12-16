"""RAGE II+DVD: which texel a pixel reads (next round, item 6c, part 1).

From the macrun replay through 86Box (yosemite-slop atirage/rage2dvd-86box.md, "Results" and "Z values"):
the textured groups differ the most, and the Z differences turned out to be TEX_AMASK_AEN kills on
different texels. Two leads: in tex/cl5 and cl6 (CL8 textures through TEX_PALETTE) the card draws one
colour where 86Box draws the texture's random palette entries; in tex/mip* nearly every pixel differs
(random texels, so any difference in addressing or level shows). These cases use textures whose texels
encode their own coordinates, drawn magnified or minified onto an ARGB8888 surface without dithering, so
every pixel says which texel (or palette entry) it came from. Log-only; tools/rage2_tex_report.py RUN.

  rage2_tex_palette  a 16 x 16 CL8 texture, texel (u, v) = index 16v + u, each drawn 4 x 4 pixels; the
                     palette loaded through TEX_PALETTE (index in 31:24, as the Mac driver does) with entry
                     i = (i, 255 - i, i XOR 0x5A); also with no palette loaded, after an engine reset, and
                     with TEX_PALETTE read back
  rage2_tex_addr     point sampling, mip maps off: a 32 x 32 ARGB1555 texture, texel (u, v) = u << 10 |
                     v << 5 (B 0); S and T stepping by fractions of a texel from several start fractions,
                     past the edge (wrap), negative increments, a 32 x 8 and an 8 x 32 map, a quadratic term
  rage2_tex_mip      point sampling, mip maps on: a 64 x 64 chain of 7 levels, texel (u, v) of level L =
                     u | v << 6 | L << 12 (15 bits, alpha 0), level L of size 2^(6-L) at TEX_(6-L)_OFF;
                     S and T steps from magnification to 1/64, unequal in X and Y, with the cross terms, and
                     a quadratic term so the step grows along the span

Every case: a textured trapezoid (both edges vertical, the driver's set-up) 64 pixels wide and up to 32 rows
at 2 MB, ARGB8888, SCALE_3D_CNTL fcn 2 with PIX_EXPAND and NEAREST_TEX_VIS (the driver's 0x285 bits without
DITHER_EN), TEX_LIGHT_FCN 0 (the texel as it is), no blending. Textures are written by the CPU straight
into VRAM at 3 MB. S/T: the whole map is 2^26 whatever its size; START keeps bits 25:5.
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
TEX = 0x300000
TEX_PALETTE = 0x37C
MAP = 1 << 26                           # S/T across the whole map
MIP_OFF = 0x01000000                    # SCALE_3D_CNTL bit 24: MIP_MAP_DISABLE
CNTL_TEX = 0x00000281                   # fcn 2, PIX_EXPAND, NEAREST_TEX_VIS; dither, blend, light, filter off
ST = ("S_X_INC2", "S_Y_INC2", "S_XY_INC2", "S_XINC_START", "S_Y_INC", "S_START",
      "T_X_INC2", "T_Y_INC2", "T_XY_INC2", "T_XINC_START", "T_Y_INC", "T_START")


def setup(t):
    """Engine reset only (no VRAM access): also what the runner reruns after a hang."""
    init = t.boot.get(t.device.name, {}).get("gu_init") if t.device else None
    if init and init["ok"]:
        M.Card(t).engine_reset()


def texel_bytes(fmt, w, h, fn):
    if fmt == "cl8":
        return bytes(fn(u, v) & 0xFF for v in range(h) for u in range(w))
    return struct.pack(f"<{w * h}H", *(fn(u, v) & 0xFFFF for v in range(h) for u in range(w)))


def _draw(t, *, rows, st, tex_size_pitch, offsets, texel_code, cntl, uploads, palette=None,
          palette_read=False, reset_before_draw=False, palette_cntl=None, pitch=PITCH, background=0,
          second_rows=0, rtl=False):
    """uploads: [(VRAM offset, bytes)]. offsets: {level k: VRAM offset} for TEX_k_OFF. st: S/T registers."""
    card = M.Card(t)
    card.engine_reset()
    values = {n: 0 for n in ST}
    values.update(st)

    def prep(w):
        M.base_state(w)
        M.clear(w, SURF, pitch * (rows + second_rows) * 4, background)
        w.drain()
        for off, data in uploads:
            w.b.write_block(card.ap + off, data + bytes(-len(data) % 4), 4)
        if palette_cntl is not None:
            w.reg(M.SCALE_3D_CNTL, palette_cntl)
        if palette is not None:
            for i, rgb in enumerate(palette):
                w.reg(TEX_PALETTE, (i << 24) | rgb)
        w.drain()
        if palette_read:
            return w.b.read(card.regs + TEX_PALETTE)
        return None

    def draw(w):
        M.trap_state(w, SURF, pitch, lr(0, pitch - 1), tb(0, rows + second_rows - 1))
        w.regs_(((M.DP_PIX_WIDTH, (texel_code << 28) | (M.PIX_3D_DRIVER & 0x0FFFFFF0) | 6),
                 (M.DP_WRITE_MASK, 0xFFFFFFFF), (M.SCALE_3D_CNTL, cntl), (M.TEX_SIZE_PITCH, tex_size_pitch)))
        for k, off in offsets.items():
            w.reg(M.TEX_0_OFF + 4 * k, off)
        cntl_d = M.DST_Y_DIR | M.DST_LAST_PEL | M.TRAIL_X_DIR | (0 if rtl else M.DST_X_DIR | M.TRAP_FILL_DIR)
        lead, trail = (pitch - 1, -1) if rtl else (0, pitch)          # right to left as rage2_dither draws it
        w.regs_([(M.SRC_HEIGHT1, 0), (M.DST_BRES_ERR, 0xFFFFFFFF), (M.DST_BRES_INC, 0),
                 (M.DST_BRES_DEC, 0xFFFFFFFE), (M.DST_CNTL, cntl_d), (M.DST_Y_X_ALIAS, yx(lead, 0))]
                + [(getattr(M, n), v & 0xFFFFFFFF) for n, v in values.items()]
                + [(M.RED_START, 0), (M.GREEN_START, 0), (M.BLUE_START, 0), (M.ALPHA_START, 0xFF0000),
                   (M.DST_CNTL, cntl_d), (M.TRAIL_BRES_ERR, 0xFFFFFFFF), (M.TRAIL_BRES_INC, 0),
                   (M.TRAIL_BRES_DEC, 0xFFFFFFFE),
                   (M.DST_BRES_LNTH, M.LOAD_TRAIL | ((trail & 0x7FFF) << 16) | M.DRAW_TRAP | rows)])
        if second_rows:
            # a second trapezoid straight after, S/T and colours not written again (as the driver draws the
            # second half of a triangle): it continues from the accumulators the first one left
            w.drain()
            w.regs_(((M.DST_CNTL, cntl_d),
                     (M.DST_BRES_LNTH, M.LOAD_TRAIL | ((trail & 0x7FFF) << 16) | M.DRAW_TRAP | second_rows)))
        w.drain()

    t.result("setup", dict(rows=rows, pitch=pitch, background=background, st={k: v & 0xFFFFFFFF for k, v in values.items()},
                           tex_size_pitch=tex_size_pitch, offsets={str(k): v for k, v in offsets.items()},
                           texel_code=texel_code, scale_3d_cntl=cntl, palette=bool(palette),
                           reset_before_draw=reset_before_draw, palette_cntl=palette_cntl, second_rows=second_rows,
                           rtl=rtl))
    read, stuck = card.run(prep)
    if stuck is not None:
        t.result("prepared", None, stuck=stuck)
        return
    if palette_read:
        t.result("TEX_PALETTE read back", read.value)
    if reset_before_draw:
        card.engine_reset()
    _, stuck = card.run(draw)
    t.result("done", None, stuck=stuck)
    if stuck is None:
        data = t.rig.read_block(card.ap + SURF, pitch * (rows + second_rows) * 4, 4)
        t.save("surface.zlib", zlib.compress(data, 6))


# ---------------------------------------------------------------- palette

PAL = [(i << 16) | ((255 - i) << 8) | (i ^ 0x5A) for i in range(256)]
PALETTE = {
    "cl8": dict(palette=PAL),
    "cl8_no_load": dict(palette=None),
    "cl8_reset_before_draw": dict(palette=PAL, reset_before_draw=True),
    "cl8_read_back": dict(palette=PAL, palette_read=True),
    # run 20261216-143152: all of the above drew 0x9E44ED and read back 0. Item 2 found the 3D block
    # ignores writes while SCALE_3D_FCN is 0, as it was here: load with fcn 2 (texture) or 3 (shade) set.
    "cl8_load_fcn2": dict(palette=PAL, palette_cntl=CNTL_TEX),
    "cl8_load_fcn3": dict(palette=PAL, palette_cntl=M.SCALE_3D_SHADE),
    "cl8_load_fcn2_read_back": dict(palette=PAL, palette_cntl=CNTL_TEX, palette_read=True),
    "cl8_load_fcn2_uniform_5": dict(palette=PAL, palette_cntl=CNTL_TEX, texel=lambda u, v: 5),
}


@test(requires=M.RAGE2DVD, cases=list(PALETTE))
def rage2_tex_palette(t, case):
    """16 x 16 CL8, texel 16v + u, 4 x 4 pixels a texel on a 64 x 64 trapezoid."""
    texel = MAP >> 4
    kw = dict(PALETTE[case])
    fn = kw.pop("texel", lambda u, v: 16 * v + u)
    _draw(t, rows=64, st=dict(S_START=texel // 8, S_XINC_START=texel // 4, T_START=texel // 8, T_Y_INC=texel // 4),
          tex_size_pitch=0x444, offsets={4: TEX}, texel_code=2, cntl=CNTL_TEX | MIP_OFF,
          uploads=[(TEX, texel_bytes("cl8", 16, 16, fn))], **kw)


# ---------------------------------------------------------------- addressing, mip maps off

T32 = MAP >> 5                          # one texel of a 32-wide map
ADDR = {
    # S across a row by 0.3 texel a pixel from START fractions 0, 1/2 - 1/2048, 0.999; T by 0.3 a row
    "s_step_0.3_from_0": dict(S_XINC_START=T32 * 3 // 10, T_Y_INC=T32 * 3 // 10),
    "s_step_0.3_from_half": dict(S_START=T32 // 2 - 32, S_XINC_START=T32 * 3 // 10, T_START=T32 // 2 - 32,
                                 T_Y_INC=T32 * 3 // 10),
    "s_step_0.3_from_0.999": dict(S_START=T32 - 32, S_XINC_START=T32 * 3 // 10, T_START=T32 - 32,
                                  T_Y_INC=T32 * 3 // 10),
    # an odd increment whose low bits matter (START keeps bits 25:5, increments all bits?)
    "s_step_odd": dict(S_START=0x1F, S_XINC_START=T32 // 7 + 5, T_START=0x1F, T_Y_INC=T32 // 7 + 5),
    # past the map's right and bottom edges: start at 3/4 of the map, 1.5 texels a pixel
    "wrap": dict(S_START=3 * MAP // 4, S_XINC_START=T32 * 3 // 2, T_START=3 * MAP // 4, T_Y_INC=T32 * 3 // 2),
    # stepping down from 0: negative increments
    "negative": dict(S_START=T32 * 2, S_XINC_START=-(T32 * 3 // 10), T_START=T32 * 2, T_Y_INC=-(T32 * 3 // 10)),
    # S and T swapped roles: S down the rows, T along them
    "cross": dict(S_Y_INC=T32 * 3 // 10, T_XINC_START=T32 * 3 // 10),
    # a quadratic term: the S step grows along the span
    "quadratic": dict(S_XINC_START=T32 // 10, S_X_INC2=T32 // 100, T_Y_INC=T32 * 3 // 10),
}
SHAPES = {"32x32": (0x555, 32, 32), "32x8": (0x355, 32, 8), "8x32": (0x553, 8, 32)}
ADDR_CASES = [f"{c}:32x32" for c in ADDR] + ["s_step_0.3_from_0:32x8", "s_step_0.3_from_0:8x32", "wrap:32x8",
                                              "wrap:8x32"]


@test(requires=M.RAGE2DVD, cases=ADDR_CASES)
def rage2_tex_addr(t, case):
    """ARGB1555, texel u << 10 | v << 5; 64 x 32 pixels."""
    name, shape = case.split(":")
    tsp, w, h = SHAPES[shape]
    _draw(t, rows=32, st=ADDR[name], tex_size_pitch=tsp, offsets={5: TEX}, texel_code=3, cntl=CNTL_TEX | MIP_OFF,
          uploads=[(TEX, texel_bytes("1555", w, h, lambda u, v: (u << 10) | (v << 5)))])


# ---------------------------------------------------------------- mip map level

T64 = MAP >> 6                          # one texel of the 64 map (level 0)


def _mip_uploads():
    ups, offsets, off = [], {}, TEX
    for level in range(7):
        n = 64 >> level
        ups.append((off, texel_bytes("1555", n, n, lambda u, v, L=level: u | (v << 6) | (L << 12))))
        offsets[6 - level] = off
        off += max(n * n * 2, 0x1000)
    return ups, offsets


def _iso(r):
    return dict(S_XINC_START=int(T64 * r), T_Y_INC=int(T64 * r))


MIP = {f"iso_{r}": _iso(r) for r in (0.5, 0.9, 1.0, 1.1, 1.4, 1.42, 1.5, 2.0, 2.8, 2.9, 3.0, 4.0, 6.0, 8.0, 16.0,
                                     32.0, 64.0)}
MIP.update({
    "x4_y1": dict(S_XINC_START=4 * T64, T_Y_INC=T64),
    "x1_y4": dict(S_XINC_START=T64, T_Y_INC=4 * T64),
    "x4_y0": dict(S_XINC_START=4 * T64, T_Y_INC=0),
    "x0_y4": dict(S_XINC_START=0, T_Y_INC=4 * T64),
    "x3_y3_cross3": dict(S_XINC_START=3 * T64, T_Y_INC=3 * T64, S_Y_INC=3 * T64, T_XINC_START=3 * T64),
    "cross4_only": dict(S_Y_INC=4 * T64, T_XINC_START=4 * T64),
    "t_x4": dict(T_XINC_START=4 * T64, S_Y_INC=T64),
    "ramp": dict(S_XINC_START=T64 // 2, S_X_INC2=T64 // 8, T_Y_INC=T64 // 2),
})


@test(requires=M.RAGE2DVD, cases=list(MIP))
def rage2_tex_mip(t, case):
    """64 x 64 chain, 7 levels; point sampling, mip maps on; 64 x 32 pixels."""
    ups, offsets = _mip_uploads()
    _draw(t, rows=32, st=MIP[case], tex_size_pitch=0x666, offsets=offsets, texel_code=3, cntl=CNTL_TEX,
          uploads=ups)


# ---------------------------------------------------------------- level thresholds (run 20261216-143152 follow-up)
# The card took the next level from about 1.125 x 2^(L-1) level-0 texels a pixel (86Box: sqrt 2). Ramps
# whose step grows by a small X_INC2 along the span find the threshold to 1/256 texel; steep_x2's large
# X_INC2 tells which step a pixel's level uses (the one into it or out of it); the pairs tell how the
# four steps combine (largest, length of a vector, sum). All increments are multiples of 32 (the card
# drops the low 5 bits).

LOD = {
    "ramp_1": dict(S_XINC_START=T64, S_X_INC2=T64 // 256),
    "ramp_2": dict(S_XINC_START=2 * T64, S_X_INC2=T64 // 128),
    "ramp_4": dict(S_XINC_START=4 * T64, S_X_INC2=T64 // 64),
    "ramp_8": dict(S_XINC_START=8 * T64, S_X_INC2=T64 // 32),
    "ramp_1_t": dict(T_XINC_START=T64, T_X_INC2=T64 // 256),
    "ramp_1_rows": dict(T_Y_INC=T64, T_Y_INC2=T64 // 128),
    "steep_x2": dict(S_XINC_START=T64 // 2, S_X_INC2=T64 // 4),
    "sx1_tx1": dict(S_XINC_START=T64, T_XINC_START=T64),
    "sx1_sy1": dict(S_XINC_START=T64, S_Y_INC=T64),
    "sx1_ty1": dict(S_XINC_START=T64, T_Y_INC=T64),
    "sx0.85_tx0.85": dict(S_XINC_START=T64 * 85 // 100 & ~31, T_XINC_START=T64 * 85 // 100 & ~31),
    "sx0.6_ty0.6": dict(S_XINC_START=T64 * 6 // 10 & ~31, T_Y_INC=T64 * 6 // 10 & ~31),
    "sx1.1_neg": dict(S_START=MAP // 2, S_XINC_START=-(T64 * 11 // 10 & ~31)),
}


@test(requires=M.RAGE2DVD, cases=list(LOD))
def rage2_tex_lod(t, case):
    """64 x 64 chain as rage2_tex_mip, 64 x 32 pixels."""
    ups, offsets = _mip_uploads()
    _draw(t, rows=32, st=LOD[case], tex_size_pitch=0x666, offsets=offsets, texel_code=3, cntl=CNTL_TEX,
          uploads=ups)


# ---------------------------------------------------------------- palette through the DAC (run 20261216-143627 follow-up)
# TEX_PALETTE (0x37C, the Mac RAVE driver's way for chips it supports; it doesn't support 0x4755) had no
# effect in any case, and the colour drawn (0x9E44ED) didn't depend on the texel index either. ATI's
# Windows 9x driver (ATI3DCIF.DLL 4.10.2690) loads its texture palette through the DAC palette ports
# (yosemite-slop atirage/rage-pro-3d-registers.md, "Texture palette (and VQ codebook) loading"): index at
# block 0 + 0xC0, three data bytes at 0xC1 (R, G, B), with DAC_CNTL (0xC4) bit 8 set (8-bit DAC on mach64)
# and bit 11 cleared around the load. Each case reads the screen palette and DAC_CNTL first, loads (or
# not), draws the CL8 gradient, then writes the screen palette and DAC_CNTL back.

DAC_W_INDEX, DAC_DATA, DAC_R_INDEX, DAC_CNTL = 0xC0, 0xC1, 0xC3, 0xC4
DAC = {
    "windows": dict(set_bits=0x100, clear_bits=0x800, keep=False),
    "windows_kept_for_draw": dict(set_bits=0x100, clear_bits=0x800, keep=True),
    "bit8_only": dict(set_bits=0x100, clear_bits=0, keep=False),
    "cntl_untouched": dict(set_bits=0, clear_bits=0, keep=False),
    "no_load": None,
}


@test(requires=M.RAGE2DVD, cases=list(DAC))
def rage2_tex_dac(t, case):
    """16 x 16 CL8 gradient (texel 16v + u), 4 x 4 pixels a texel, palette loaded through the DAC ports."""
    texel = MAP >> 4
    _with_dac_palette(t, DAC[case], lambda: _draw(
        t, rows=64, st=dict(S_START=texel // 8, S_XINC_START=texel // 4, T_START=texel // 8, T_Y_INC=texel // 4),
        tex_size_pitch=0x444, offsets={4: TEX}, texel_code=2, cntl=CNTL_TEX | MIP_OFF,
        uploads=[(TEX, texel_bytes("cl8", 16, 16, lambda u, v: 16 * v + u))]))


def _with_dac_palette(t, how, draw):
    """Read the screen palette and DAC_CNTL, load PAL through the DAC ports as `how` says (None: no load),
    call draw(), then put the screen palette and DAC_CNTL back."""
    card = M.Card(t)
    card.engine_reset()

    def read_dac(w):
        cntl = w.b.read(card.regs + DAC_CNTL, 4)
        w.b.write(card.regs + DAC_R_INDEX, 0, 1)
        return cntl, [w.b.read(card.regs + DAC_DATA, 1) for _ in range(768)]

    (cntl0, screen), stuck = card.run(read_dac)
    if stuck is not None:
        t.result("DAC read", None, stuck=stuck)
        return
    cntl0, screen = cntl0.value, [r.value for r in screen]
    t.result("DAC before", {"DAC_CNTL": cntl0, "palette": screen})
    load_cntl = None if how is None else (cntl0 | how["set_bits"]) & ~how["clear_bits"]

    def load(w):
        if how is None:
            return
        w.b.write(card.regs + DAC_CNTL, load_cntl, 4)
        w.b.write(card.regs + DAC_W_INDEX, 0, 1)
        for rgb in PAL:
            for shift in (16, 8, 0):
                w.b.write(card.regs + DAC_DATA, (rgb >> shift) & 0xFF, 1)
        if not how["keep"]:
            w.b.write(card.regs + DAC_CNTL, cntl0, 4)

    def restore(w):
        w.b.write(card.regs + DAC_CNTL, cntl0, 4)
        w.b.write(card.regs + DAC_W_INDEX, 0, 1)
        for v in screen:
            w.b.write(card.regs + DAC_DATA, v, 1)

    try:
        _, stuck = card.run(load)
        t.result("loaded", None, stuck=stuck, dac_cntl_during_load=load_cntl)
        if stuck is None:
            draw()
    finally:
        card.run(restore)


# ---------------------------------------------------------------- where the 8-bit texels come from (run 20261216-144036 follow-up)
# Loaded through the DAC ports, the palette shows: every CL8 pixel drew entry 209 (0xD1) of the DAC (screen)
# palette, whatever the texture held (a gradient, or index 5 everywhere). So the card doesn't read our CL8
# texture where the 16-bit textures are read (TEX_k_OFF with k = log2 of the map's size). Here each of
# TEX_0_OFF..TEX_10_OFF points at its own 4 KB block filled with index 16k + 3, so the
# colour names the register; then every register points at the gradient. The palette is loaded the
# Windows way (DAC_CNTL bit 8 set, bit 11 cleared) for every case.

def _cl8_case(t, size_log2, offsets_marked, mip_off=True):
    n = 1 << size_log2
    texel = MAP >> size_log2
    if offsets_marked:
        uploads = [(TEX + 0x1000 * k, texel_bytes("cl8", 64, 64, lambda u, v, k=k: 16 * k + 3)) for k in range(11)]
        offsets = {k: TEX + 0x1000 * k for k in range(11)}
    else:
        uploads = [(TEX, texel_bytes("cl8", n, n, lambda u, v: (16 * v + u) & 0xFF))]
        offsets = {k: TEX for k in range(11)}
    _with_dac_palette(t, DAC["windows"], lambda: _draw(
        t, rows=64, st=dict(S_START=texel // 8, S_XINC_START=texel // 4, T_START=texel // 8, T_Y_INC=texel // 4),
        tex_size_pitch=size_log2 * 0x111, offsets=offsets, texel_code=2, cntl=CNTL_TEX | (MIP_OFF if mip_off else 0),
        uploads=uploads))


CL8 = {
    "offsets_marked_16": dict(size_log2=4, offsets_marked=True),
    "offsets_marked_32": dict(size_log2=5, offsets_marked=True),
    "offsets_marked_8": dict(size_log2=3, offsets_marked=True),
    "all_offsets_gradient_16": dict(size_log2=4, offsets_marked=False),
    "all_offsets_gradient_16_mip_on": dict(size_log2=4, offsets_marked=False, mip_off=False),
}


@test(requires=M.RAGE2DVD, cases=list(CL8))
def rage2_tex_cl8(t, case):
    """CL8 texels: which TEX_k_OFF the card reads, and whether sampling works when every one points at it."""
    _cl8_case(t, **CL8[case])


# ---------------------------------------------------------------- the Mac driver's palette sequence (follow-up)
# The Mac RAVE driver treats the plain RAGE II (chip code 0x205, 4754 rev 9Ah, the Beige G3's), the IIC and
# the LT alike (their streams are identical). Run through macrun with this card's DAC_CNTL (0x8701200A)
# and CONFIG_STAT0 (0x15) read back, it does (read-modify-write each time):
#   SetPtr:          CONFIG_STAT0 |= 0x20; DAC_CNTL |= 0xD00; 256 x TEX_PALETTE (index << 24 | RGB);
#                    DAC_CNTL and CONFIG_STAT0 put back
#   RenderStart and DrawTriTexture: DAC_CNTL |= 0xD00, the palette again, and the draw with DAC_CNTL bits
#                    8, 10 and 11 still set; RenderEnd: DAC_CNTL = original | 0x400.
# pcipoke's macrun conversion drops writes below 0x100, so the replay never set those bits. Cases: the
# palette through TEX_PALETTE as the driver loads it (with and without CONFIG_STAT0 bit 5), drawn with
# DAC_CNTL bits 8, 10, 11 set or not; and the palette through the DAC ports (as rage2_tex_dac) drawn with
# each of those bits set, to find the one that makes the texel's index count. After the load the DAC
# palette is read back, so it shows whether TEX_PALETTE writes land there. Every case restores the
# screen palette, DAC_CNTL and CONFIG_STAT0. CONFIG_STAT0 bit 5's meaning on this chip is unknown (the
# Mac driver doesn't support 0x4755); the low bits (memory type) are kept, and those cases run last.

CONFIG_STAT0 = 0xE4
MACPAL = {
    "dac_draw_d00": dict(via="dac", draw_bits=0xD00),
    "dac_draw_100": dict(via="dac", draw_bits=0x100),
    "dac_draw_400": dict(via="dac", draw_bits=0x400),
    "dac_draw_800": dict(via="dac", draw_bits=0x800),
    "tex_no_stat0": dict(via="tex", stat0=False, draw_bits=0xD00),
    "tex_no_stat0_draw_plain": dict(via="tex", stat0=False, draw_bits=0),
    "tex_full": dict(via="tex", stat0=True, draw_bits=0xD00),
    "tex_full_draw_plain": dict(via="tex", stat0=True, draw_bits=0),
}


@test(requires=M.RAGE2DVD, cases=list(MACPAL))
def rage2_tex_macpal(t, case):
    """16 x 16 CL8 gradient, 4 x 4 pixels a texel; palette and DAC_CNTL as the Mac driver handles them."""
    how = MACPAL[case]
    card = M.Card(t)
    card.engine_reset()

    def read_state(w):
        cntl, stat0 = w.b.read(card.regs + DAC_CNTL, 4), w.b.read(card.regs + CONFIG_STAT0, 4)
        w.b.write(card.regs + DAC_R_INDEX, 0, 1)
        return cntl, stat0, [w.b.read(card.regs + DAC_DATA, 1) for _ in range(768)]

    (cntl0, stat00, screen), stuck = card.run(read_state)
    if stuck is not None:
        t.result("state read", None, stuck=stuck)
        return
    cntl0, stat00, screen = cntl0.value, stat00.value, [r.value for r in screen]
    t.result("DAC before", {"DAC_CNTL": cntl0, "CONFIG_STAT0": stat00, "palette": screen})

    def load(w):
        if how["via"] == "dac":
            w.b.write(card.regs + DAC_CNTL, (cntl0 | 0x100) & ~0x800, 4)
            w.b.write(card.regs + DAC_W_INDEX, 0, 1)
            for rgb in PAL:
                for shift in (16, 8, 0):
                    w.b.write(card.regs + DAC_DATA, (rgb >> shift) & 0xFF, 1)
            w.b.write(card.regs + DAC_CNTL, cntl0, 4)
            return
        if how["stat0"]:
            w.b.write(card.regs + CONFIG_STAT0, stat00 | 0x20, 4)
        w.b.write(card.regs + DAC_CNTL, cntl0 | 0xD00, 4)
        w.reg(M.SCALE_3D_CNTL, M.SCALE_3D_SHADE)
        for i, rgb in enumerate(PAL):
            w.reg(TEX_PALETTE, (i << 24) | rgb)
        w.drain()
        w.b.write(card.regs + DAC_CNTL, cntl0, 4)
        if how["stat0"]:
            w.b.write(card.regs + CONFIG_STAT0, stat00, 4)

    def read_palette(w):
        w.b.write(card.regs + DAC_R_INDEX, 0, 1)
        return [w.b.read(card.regs + DAC_DATA, 1) for _ in range(768)]

    def set_cntl(value):
        return lambda w: w.b.write(card.regs + DAC_CNTL, value, 4)

    def restore(w):
        w.b.write(card.regs + DAC_CNTL, cntl0, 4)
        w.b.write(card.regs + CONFIG_STAT0, stat00, 4)
        w.b.write(card.regs + DAC_W_INDEX, 0, 1)
        for v in screen:
            w.b.write(card.regs + DAC_DATA, v, 1)

    texel = MAP >> 4
    try:
        _, stuck = card.run(load)
        t.result("loaded", None, stuck=stuck, via=how["via"], stat0=how.get("stat0"), draw_bits=how["draw_bits"])
        if stuck is not None:
            return
        after, _ = card.run(read_palette)
        t.result("palette after load", [r.value for r in after])
        card.run(set_cntl(cntl0 | how["draw_bits"]))
        _draw(t, rows=64, st=dict(S_START=texel // 8, S_XINC_START=texel // 4, T_START=texel // 8, T_Y_INC=texel // 4),
              tex_size_pitch=0x444, offsets={4: TEX}, texel_code=2, cntl=CNTL_TEX | MIP_OFF,
              uploads=[(TEX, texel_bytes("cl8", 16, 16, lambda u, v: 16 * v + u))])
    finally:
        card.run(restore)


# ---------------------------------------------------------------- part 2: filtering
# A 32 x 32 ARGB1555 texture whose red is 0 or 31 by u's parity, green by v's, blue where both are odd (so
# red reads the U weight, green the V weight, blue their product), alpha 1 everywhere unless a case says.
# Magnified 256 times onto a 256 x 256 ARGB8888 surface (S along X, T down the rows from 0), every 1/256
# of a texel in both directions shows. SCALE_3D_CNTL (86Box's names): bit 25 BILINEAR_TEX_EN (filter while
# magnifying), 27:26 TEX_BLEND_FCN (0 nearest, 1 the nearest texels of two levels blended, 2 bilinear, 3 the
# two-pass trilinear's pass), 28 TEX_AMASK_AEN, 29 TEX_AMASK_MODE, 30 TEX_MAP_AEN, 9 NEAREST_TEX_VIS.

BILINEAR, AMASK, MAP_AEN, NEAREST_VIS = 1 << 25, 1 << 28, 1 << 30, 1 << 9
CNTL_FILT = CNTL_TEX & ~NEAREST_VIS             # fcn 2, PIX_EXPAND; NEAREST_TEX_VIS per case


def blend_fcn(n):
    return n << 26


def checker(alpha=lambda u, v: 1):
    return lambda u, v: (alpha(u, v) << 15) | ((31 * (u & 1)) << 10) | ((31 * (v & 1)) << 5) | (31 * (u & v & 1))


FILT = {
    # magnified 256 x: every 1/256 texel along S (X) and T (rows), from the map's corner
    "mag_bilinear": dict(cntl=CNTL_FILT | MIP_OFF | BILINEAR, st=dict(S_XINC_START=T32 // 256, T_Y_INC=T32 // 256)),
    # the same 1024 x, a quarter texel from 0.375: are there more than 8 fraction bits?
    "mag_bilinear_fine": dict(cntl=CNTL_FILT | MIP_OFF | BILINEAR,
                              st=dict(S_START=T32 * 3 // 8, S_XINC_START=T32 // 1024, T_START=T32 * 3 // 8,
                                      T_Y_INC=T32 // 1024)),
    # magnified, no filter (control: where does the nearest texel change?)
    "mag_point": dict(cntl=CNTL_FILT | MIP_OFF, st=dict(S_XINC_START=T32 // 256, T_Y_INC=T32 // 256)),
    # TEX_BLEND_FCN 2 without BILINEAR_TEX_EN while magnifying (86Box: draws nothing)
    "mag_fcn2_only": dict(cntl=CNTL_FILT | MIP_OFF | blend_fcn(2), st=dict(S_XINC_START=T32 // 256, T_Y_INC=T32 // 256)),
    # minified (2 + 1/256 texels a pixel), TEX_BLEND_FCN 2, mip maps off: the fraction creeps 1/256 a pixel
    "min_fcn2": dict(cntl=CNTL_FILT | MIP_OFF | blend_fcn(2),
                     st=dict(S_XINC_START=2 * T32 + T32 // 256, T_Y_INC=2 * T32 + T32 // 256)),
    # minified the same with BILINEAR_TEX_EN only (filters only while magnifying?)
    "min_bilinear_only": dict(cntl=CNTL_FILT | MIP_OFF | BILINEAR,
                              st=dict(S_XINC_START=2 * T32 + T32 // 256, T_Y_INC=2 * T32 + T32 // 256)),
    # where filtering stops: BILINEAR_TEX_EN, point minification, the step rising from 0.875 to 1.375 texels
    # along the row (X_INC2 = 1/512 texel), T fixed half way down a texel
    "mag_to_min": dict(cntl=CNTL_FILT | MIP_OFF | BILINEAR, rows=4,
                       st=dict(S_XINC_START=T32 * 7 // 8, S_X_INC2=T32 // 512, T_START=T32 // 2)),
    # the alpha mask while filtering: alpha 1 on even u, 0 on odd; killed pixels keep the background
    "amask_bilinear_nearest_vis": dict(cntl=CNTL_FILT | MIP_OFF | BILINEAR | MAP_AEN | AMASK | NEAREST_VIS,
                                       st=dict(S_XINC_START=T32 // 256, T_Y_INC=T32 // 256), alpha="u_even"),
    "amask_bilinear": dict(cntl=CNTL_FILT | MIP_OFF | BILINEAR | MAP_AEN | AMASK,
                           st=dict(S_XINC_START=T32 // 256, T_Y_INC=T32 // 256), alpha="u_even"),
    # run 20261216-150641: nothing was killed above, but row 0 spans S 0..1 only, where the nearest texel is
    # always the even one. Two texels a row (128 pixels a texel) cross the odd texel's centre.
    "amask_bilinear_2texels_nearest_vis": dict(cntl=CNTL_FILT | MIP_OFF | BILINEAR | MAP_AEN | AMASK | NEAREST_VIS,
                                               st=dict(S_XINC_START=T32 // 128, T_Y_INC=T32 // 128), alpha="u_even"),
    "amask_bilinear_2texels": dict(cntl=CNTL_FILT | MIP_OFF | BILINEAR | MAP_AEN | AMASK,
                                   st=dict(S_XINC_START=T32 // 128, T_Y_INC=T32 // 128), alpha="u_even"),
    "amask_point_2texels": dict(cntl=CNTL_FILT | MIP_OFF | MAP_AEN | AMASK | NEAREST_VIS,
                                st=dict(S_XINC_START=T32 // 128, T_Y_INC=T32 // 128), alpha="u_even"),
}
MARKER = 0x00FF00FF


@test(requires=M.RAGE2DVD, cases=list(FILT))
def rage2_tex_filter(t, case):
    """32 x 32 parity checker (see above); 256 pixels wide."""
    c = FILT[case]
    alpha = (lambda u, v: 1 - (u & 1)) if c.get("alpha") == "u_even" else (lambda u, v: 1)
    _draw(t, rows=c.get("rows", 256), st=c["st"], tex_size_pitch=0x555, offsets={5: TEX}, texel_code=3,
          cntl=c["cntl"], uploads=[(TEX, texel_bytes("1555", 32, 32, checker(alpha)))], pitch=256,
          background=MARKER if c.get("alpha") else 0)


# Between mip levels: a 64 x 64 chain, each level flat: red 31 on even levels and 0 on odd ones, green 4L,
# blue 31 - 4L. The step rises from 1 to 9 texels along the row (X_INC2 = 1/32 texel), so red shows the
# weight between the two levels around the step and green which levels they are.

def _flat_mip_uploads(white=False):
    ups, offsets, off = [], {}, TEX
    for level in range(7):
        n = 64 >> level
        val = ((31 if level % 2 == 0 or white else 0) << 10) | ((4 * level) << 5) | (31 - 4 * level) | 0x8000
        ups.append((off, texel_bytes("1555", n, n, lambda u, v, x=val: x)))
        offsets[6 - level] = off
        off += max(n * n * 2, 0x1000)
    return ups, offsets


RAMP = dict(S_XINC_START=T64, S_X_INC2=T64 // 32)          # 1 -> 9 texels, 1/8 texel every 4 pixels
FINE = dict(S_XINC_START=T64, S_X_INC2=T64 // 256)         # 1 -> 2 texels, 1/8 texel every 32 pixels
# FCN 3 puts the distance to the other level in the texel's alpha (86Box); 3D writes alpha 0, so blend
# SRCALPHA / ZERO over black (out = T(texel, alpha), the measured product) and read it from the colour.
ALPHA_SHOW = (1 << 11) | (4 << 16)
MIPBLEND = {f"fcn{n}": dict(cntl=blend_fcn(n), st=RAMP) for n in range(4)}
MIPBLEND["fcn1_bilinear"] = dict(cntl=blend_fcn(1) | BILINEAR, st=RAMP)
MIPBLEND.update({
    "fcn1_fine": dict(cntl=blend_fcn(1), st=FINE),
    "fcn3_fine": dict(cntl=blend_fcn(3), st=FINE),
    "fcn3_alpha": dict(cntl=blend_fcn(3) | ALPHA_SHOW, st=RAMP, white=True),
    "fcn3_alpha_map_aen": dict(cntl=blend_fcn(3) | ALPHA_SHOW | MAP_AEN, st=RAMP, white=True),
    "fcn1_alpha_map_aen": dict(cntl=blend_fcn(1) | ALPHA_SHOW | MAP_AEN, st=RAMP, white=True),
})


@test(requires=M.RAGE2DVD, cases=list(MIPBLEND))
def rage2_tex_mipblend(t, case):
    """Flat-coloured 7-level chain, the step rising along the row; mip maps on; 256 x 4 pixels. The
    alpha cases use white levels (green still 4L), so red after the blend is T(255, alpha)."""
    c = MIPBLEND[case]
    ups, offsets = _flat_mip_uploads(white=c.get("white", False))
    _draw(t, rows=4, st=c["st"], tex_size_pitch=0x666, offsets=offsets, texel_code=3, cntl=CNTL_FILT | c["cntl"],
          uploads=ups, pitch=256)


# ---------------------------------------------------------------- 6d: low bits in S/T as the driver's streams have them
# 6c (rage2_tex_addr) found the span's increments used without their low 5 bits, from a clean START and clean
# row increments. In the macrun replay that rule fixes ptrprobe but makes multitex2 and tex worse, so the
# driver's streams use something these didn't: low bits in the row increments, in the second-order terms,
# a second trapezoid continuing from the first's accumulators, filtering with odd increments. One of each,
# with the 32 x 32 coordinate texture (point sampling) or the parity checker (bilinear), vertical edges.

ODD = T32 // 7 + 5                      # crosses each texel boundary a little early with its low bits, not without
SMALL_ODD = (T32 // 300) | 17           # a second-order term with low bits
STODD = {
    "span_odd": dict(st=dict(S_XINC_START=ODD, T_Y_INC=T32 // 4)),
    "rows_odd": dict(st=dict(S_XINC_START=T32 // 4, T_Y_INC=ODD)),
    "x2_odd": dict(st=dict(S_XINC_START=T32 // 10 & ~31, S_X_INC2=SMALL_ODD, T_Y_INC=T32 // 4)),
    "y2_odd": dict(st=dict(S_XINC_START=T32 // 4, T_Y_INC=T32 // 10 & ~31, T_Y_INC2=SMALL_ODD)),
    "xy2_odd": dict(st=dict(S_XINC_START=T32 // 10 & ~31, S_XY_INC2=SMALL_ODD, T_Y_INC=T32 // 4)),
    "two_traps_odd": dict(st=dict(S_XINC_START=ODD, T_Y_INC=ODD), rows=32, second_rows=32),
    "two_traps_clean": dict(st=dict(S_XINC_START=T32 * 3 // 10 & ~31, T_Y_INC=T32 * 3 // 10 & ~31), rows=32,
                            second_rows=32),
    # run 20261216-152459: the second trapezoid was scissored away (scissor and clear covered the first's
    # rows only, fixed since); these two repeat the pair. The second-order terms keep their low bits, so
    # a second trapezoid of a quadratic walk is the case the driver's streams depend on.
    "two_traps_y2_odd": dict(st=dict(S_XINC_START=T32 // 4, T_Y_INC=T32 // 10 & ~31, T_Y_INC2=SMALL_ODD), rows=32,
                             second_rows=32),
    "two_traps_xy2_odd": dict(st=dict(S_XINC_START=T32 // 10 & ~31, S_XY_INC2=SMALL_ODD, T_Y_INC=T32 // 4), rows=32,
                              second_rows=32),
    "bilinear_odd": dict(st=dict(S_XINC_START=T32 // 200 + 7, T_Y_INC=T32 // 200 + 7), bilinear=True),
    # run 20261216-152459 fitted first-order increments masked (low 5 bits dropped) and second-order terms
    # kept, but could not say when the mask applies. Each case below puts S or T just below the u = 1 or
    # v = 1 edge with only a second-order term (31) moving it, so the edge lands one pixel apart:
    # lowbits_x2 tells a mask at every step from once a row or at load; lowbits_y2 and lowbits_xy2 tell
    # a mask at load from at use.
    "lowbits_x2": dict(st=dict(S_START=T32 - 48000, S_X_INC2=31, S_Y_INC=160, T_Y_INC=T32 // 4)),
    "lowbits_y2": dict(st=dict(T_START=T32 - 48000, T_Y_INC2=31, T_XINC_START=160, S_XINC_START=T32 // 4)),
    "lowbits_xy2": dict(st=dict(S_START=T32 - 32032, S_XY_INC2=31, T_Y_INC=T32 // 4)),
    # right to left (DST_X_DIR clear, lead at the right): the increments still count from the lead?
    "span_odd_rtl": dict(st=dict(S_XINC_START=ODD, T_Y_INC=T32 // 4), rtl=True),
    "lowbits_x2_rtl": dict(st=dict(S_START=T32 - 48000, S_X_INC2=31, S_Y_INC=160, T_Y_INC=T32 // 4), rtl=True),
    # negative increments: low bits dropped (rounds down) or the magnitude's (rounds toward zero)?
    "span_neg_odd": dict(st=dict(S_START=T32 * 20, S_XINC_START=-ODD, T_Y_INC=T32 // 4)),
    "rows_neg_odd": dict(st=dict(S_XINC_START=T32 // 4, T_START=T32 * 20, T_Y_INC=-ODD)),
}


@test(requires=M.RAGE2DVD, cases=list(STODD))
def rage2_tex_st(t, case):
    """S/T with low bits set in one place at a time; 64 x 64 (bilinear: 256 x 256)."""
    c = STODD[case]
    if c.get("bilinear"):
        _draw(t, rows=256, st=c["st"], tex_size_pitch=0x555, offsets={5: TEX}, texel_code=3,
              cntl=CNTL_FILT | MIP_OFF | BILINEAR, uploads=[(TEX, texel_bytes("1555", 32, 32, checker()))], pitch=256)
        return
    _draw(t, rows=c.get("rows", 64), st=c["st"], tex_size_pitch=0x555, offsets={5: TEX}, texel_code=3,
          cntl=CNTL_TEX | MIP_OFF, uploads=[(TEX, texel_bytes("1555", 32, 32, lambda u, v: (u << 10) | (v << 5)))],
          second_rows=c.get("second_rows", 0), rtl=c.get("rtl", False))
