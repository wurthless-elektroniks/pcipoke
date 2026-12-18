"""RAGE II family: which palette entry a CL8 texture draws while DAC_CNTL bit 11 is clear.

Without DAC_CNTL bit 11 every CL8 texel draws one fixed entry of the DAC (screen) palette, whatever the
texture holds. rage2_tex.py measured entry 209 on the RAGE II+DVD (1 with bit 10 alone) and 0 on the PCI
RAGE IIC. The macrun texcomp pixtype 3/4 and tex cl5/cl6 replays on the II+DVD (runs 20261218-095051 ..
-095224, MACRUN_DAC) drew entry 128 instead. Those streams draw with Z on, dither on, blend ZERO /
INV_SRC_COLOR (SCALE_3D_CNTL 0x01180A85), a 64 x 64 map at TEX_6_OFF, an ARGB1555 destination and
CLR_CMP_MASK 0xFFFFFF, where rage2_tex drew none of these. This suite starts from rage2_tex's draw and
changes one of them at a time, then all together. Log-only; tools/rage2_cl8_fixed_report.py RUN.

The palette is loaded through the DAC ports (8-bit, DAC_CNTL bit 8 set, bit 11 clear, then DAC_CNTL put
back) with entry i = ((i & 31) << 3, (i >> 5) << 5, 0x5A), so an ARGB8888 or ARGB1555 pixel gives its
entry back: i = R5 | (G5 >> 2) << 5 (or from 255 - the pixel where the blend inverts it over white).
The screen palette, DAC_CNTL and the DAC's pixel mask (DAC_MASK, block 0 + 0xC2, the VGA PEL mask) are read
first and put back after each case. The BIOS POST never writes the mask, so it keeps a power-up value; the
mask_* cases set it before the draw, to test whether the fixed entry is the mask (an index ANDed with it).
"""
import collections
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

SURF, PITCH, ROWS = 0x200000, 64, 16
TEX, ZBUF = 0x300000, 0x280000
TEX_PALETTE, Z_CNTL, Z_OFF_PITCH, CLR_CMP_MASK = 0x37C, 0x14C, 0x148, 0x304
DAC_W_INDEX, DAC_DATA, DAC_MASK, DAC_R_INDEX, DAC_CNTL = 0xC0, 0xC1, 0xC2, 0xC3, 0xC4
DAC_8BIT, DAC_CL8_INDEX = 0x100, 0x800
PAL = [(((i & 31) << 3) << 16) | (((i >> 5) << 5) << 8) | 0x5A for i in range(256)]
CNTL_TEX = 0x01000281                   # rage2_tex: fcn 2, PIX_EXPAND, NEAREST_TEX_VIS, MIP_MAP_DISABLE
MACRUN_CNTL = 0x01180A85                # the texcomp streams' textured draw
DITHER = 0x4
ST = ("S_X_INC2", "S_Y_INC2", "S_XY_INC2", "S_XINC_START", "S_Y_INC", "S_START",
      "T_X_INC2", "T_Y_INC2", "T_XY_INC2", "T_XINC_START", "T_Y_INC", "T_START")


def blend(src, dst):
    return (1 << 11) | (src << 16) | (dst << 19)


# Z: 0x111 (as the streams: Z on, test "less", write) over a Z buffer of 0xFFFF with Z_START 0.
MACRUN = dict(cntl=MACRUN_CNTL, white=True, map=6, z=0x111, dst=3, cmp_mask=0xFFFFFF)
CASES = {
    "base": {},
    "bit11": dict(bit11=True),
    "dither": dict(cntl=CNTL_TEX | DITHER),
    "blend_srcalpha": dict(cntl=CNTL_TEX | blend(4, 5)),
    "blend_zero_invsrc": dict(cntl=CNTL_TEX | blend(0, 3), white=True),
    "map64": dict(map=6),
    "z_on": dict(z=0x111),
    "dst1555": dict(dst=3),
    "cmp_mask": dict(cmp_mask=0xFFFFFF),
    "macrun_cntl": dict(cntl=MACRUN_CNTL, white=True),
    "macrun_all": MACRUN,
    "macrun_all_bit11": dict(MACRUN, bit11=True),
    "macrun_all_no_z": dict(MACRUN, z=None),
    "macrun_all_map16": dict(MACRUN, map=4),
    "mask_ff": dict(mask=0xFF),
    "mask_00": dict(mask=0x00),
    "mask_5a": dict(mask=0x5A),
    "mask_a5": dict(mask=0xA5),
    "mask_ff_bit11": dict(mask=0xFF, bit11=True),
    "mask_0f_bit11": dict(mask=0x0F, bit11=True),
    "mask_5a_bit10": dict(mask=0x5A, bit10=True),
}


def setup(t):
    """Engine reset only (no VRAM access): also what the runner reruns after a hang."""
    init = t.boot.get(t.device.name, {}).get("gu_init") if t.device else None
    if init and init["ok"]:
        M.Card(t).engine_reset()


def decode(pixel, dst, inverted):
    """The palette entry a pixel shows (see the module docstring)."""
    if dst == 3:
        r, g = (pixel >> 10) & 31, (pixel >> 5) & 31
        if inverted:
            r, g = 31 - r, 31 - g
        return r | ((g >> 2) << 5)
    r, g = (pixel >> 16) & 255, (pixel >> 8) & 255
    if inverted:
        r, g = 255 - r, 255 - g
    return (r >> 3) | ((g >> 5) << 5)


@test(requires=M.RAGE2, cases=list(CASES))
def rage2_cl8_fixed(t, case):
    """A CL8 trapezoid, palette loaded through the DAC ports; see the module docstring."""
    c = dict(dict(cntl=CNTL_TEX, white=False, map=4, z=None, dst=6, cmp_mask=None, bit11=False, bit10=False,
                  mask=None), **CASES[case])
    size = 1 << c["map"]
    texels = bytes((u * 7 + v * 13) & 0xFF for v in range(size) for u in range(size))
    bpp = 2 if c["dst"] == 3 else 4
    background = (0x7FFF if bpp == 2 else 0x00FFFFFF) if c["white"] else 0
    full = 1 << 26
    st = {n: 0 for n in ST}
    st.update(S_START=full // 8, S_XINC_START=full // PITCH, T_START=full // 8, T_Y_INC=full // ROWS)
    t.result("setup", dict(c, texture_size=size, background=background, palette="i = ((i & 31) << 3, (i >> 5) << 5, 0x5A)"))
    card = M.Card(t)
    card.engine_reset()

    def read_dac(w):
        cntl = w.b.read(card.regs + DAC_CNTL, 4)
        mask = w.b.read(card.regs + DAC_MASK, 1)
        w.b.write(card.regs + DAC_R_INDEX, 0, 1)
        return cntl, mask, [w.b.read(card.regs + DAC_DATA, 1) for _ in range(768)]

    (cntl0, mask0, screen), stuck = card.run(read_dac)
    if stuck is not None:
        t.result("DAC read", None, stuck=stuck)
        return
    cntl0, mask0, screen = cntl0.value, mask0.value, [r.value for r in screen]
    t.result("DAC before", {"DAC_CNTL": cntl0, "DAC_MASK": mask0, "entries_0_1_128_209": [screen[0:3], screen[3:6], screen[384:387],
                                                                         screen[627:630]]})

    def prep(w):
        M.base_state(w)
        pix = M.PIX_2D_16 if bpp == 2 else M.PIX_2D_32
        M.fill(w, SURF, PITCH, pix, lr(0, PITCH - 1), tb(0, ROWS - 1), 0, 0, PITCH, ROWS, background)
        M.fill(w, ZBUF, PITCH, M.PIX_2D_16, lr(0, PITCH - 1), tb(0, ROWS - 1), 0, 0, PITCH, ROWS, 0xFFFF)
        w.drain()
        w.b.write_block(card.ap + TEX, texels, 4)
        w.b.write(card.regs + DAC_CNTL, (cntl0 | DAC_8BIT) & ~DAC_CL8_INDEX, 4)
        w.b.write(card.regs + DAC_W_INDEX, 0, 1)
        for rgb in PAL:
            for shift in (16, 8, 0):
                w.b.write(card.regs + DAC_DATA, (rgb >> shift) & 0xFF, 1)
        w.b.write(card.regs + DAC_CNTL, cntl0 | (DAC_CL8_INDEX if c["bit11"] else 0) | (0x400 if c["bit10"] else 0), 4)
        if c["mask"] is not None:
            w.b.write(card.regs + DAC_MASK, c["mask"], 1)
        w.drain()

    def draw(w):
        M.trap_state(w, SURF, PITCH, lr(0, PITCH - 1), tb(0, ROWS - 1))
        w.regs_(((M.DP_PIX_WIDTH, (2 << 28) | (M.PIX_3D_DRIVER & 0x0FFFFFF0) | c["dst"]),
                 (M.DP_WRITE_MASK, 0xFFFFFFFF), (M.SCALE_3D_CNTL, c["cntl"]),
                 (M.TEX_SIZE_PITCH, c["map"] | (c["map"] << 4) | (c["map"] << 8)),
                 (M.TEX_0_OFF + 4 * c["map"], TEX)))
        if c["cmp_mask"] is not None:
            w.reg(CLR_CMP_MASK, c["cmp_mask"])
        if c["z"] is not None:
            w.regs_(((Z_OFF_PITCH, M.off_pitch(ZBUF, PITCH)), (Z_CNTL, c["z"])))
        cntl_d = M.DST_X_DIR | M.DST_Y_DIR | M.DST_LAST_PEL | M.TRAIL_X_DIR | M.TRAP_FILL_DIR
        w.regs_([(M.SRC_HEIGHT1, 0), (M.DST_BRES_ERR, 0xFFFFFFFF), (M.DST_BRES_INC, 0),
                 (M.DST_BRES_DEC, 0xFFFFFFFE), (M.DST_CNTL, cntl_d), (M.DST_Y_X_ALIAS, yx(0, 0))]
                + [(getattr(M, n), v & 0xFFFFFFFF) for n, v in st.items()]
                + [(M.RED_START, 0), (M.GREEN_START, 0), (M.BLUE_START, 0), (M.ALPHA_START, 0xFF0000),
                   (M.Z_START, 0), (M.Z_X_INC, 0), (M.Z_Y_INC, 0),
                   (M.DST_CNTL, cntl_d), (M.TRAIL_BRES_ERR, 0xFFFFFFFF), (M.TRAIL_BRES_INC, 0),
                   (M.TRAIL_BRES_DEC, 0xFFFFFFFE),
                   (M.DST_BRES_LNTH, M.LOAD_TRAIL | (PITCH << 16) | M.DRAW_TRAP | ROWS)])
        w.drain()
        w.regs_(((Z_CNTL, 0), (CLR_CMP_MASK, 0)))

    def restore(w):
        w.b.write(card.regs + DAC_CNTL, cntl0, 4)
        w.b.write(card.regs + DAC_MASK, mask0, 1)
        w.b.write(card.regs + DAC_W_INDEX, 0, 1)
        for v in screen:
            w.b.write(card.regs + DAC_DATA, v, 1)

    try:
        _, stuck = card.run(prep)
        t.result("prepared", None, stuck=stuck)
        if stuck is not None:
            return
        _, stuck = card.run(draw)
        t.result("drawn", None, stuck=stuck)
        if stuck is not None:
            return
        data = t.rig.read_block(card.ap + SURF, PITCH * ROWS * bpp, 4)
        t.save("drawn.zlib", zlib.compress(data, 6))
        px = struct.unpack(f"<{PITCH * ROWS}{'H' if bpp == 2 else 'I'}", data)
        changed = [p for p in px if p != background]
        entries = collections.Counter(decode(p, c["dst"], c["white"]) for p in changed)
        t.result("entries", {"pixels": len(px), "changed": len(changed), "distinct": len(entries),
                             "commonest": [[e, n] for e, n in entries.most_common(8)]})
    finally:
        card.run(restore)
