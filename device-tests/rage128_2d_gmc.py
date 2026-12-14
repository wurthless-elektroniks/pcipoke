"""Rage 128 GL 2D engine, engine probe plan step 1f: what a DP_GUI_MASTER_CNTL
(GMC) write loads.

Besides its DP_DATATYPE/DP_MIX fields, a GMC write loads other registers:
  bits 0-3   0 = load SRC/DST pitch and offset from DEFAULT_OFFSET/PITCH, and
             the source/destination scissors from DEFAULT_SC_BOTTOM_RIGHT
  bit 27     GMC_3D_FCN_EN: 0 clears SCALE_3D_FCN, Z_EN and STENCIL_EN (the
             manual)
  bits 28-30 CLR_CMP_CNTL_DIS, AUX_CLIP_DIS, WR_MSK_DIS
The emulation treats every one of them as a load at the time of the write;
the guide describes bits 28-30 differently (bit 28 clears only the compare
function fields, bit 30 also resets CLR_CMP_MSK; open question 9). The 3D
context copies DST_PITCH_OFFSET_C, DP_GUI_MASTER_CNTL_C, SC_TOP_LEFT_C and
SC_BOTTOM_RIGHT_C (0x1C80-0x1C8C) load their 2D twins too (Mac OS X depends on
it); whether 2D writes reach the copies, and whether the 3D register
protection (SCALE_3D_FN = 0) applies to them, isn't known. The aux scissors
(three rectangles under AUX_SC_CNTL) haven't been checked at all.

Expected values are the card's (CardGmc below), as found in run
20261214-082824:
  - bit 28 clears all of CLR_CMP_CNTL (CLR_CMP_SRC included) and nothing
    else; bit 29 clears the AUX_SC_CNTL enable bits (0, 2, 4), keeping the
    mode bits and the rectangles; bit 30 sets DP_WRITE_MASK and CLR_CMP_MASK
    to all ones (so the guide is right about bits 29 and 30, the emulation
    was right about bit 28 clearing the whole register, and nobody resets
    the compare mask from bit 28). Writes after the GMC take effect.
  - bit 27 clear clears MISC_3D_STATE_CNTL_REG SCALE_3D_FN (bits 9:8), as the
    manual says; Z_STEN_CNTL_C is left alone (where Z_EN and STENCIL_EN live
    isn't known).
  - bits 0-3 clear load from the defaults at the time of the write (a later
    change to a default doesn't show): DST/SRC offset and pitch, SC_LEFT and
    SC_TOP 0, and the scissor edges with all 14 bits of DEFAULT_SC_
    BOTTOM_RIGHT.
  - the _C copies load their twins with every side effect, DP_CNTL bits 0,
    1 and 15 included, whatever SCALE_3D_FN is, and read 0 (so whether 2D
    writes reach them needs a 3D draw to find out).
  - the aux scissors work as MAME had them: OR rectangles (mode 0) must hold
    the pixel, NAND rectangles (mode 1) must not, edges inclusive, on top of
    the main scissor. The rectangle registers keep 14 bits.
  - readback: MISC_3D_STATE_CNTL_REG keeps 0xC7FF73FF, Z_STEN_CNTL_C
    0x07777076.
  - every scissor edge (main, source, default, aux) is 14-bit signed:
    0x2000-0x3FFF are negative (run 20261214-084254).

Drawing cases use a 64x64-pixel 32 bpp surface at VRAM offset 0 (16 KiB;
r128_gmc_defaults_draw uses 32 KiB), prefilled with random bytes and read back
before drawing. Register cases leave the registers they touch at 0 or at the
default_state() values.

  r128_gmc_readback        which bits of the aux rectangle registers, the _C
                           copies, MISC_3D_STATE_CNTL_REG and Z_STEN_CNTL_C
                           read back
  r128_gmc_dis             bits 28-30 in every combination: the compare,
                           aux scissor and write mask registers before and
                           after the GMC write
  r128_gmc_dis_draw        the same state written before or after a GMC with
                           the bit set (or with it clear), then a fill
  r128_gmc_defaults        bits 0-3 one at a time: the loaded pitch, offset
                           and scissor registers; a 14-bit default scissor
  r128_gmc_defaults_draw   DEFAULT_OFFSET/PITCH/SC_BOTTOM_RIGHT changed after
                           the GMC: does the next fill see the change?
  r128_gmc_c_copies        each _C copy: its effect on the 2D registers, with
                           SCALE_3D_FN 0 and 2
  r128_gmc_3d_fcn          GMC bit 27 against MISC_3D_STATE_CNTL_REG and
                           Z_STEN_CNTL_C
  r128_gmc_aux             aux scissor fills: OR and NAND rectangles, edges,
                           empty rectangles, the main scissor on top
  r128_gmc_scissor_sign    scissor edges of 0x2000 and up: main, default,
                           source and aux scissors
"""
import importlib.util
import os

from pcipoke.testing import test


def _sibling(name):
    path = os.path.join(os.path.dirname(os.path.abspath(__file__)), name + ".py")
    spec = importlib.util.spec_from_file_location(f"pcipoke_dt_{name}", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


R = _sibling("_rage128")

RAGE128_GL = dict(vendor=0x1002, device=0x5245)
PITCH_PX = 64
ROWS = 64

# registers not in _rage128
AUX_RECT = [0x1664 + 0x10 * i for i in range(3)]          # LEFT, RIGHT, TOP, BOTTOM from each
AUX_NAMES = {base + 4 * k: f"AUX{i + 1}_SC_{side}" for i, base in enumerate(AUX_RECT)
             for k, side in enumerate(("LEFT", "RIGHT", "TOP", "BOTTOM"))}
DST_PITCH_OFFSET_C = 0x1C80
DP_GUI_MASTER_CNTL_C = 0x1C84
SC_TOP_LEFT_C = 0x1C88
SC_BOTTOM_RIGHT_C = 0x1C8C
Z_STEN_CNTL_C = 0x1C98
MISC_3D_STATE_CNTL_REG = 0x1CA0
SCALE_3D_FN_TEXTURE = 2 << 8        # MISC_3D_STATE_CNTL_REG 9:8: texture/shading
GMC_3D_FCN_EN = 1 << 27
GMC_LOAD_BITS = 0xF                 # bits 0-3 set: nothing loaded from the defaults
C_COPIES = {DST_PITCH_OFFSET_C: "DST_PITCH_OFFSET_C", DP_GUI_MASTER_CNTL_C: "DP_GUI_MASTER_CNTL_C",
            SC_TOP_LEFT_C: "SC_TOP_LEFT_C", SC_BOTTOM_RIGHT_C: "SC_BOTTOM_RIGHT_C"}
NAMES = dict(R.NAMES)
NAMES.update(AUX_NAMES)
NAMES.update(C_COPIES)
NAMES.update({Z_STEN_CNTL_C: "Z_STEN_CNTL_C", MISC_3D_STATE_CNTL_REG: "MISC_3D_STATE_CNTL_REG"})

DP_CNTL_KEEP = 0x000381FF           # the DP_CNTL bits a card keeps

# what a register reads back (masks measured by rage128_2d.py and by this
# file's r128_gmc_readback, or all 32 bits)
AUX_MASK = 0x3FFF
READ_MASK = {
    MISC_3D_STATE_CNTL_REG: 0xC7FF73FF, Z_STEN_CNTL_C: 0x07777076,
    DST_PITCH_OFFSET_C: 0, DP_GUI_MASTER_CNTL_C: 0, SC_TOP_LEFT_C: 0, SC_BOTTOM_RIGHT_C: 0,
    R.DST_OFFSET: 0x03FFFFF0, R.DST_PITCH: 0x000703FF, R.SC_LEFT: 0x3FFF, R.SC_TOP: 0x3FFF,
    R.SC_RIGHT: 0x3FFF, R.SC_BOTTOM: 0x3FFF, R.SRC_SC_RIGHT: 0x3FFF, R.SRC_SC_BOTTOM: 0x3FFF,
    R.DP_DATATYPE: 0xE0030F0F, R.DP_MIX: 0x00FF0700, R.DP_CNTL: 0x000381FF, R.CLR_CMP_CNTL: 0x03000707,
    R.AUX_SC_CNTL: 0x3F, R.DP_GUI_MASTER_CNTL: 0x7FFFFFFF,
}


def setup(t):
    if R.init_ok(t):
        R.Rage128(t.rig, t.device).engine_reset()


def _s16(v):
    v &= 0xFFFF
    return v - 0x10000 if v & 0x8000 else v


def sc14(v):
    """A scissor edge as the card uses it: 14-bit signed."""
    v &= 0x3FFF
    return v - 0x4000 if v & 0x2000 else v


# ------------------------------------------------------------ the card's GMC

class CardGmc:
    """The register state a GMC write touches, as the card keeps it. Values
    are what the registers read back (READ_MASK applied when read)."""

    REGS = (R.DST_OFFSET, R.DST_PITCH, R.SRC_OFFSET, R.SRC_PITCH, R.SC_LEFT, R.SC_TOP, R.SC_RIGHT,
            R.SC_BOTTOM, R.SRC_SC_RIGHT, R.SRC_SC_BOTTOM, R.DP_DATATYPE, R.DP_MIX, R.DP_CNTL,
            R.CLR_CMP_CNTL, R.CLR_CMP_MASK, R.CLR_CMP_CLR_SRC, R.CLR_CMP_CLR_DST, R.AUX_SC_CNTL,
            R.DP_WRITE_MASK, R.DP_GUI_MASTER_CNTL, R.DEFAULT_OFFSET, R.DEFAULT_PITCH,
            R.DEFAULT_SC_BOTTOM_RIGHT) + tuple(AUX_NAMES)

    def __init__(self, values):
        self.v = dict(values)

    def read(self, reg):
        return self.v[reg] & READ_MASK.get(reg, 0xFFFFFFFF)

    def gmc(self, g, plain=True):
        v = self.v
        v[R.DP_GUI_MASTER_CNTL] = g
        v[R.DP_DATATYPE] = ((v[R.DP_DATATYPE] & ~0xC0030F0F) | ((g >> 8) & 0xF) | ((g >> 4) & 0xF) << 8
                            | ((g >> 12) & 3) << 16 | ((g >> 14) & 1) << 30 | ((g >> 15) & 1) << 31)
        v[R.DP_MIX] = (v[R.DP_MIX] & ~0x00FF0700) | ((g >> 24) & 7) << 8 | ((g >> 16) & 0xFF) << 16
        if g & R.GMC_CLR_CMP_CNTL_DIS:
            v[R.CLR_CMP_CNTL] = 0
        if g & R.GMC_AUX_CLIP_DIS:
            v[R.AUX_SC_CNTL] &= ~0x15
        if g & R.GMC_WR_MSK_DIS:
            v[R.DP_WRITE_MASK] = 0xFFFFFFFF
            v[R.CLR_CMP_MASK] = 0xFFFFFFFF
        if not g & GMC_3D_FCN_EN and MISC_3D_STATE_CNTL_REG in v:
            v[MISC_3D_STATE_CNTL_REG] &= ~0x300
        ofs = v[R.DEFAULT_OFFSET] & 0x03FFFFFF
        pitch = v[R.DEFAULT_PITCH] & 0x3FF
        br = v[R.DEFAULT_SC_BOTTOM_RIGHT]
        if not g & R.GMC_SRC_PITCH_OFFSET_CNTL:
            v[R.SRC_OFFSET], v[R.SRC_PITCH] = ofs, pitch
        if not g & R.GMC_DST_PITCH_OFFSET_CNTL:
            v[R.DST_OFFSET] = ofs
            v[R.DST_PITCH] = (v[R.DST_PITCH] & 0x70000) | pitch
        if not g & R.GMC_SRC_CLIPPING:
            v[R.SRC_SC_RIGHT], v[R.SRC_SC_BOTTOM] = br & 0x3FFF, (br >> 16) & 0x3FFF
        if not g & R.GMC_DST_CLIPPING:
            v[R.SC_LEFT] = v[R.SC_TOP] = 0
            v[R.SC_RIGHT], v[R.SC_BOTTOM] = br & 0x3FFF, (br >> 16) & 0x3FFF
        if plain:
            v[R.DP_CNTL] |= R.DST_X_LEFT_TO_RIGHT | R.DST_Y_TOP_TO_BOTTOM | R.POLY_LINE

    def gmc_read(self):
        """The GMC as read: its own bits 30:27 and 3:0, the rest from
        DP_DATATYPE and DP_MIX (rage128_2d.py r128_gmc_alias)."""
        g, dt, mix = self.v[R.DP_GUI_MASTER_CNTL], self.v[R.DP_DATATYPE], self.v[R.DP_MIX]
        return ((g & 0x7800000F) | ((dt >> 8) & 0xF) << 4 | (dt & 0xF) << 8 | ((dt >> 16) & 3) << 12
                | ((dt >> 30) & 1) << 14 | ((dt >> 31) & 1) << 15 | ((mix >> 16) & 0xFF) << 16
                | ((mix >> 8) & 7) << 24)


def _read_regs(card, b, regs):
    return {reg: b.read32(card.regs + reg) for reg in regs}


def _state_writes(state):
    return [(reg, val) for reg, val in state.items()]


# ------------------------------------------------------------ register readback

READBACK_CASES = list(AUX_NAMES.values()) + list(C_COPIES.values()) + ["MISC_3D_STATE_CNTL_REG", "Z_STEN_CNTL_C"]
BY_NAME = {name: reg for reg, name in NAMES.items()}


@test(requires=RAGE128_GL, cases=READBACK_CASES, seed=1)
def r128_gmc_readback(t, case):
    """Write 0, all ones and two random values to one register and read it
    back. Expected: the card (the aux rectangles keep 14 bits, the _C copies
    read 0, READ_MASK for the 3D registers). The _C copies load their 2D
    twins too; the register is left at 0, then default_state() restores the
    2D state. Values are logged as results whatever happens."""
    card = R.card_for(t)
    reg = BY_NAME[case]
    values = [0, 0xFFFFFFFF, t.rng.getrandbits(32), t.rng.getrandbits(32)]
    with t.rig.batch() as b:
        reads = []
        for v in values:
            card.queue_writes(b, [(reg, v)])
            card.wait_idle(b)
            reads.append(b.read32(card.regs + reg))
        card.queue_writes(b, [(reg, 0)] + card.default_state(6))
        card.wait_idle(b)
    mask = AUX_MASK if reg in AUX_NAMES else READ_MASK.get(reg, 0xFFFFFFFF)
    for v, r in zip(values, reads):
        t.check(f"{case} after writing {v:#010x}", expected=v & mask, actual=r.value)
    t.result("read back", [r.value for r in reads], written=values)


# ------------------------------------------------------------ bits 28-30, registers

DIS_COMBOS = {"none": 0, "b28": 1 << 28, "b29": 1 << 29, "b30": 1 << 30, "b28-29": 3 << 28,
              "b28-30": 5 << 28, "b29-30": 6 << 28, "all": 7 << 28}
DIS_REGS = (R.CLR_CMP_CNTL, R.CLR_CMP_MASK, R.CLR_CMP_CLR_SRC, R.CLR_CMP_CLR_DST, R.AUX_SC_CNTL,
            R.DP_WRITE_MASK) + tuple(AUX_NAMES)


def _dis_state(rng):
    st = {R.CLR_CMP_CNTL: rng.getrandbits(32) & 0x03000707 | 0x0400,     # never all zero
          R.CLR_CMP_MASK: rng.getrandbits(32), R.CLR_CMP_CLR_SRC: rng.getrandbits(32),
          R.CLR_CMP_CLR_DST: rng.getrandbits(32), R.AUX_SC_CNTL: rng.getrandbits(6) | 1,
          R.DP_WRITE_MASK: rng.getrandbits(32)}
    for reg in AUX_NAMES:
        st[reg] = rng.randrange(0, 0x2000)
    return st


@test(requires=RAGE128_GL, cases=list(DIS_COMBOS), seed=1)
def r128_gmc_dis(t, case):
    """Bits 28-30 of a GMC write in every combination (bits 0-3 set, so
    nothing else loads). The compare registers, AUX_SC_CNTL, the aux
    rectangles and DP_WRITE_MASK are set to random values and read; then the
    GMC is written and they are read again. Expected after: the card (bit
    28: CLR_CMP_CNTL 0; bit 29: AUX_SC_CNTL enable bits 0; bit 30:
    DP_WRITE_MASK and CLR_CMP_MASK all ones; everything else as before)."""
    card = R.card_for(t)
    st = _dis_state(t.rng)
    g = R.gmc(6, flags=DIS_COMBOS[case] | GMC_LOAD_BITS)
    with t.rig.batch() as b:
        card.queue_writes(b, _state_writes(st))
        card.wait_idle(b)
        before = _read_regs(card, b, DIS_REGS)
        card.queue_writes(b, [(R.DP_GUI_MASTER_CNTL, g)])
        card.wait_idle(b)
        after = _read_regs(card, b, DIS_REGS)
        card.queue_writes(b, card.default_state(6))
        card.wait_idle(b)
    before = {reg: r.value for reg, r in before.items()}
    after = {reg: r.value for reg, r in after.items()}
    m = CardGmc(before)
    for reg in CardGmc.REGS:
        m.v.setdefault(reg, 0)
    m.gmc(g)
    inputs = dict(gmc=g)
    for reg in DIS_REGS:
        t.check(f"{NAMES[reg]} after the GMC", expected=m.v[reg] & READ_MASK.get(reg, 0xFFFFFFFF),
                actual=after[reg], inputs=dict(inputs, before=before[reg]))
    t.result("registers", {NAMES[reg]: (before[reg], after[reg]) for reg in DIS_REGS}, gmc=g)


# ------------------------------------------------------------ drawing helpers

def _prefill(rng, rows=ROWS, two=None):
    if two:
        return b"".join(rng.choice(two).to_bytes(4, "little") for _ in range(PITCH_PX * rows))
    return bytes(rng.getrandbits(8) for _ in range(PITCH_PX * 4 * rows))


def _draw(t, card, prefill, writes):
    """Write prefill at offset 0, read it back (it must match), run
    default_state() for 32 bpp at pitch 64 plus writes, wait, flush, read the
    surface back."""
    t.rig.write_block(card.vram, prefill, 4)
    back = t.rig.read_block(card.vram, len(prefill), 4)
    if back != prefill:
        bad = sum(1 for o in range(0, len(prefill), 4) if back[o:o + 4] != prefill[o:o + 4])
        raise RuntimeError(f"VRAM didn't hold the prefill: {bad} dwords differ")
    with t.rig.batch() as b:
        card.queue_writes(b, card.default_state(6, PITCH_PX, 0) + writes)
    card.finish()
    t.stream_note("image", format="argb8888", pitch=PITCH_PX * 4)
    return t.rig.read_block(card.vram, len(prefill), 4)


def _fill(x, y, w, h, colour):
    return [(R.DP_BRUSH_FRGD_CLR, colour), (R.DP_CNTL, R.DST_X_LEFT_TO_RIGHT | R.DST_Y_TOP_TO_BOTTOM),
            (R.DST_Y_X, y << 16 | x), (R.DST_WIDTH_HEIGHT, w << 16 | h)]


def aux_pass(cntl, rects, x, y):
    """The aux scissor test (as MAME's clip_test() has it): rects are
    (l, r, t, b), 14-bit signed."""
    if not cntl & 0x15:
        return True
    any_or = or_hit = False
    for i, (l, r, tp, bt) in enumerate(rects):
        if not cntl >> (2 * i) & 1:
            continue
        inside = sc14(l) <= x <= sc14(r) and sc14(tp) <= y <= sc14(bt)
        if cntl >> (2 * i + 1) & 1:
            if inside:
                return False
        else:
            any_or = True
            or_hit |= inside
    return not any_or or or_hit


def model_fill(surface, x, y, w, h, colour, clip=(0, 0, 0x1FFF, 0x1FFF), mask=0xFFFFFFFF, cmp=None,
               aux=None):
    """The card's PATCOPY solid fill into a Surface. clip = the main scissor
    as written (14-bit signed edges); cmp = (CLR_CMP_CNTL, mask, src colour,
    dst colour); aux = (AUX_SC_CNTL, [3 rects])."""
    left, top, right, bottom = (sc14(e) for e in clip)
    for yy in range(y, y + h):
        for xx in range(x, x + w):
            if not (left <= xx <= right and top <= yy <= bottom) or xx < 0 or yy < 0:
                continue
            if aux and not aux_pass(aux[0], aux[1], xx, yy):
                continue
            o = yy * surface.pitch + xx * surface.bpp
            if o + surface.bpp > len(surface.data):
                continue
            d = surface.get(xx, yy)
            if cmp and not R.compare_pass(cmp[0], cmp[1], cmp[2], cmp[3], 0xFFFFFFFF, d, 4):
                continue
            surface.set(xx, yy, (colour & mask) | (d & ~mask))


def _check(t, expected, actual, inputs):
    R.check_pixels(t, expected, actual, inputs)


# ------------------------------------------------------------ bits 28-30, drawing

DIS_DRAW_CASES = [f"{what}-{when}" for what in ("wmask", "cmp", "aux") for when in ("after", "before", "keep")]
DIS_DRAW_CASES += ["cmpmask-b28", "cmpmask-b30"]


@test(requires=RAGE128_GL, cases=DIS_DRAW_CASES, seed=1)
def r128_gmc_dis_draw(t, case):
    """A fill of (8, 8)-(55, 55) after a GMC with one of bits 28-30, the
    state written WHEN: after the GMC, before it (bit set), or before it with
    the bit clear (keep). wmask: a random DP_WRITE_MASK (bit 30); cmp: a
    destination compare (equal to one colour of a two-colour prefill, bit
    28); aux: rectangle 1 OR (bit 29). cmpmask-b28/-b30: a destination compare
    with CLR_CMP_MASK 0x00FFFF00 written before a GMC with bit 28 or 30 only,
    then CLR_CMP_CNTL written after it: which bit resets the mask shows in
    which pixels pass. Expected: the card (loads at the GMC write; bit 30
    resets the mask, bit 28 doesn't)."""
    card = R.card_for(t)
    rng = t.rng
    what, when = case.split("-")
    colour = R.random_colour(rng, 4)
    base_flags = R.GMC_DEFAULT_FLAGS & ~(R.GMC_CLR_CMP_CNTL_DIS | R.GMC_AUX_CLIP_DIS | R.GMC_WR_MSK_DIS)
    a = R.random_colour(rng, 4)
    # cmpmask: the second colour differs from the first only outside the mask
    # 0x00FFFF00, so it passes the compare only if the mask is still in force
    b2 = a ^ 0xFF0000FF if what == "cmpmask" else R.random_colour(rng, 4)
    prefill = _prefill(rng, two=(a, b2)) if what in ("cmp", "cmpmask") else _prefill(rng)
    state, bit, model = [], 0, {}
    if what == "wmask":
        m = rng.getrandbits(32)
        state, bit = [(R.DP_WRITE_MASK, m)], R.GMC_WR_MSK_DIS
        model = dict(mask=m)
    elif what == "cmp":
        cntl = R.CMP_EQ << 8 | R.CLR_CMP_SRC_DEST
        state = [(R.CLR_CMP_CLR_DST, a), (R.CLR_CMP_MASK, 0xFFFFFFFF), (R.CLR_CMP_CNTL, cntl)]
        bit, model = R.GMC_CLR_CMP_CNTL_DIS, dict(cmp=(cntl, 0xFFFFFFFF, 0, a))
    elif what == "aux":
        rect = (20, 40, 16, 44)
        state = [(AUX_RECT[0] + 4 * k, v) for k, v in enumerate(rect)] + [(R.AUX_SC_CNTL, 1)]
        bit, model = R.GMC_AUX_CLIP_DIS, dict(aux=(1, [rect, (0, 0, 0, 0), (0, 0, 0, 0)]))
    if what == "cmpmask":
        cntl = R.CMP_EQ << 8 | R.CLR_CMP_SRC_DEST
        bit = R.GMC_CLR_CMP_CNTL_DIS if when == "b28" else R.GMC_WR_MSK_DIS
        g = R.gmc(6, flags=base_flags | bit)
        writes = [(R.CLR_CMP_MASK, 0x00FFFF00), (R.DP_GUI_MASTER_CNTL, g), (R.CLR_CMP_CLR_DST, a),
                  (R.CLR_CMP_CNTL, cntl)]
        mask_after = 0xFFFFFFFF if bit == R.GMC_WR_MSK_DIS else 0x00FFFF00
        model = dict(cmp=(cntl, mask_after, 0, a))
    elif when == "after":
        writes = [(R.DP_GUI_MASTER_CNTL, R.gmc(6, flags=base_flags | bit))] + state
    elif when == "before":
        writes = state + [(R.DP_GUI_MASTER_CNTL, R.gmc(6, flags=base_flags | bit))]
        model = {}
    else:
        writes = state + [(R.DP_GUI_MASTER_CNTL, R.gmc(6, flags=base_flags))]
    writes = writes + _fill(8, 8, 48, 48, colour)
    actual = _draw(t, card, prefill, writes)
    exp = R.Surface(prefill, PITCH_PX * 4, 4)
    model_fill(exp, 8, 8, 48, 48, colour, **model)
    _check(t, exp, actual, dict(case=case, colour=colour))


# ------------------------------------------------------------ bits 0-3, registers

DEFAULTS_CASES = ["none", "b0", "b1", "b2", "b3", "all", "wide-sc", "wide-sc-b2"]


def _defaults_state(rng, wide=False):
    """Explicit SRC/DST state (B) and defaults (A), within the bits that read back."""
    st = {R.DST_OFFSET: rng.randrange(0, 0x400000) << 4, R.DST_PITCH: rng.randrange(1, 0x400),
          R.SRC_OFFSET: rng.randrange(0, 0x200000) << 5, R.SRC_PITCH: rng.randrange(1, 0x400),
          R.SC_LEFT: rng.randrange(1, 0x1000), R.SC_TOP: rng.randrange(1, 0x1000),
          R.SC_RIGHT: rng.randrange(0x1000, 0x2000), R.SC_BOTTOM: rng.randrange(0x1000, 0x2000),
          R.SRC_SC_RIGHT: rng.randrange(1, 0x2000), R.SRC_SC_BOTTOM: rng.randrange(1, 0x2000)}
    right, bottom = (rng.randrange(0x2000, 0x3FFF), rng.randrange(0x2000, 0x3FFF)) if wide else \
        (rng.randrange(1, 0x2000), rng.randrange(1, 0x2000))
    defaults = {R.DEFAULT_OFFSET: rng.randrange(0, 0x400000) << 4, R.DEFAULT_PITCH: rng.randrange(1, 0x400),
                R.DEFAULT_SC_BOTTOM_RIGHT: bottom << 16 | right}
    return st, defaults


@test(requires=RAGE128_GL, cases=DEFAULTS_CASES, seed=1)
def r128_gmc_defaults(t, case):
    """GMC bits 0-3. The explicit source/destination offset, pitch and
    scissor registers and the DEFAULT_* registers are set to different random
    values; then a GMC with bits 0-3 as the case says (none clear, bN only
    bit N clear, all clear) is written and the registers read. wide-sc: all
    clear, DEFAULT_SC_BOTTOM_RIGHT with 14-bit values (0x2000-0x3FFE); -b2
    with only the source scissor loaded. Expected: the card (each clear bit
    loads from the defaults, scissors all 14 bits)."""
    card = R.card_for(t)
    wide = case.startswith("wide")
    st, defaults = _defaults_state(t.rng, wide)
    clear = {"none": 0, "b0": 1, "b1": 2, "b2": 4, "b3": 8, "all": 0xF, "wide-sc": 0xF, "wide-sc-b2": 4}[case]
    g = R.gmc(6, flags=R.GMC_DEFAULT_FLAGS | (0xF & ~clear))
    regs = tuple(st) + tuple(defaults)
    with t.rig.batch() as b:
        card.queue_writes(b, _state_writes(defaults) + _state_writes(st))
        card.wait_idle(b)
        before = _read_regs(card, b, regs)
        card.queue_writes(b, [(R.DP_GUI_MASTER_CNTL, g)])
        card.wait_idle(b)
        after = _read_regs(card, b, regs)
        card.queue_writes(b, card.default_state(6))
        card.wait_idle(b)
    before = {reg: r.value for reg, r in before.items()}
    after = {reg: r.value for reg, r in after.items()}
    m = CardGmc({reg: 0 for reg in CardGmc.REGS})
    m.v.update(st)
    m.v.update(defaults)
    m.gmc(g)
    for reg in regs:
        t.check(f"{NAMES[reg]} after the GMC", expected=m.read(reg), actual=after[reg],
                inputs=dict(gmc=g, before=before[reg]))
    t.result("registers", {NAMES[reg]: (before[reg], after[reg]) for reg in regs}, gmc=g)


# ------------------------------------------------------------ bits 0-3, drawing

@test(requires=RAGE128_GL, cases=["offset", "pitch", "scissor", "src-offset"], seed=1)
def r128_gmc_defaults_draw(t, case):
    """Is a GMC's default load a load at the write or a live link? A GMC
    (loading everything from the defaults) is written, then one default
    changes: offset: DEFAULT_OFFSET 0 -> 0x4000 (a fill lands in the first or
    second 16 KiB); pitch: DEFAULT_PITCH 8 -> 4 (64 or 32 pixels); scissor:
    DEFAULT_SC_BOTTOM_RIGHT (0x1FFF, 0x1FFF) -> (30, 30) (clipped or not);
    src-offset: a blit (SRCCOPY) with DEFAULT_OFFSET 0 -> 0x4000 between the
    GMC and the blit (which half the source comes from). Expected: the card
    (loads at the write: the change doesn't show)."""
    card = R.card_for(t)
    rng = t.rng
    colour = R.random_colour(rng, 4)
    prefill = _prefill(rng, rows=2 * ROWS)          # 32 KiB: offsets 0 and 0x4000
    g = R.gmc(6)
    writes = [(R.DP_GUI_MASTER_CNTL, g)]
    exp = R.Surface(prefill, PITCH_PX * 4, 4)
    if case == "offset":
        writes += [(R.DEFAULT_OFFSET, 0x4000)] + _fill(4, 4, 20, 10, colour)
        model_fill(exp, 4, 4, 20, 10, colour)
    elif case == "pitch":
        writes += [(R.DEFAULT_PITCH, 4)] + _fill(4, 4, 20, 10, colour)
        model_fill(exp, 4, 4, 20, 10, colour)
    elif case == "scissor":
        writes += [(R.DEFAULT_SC_BOTTOM_RIGHT, 30 << 16 | 30)] + _fill(4, 4, 50, 50, colour)
        model_fill(exp, 4, 4, 50, 50, colour)
    else:
        g = R.gmc(6, rop=R.ROP_SRCCOPY)
        writes = [(R.DP_GUI_MASTER_CNTL, g), (R.DEFAULT_OFFSET, 0x4000),
                  (R.DP_CNTL, R.DST_X_LEFT_TO_RIGHT | R.DST_Y_TOP_TO_BOTTOM), (R.SRC_Y_X, 70 << 16 | 2),
                  (R.DST_Y_X, 10 << 16 | 10), (R.DST_WIDTH_HEIGHT, 16 << 16 | 8)]
        src = R.Surface(prefill, PITCH_PX * 4, 4)
        for yy in range(8):
            for xx in range(16):
                exp.set(10 + xx, 10 + yy, src.get(2 + xx, 70 + yy))
    actual = _draw(t, card, prefill, writes)
    _check(t, exp, actual, dict(case=case, colour=colour))


# ------------------------------------------------------------ the _C copies

C_CASES = [f"{name}-{fn}" for name in ("dst_pitch_offset", "gmc", "sc_top_left", "sc_bottom_right")
           for fn in ("fn0", "fn2")] + ["gmc-dis-fn0"]


@test(requires=RAGE128_GL, cases=C_CASES, seed=1)
def r128_gmc_c_copies(t, case):
    """The 3D context copies of four 2D registers, with MISC_3D_STATE_CNTL_REG
    SCALE_3D_FN 0 (fn0, the 3D register protection on, per the manual) or 2.
    REG-fnN: the 2D state is set to random values, then a random value goes
    to REG_C; the _C register and its twins are read (DST_OFFSET/DST_PITCH;
    GMC, DP_DATATYPE, DP_MIX and DP_CNTL; SC_LEFT/SC_TOP; SC_RIGHT/
    SC_BOTTOM). The GMC value keeps bits 0-3 and 28-30 set, so no loads.
    gmc-dis-fn0: DP_GUI_MASTER_CNTL_C with bits 28-30 set: are the compare,
    aux and write mask registers loaded as by a plain GMC? Expected: the
    card (the copy loads its twin with every side effect, DP_CNTL bits 0, 1
    and 15 included; the _C registers read 0)."""
    card = R.card_for(t)
    rng = t.rng
    name, fn = case.rsplit("-", 1)
    misc = (rng.getrandbits(32) & ~0x300 & 0x00FFFFFF) | (SCALE_3D_FN_TEXTURE if fn == "fn2" else 0)
    twins = {"dst_pitch_offset": (DST_PITCH_OFFSET_C, (R.DST_OFFSET, R.DST_PITCH)),
             "gmc": (DP_GUI_MASTER_CNTL_C, (R.DP_GUI_MASTER_CNTL, R.DP_DATATYPE, R.DP_MIX, R.DP_CNTL)),
             "sc_top_left": (SC_TOP_LEFT_C, (R.SC_LEFT, R.SC_TOP)),
             "sc_bottom_right": (SC_BOTTOM_RIGHT_C, (R.SC_RIGHT, R.SC_BOTTOM)),
             "gmc-dis": (DP_GUI_MASTER_CNTL_C, DIS_REGS)}
    st, _ = _defaults_state(rng)
    st[R.DP_CNTL] = rng.getrandbits(32) & DP_CNTL_KEEP
    dis = _dis_state(rng)
    m = CardGmc({reg: 0 for reg in CardGmc.REGS})
    m.gmc(R.gmc(6))                     # default_state()'s GMC, then the random state
    m.v.update(st)
    m.v.update(dis)
    pre = card.default_state(6) + [(MISC_3D_STATE_CNTL_REG, misc)] + _state_writes(st) + _state_writes(dis)
    inputs = dict(misc=misc)

    creg, regs = twins[name]
    if name == "dst_pitch_offset":
        val = rng.getrandbits(32) & 0x7FFFFFFF
        m.v[R.DST_OFFSET] = (val & 0x1FFFFF) << 5
        m.v[R.DST_PITCH] = (m.v[R.DST_PITCH] & 0x70000) | (val >> 21) & 0x3FF
    elif name == "gmc":
        val = rng.getrandbits(32) | 0x7000000F
        m.gmc(val)
    elif name == "gmc-dis":
        val = R.gmc(6, flags=0x7000000F)
        m.gmc(val)
    elif name == "sc_top_left":
        val = rng.getrandbits(32) & 0x0FFF0FFF
        m.v[R.SC_TOP], m.v[R.SC_LEFT] = val >> 16, val & 0xFFFF
    else:
        val = rng.getrandbits(32) & 0x1FFF1FFF
        m.v[R.SC_BOTTOM], m.v[R.SC_RIGHT] = val >> 16, val & 0xFFFF
    with t.rig.batch() as b:
        card.queue_writes(b, pre + [(creg, val)])
        card.wait_idle(b)
        reads = _read_regs(card, b, (creg,) + tuple(regs))
        card.queue_writes(b, [(MISC_3D_STATE_CNTL_REG, 0)] + card.default_state(6))
        card.wait_idle(b)
    inputs.update(written=val)
    t.check(f"{C_COPIES[creg]} read back", expected=0, actual=reads[creg].value, inputs=inputs)
    for reg in regs:
        exp = m.gmc_read() if reg == R.DP_GUI_MASTER_CNTL else m.read(reg)
        t.check(f"{NAMES[reg]} after {C_COPIES[creg]}", expected=exp, actual=reads[reg].value, inputs=inputs)
    t.result("registers", {NAMES[reg]: r.value for reg, r in reads.items()}, **inputs)



# ------------------------------------------------------------ GMC bit 27

@test(requires=RAGE128_GL, cases=["clear-0", "clear-1", "set-0", "set-1"], seed=1)
def r128_gmc_3d_fcn(t, case):
    """GMC_3D_FCN_EN (bit 27). MISC_3D_STATE_CNTL_REG gets SCALE_3D_FN 2 and
    random other bits, Z_STEN_CNTL_C a random value; then a GMC with bit 27
    clear or set (bits 0-3 and 28-30 set, so nothing else loads); both are
    read back. The manual: a 0 clears SCALE_3D_FN, Z_EN and STENCIL_EN.
    Expected: the card (bit 27 clear clears SCALE_3D_FN; Z_STEN_CNTL_C
    doesn't change)."""
    card = R.card_for(t)
    rng = t.rng
    misc = (rng.getrandbits(32) & ~0x300) | SCALE_3D_FN_TEXTURE
    zs = rng.getrandbits(32)
    g = R.gmc(6, flags=0x7000000F | (GMC_3D_FCN_EN if case.startswith("set") else 0))
    with t.rig.batch() as b:
        card.queue_writes(b, [(MISC_3D_STATE_CNTL_REG, misc), (Z_STEN_CNTL_C, zs)])
        card.wait_idle(b)
        before = _read_regs(card, b, (MISC_3D_STATE_CNTL_REG, Z_STEN_CNTL_C))
        card.queue_writes(b, [(R.DP_GUI_MASTER_CNTL, g)])
        card.wait_idle(b)
        after = _read_regs(card, b, (MISC_3D_STATE_CNTL_REG, Z_STEN_CNTL_C))
        card.queue_writes(b, [(MISC_3D_STATE_CNTL_REG, 0), (Z_STEN_CNTL_C, 0)] + card.default_state(6))
        card.wait_idle(b)
    for reg in (MISC_3D_STATE_CNTL_REG, Z_STEN_CNTL_C):
        exp = before[reg].value
        if reg == MISC_3D_STATE_CNTL_REG and not g & GMC_3D_FCN_EN:
            exp &= ~0x300
        t.check(f"{NAMES[reg]} after the GMC", expected=exp, actual=after[reg].value,
                inputs=dict(gmc=g, written=misc if reg == MISC_3D_STATE_CNTL_REG else zs))
    t.result("registers", {NAMES[reg]: (before[reg].value, after[reg].value)
                           for reg in (MISC_3D_STATE_CNTL_REG, Z_STEN_CNTL_C)}, gmc=g)


# ------------------------------------------------------------ aux scissors

AUX_CASES = ["or1", "nand1", "or12", "or1-nand2", "or123", "nand12", "edges", "empty", "main"]
AUX_CASES += [f"rand{i}" for i in range(12)]


def _rand_rect(rng):
    l, r = sorted(rng.sample(range(64), 2))
    tp, bt = sorted(rng.sample(range(64), 2))
    return (l, r, tp, bt)


@test(requires=RAGE128_GL, cases=AUX_CASES, seed=1)
def r128_gmc_aux(t, case):
    """The aux scissors: a solid fill of the whole 64x64 surface under
    AUX_SC_CNTL and three rectangles (LEFT, RIGHT, TOP, BOTTOM). or1/nand1:
    rectangle 1 alone in OR or NAND mode; or12, or123: several OR
    rectangles; or1-nand2: an OR rectangle with a NAND hole; nand12: two
    holes; edges: 1-pixel-wide rectangles on the surface edges; empty:
    LEFT > RIGHT; main: OR rectangle larger than a main scissor; randN:
    random rectangles and AUX_SC_CNTL. Disabled rectangles hold random
    values. Expected: the card (aux_pass(), as MAME has it)."""
    card = R.card_for(t)
    rng = t.rng
    rects = [_rand_rect(rng) for _ in range(3)]
    clip = (0, 0, 0x1FFF, 0x1FFF)
    cntl = {"or1": 0x01, "nand1": 0x03, "or12": 0x05, "or1-nand2": 0x0D, "or123": 0x15, "nand12": 0x0F,
            "edges": 0x15, "empty": 0x01, "main": 0x01}.get(case)
    if case == "edges":
        rects = [(0, 0, 0, 63), (63, 63, 0, 63), (0, 63, 63, 63)]
    elif case == "empty":
        rects[0] = (40, 20, 10, 50)
    elif case == "main":
        rects[0] = (5, 60, 5, 60)
        clip = (20, 15, 40, 50)
    elif case.startswith("rand"):
        cntl = rng.getrandbits(6)
    colour = R.random_colour(rng, 4)
    prefill = _prefill(rng)
    flags = R.GMC_CLR_CMP_CNTL_DIS | R.GMC_WR_MSK_DIS | (R.GMC_DST_CLIPPING if case == "main" else 0)
    writes = [(R.DP_GUI_MASTER_CNTL, R.gmc(6, flags=flags))]
    if case == "main":
        writes += [(R.SC_TOP_LEFT, clip[1] << 16 | clip[0]), (R.SC_BOTTOM_RIGHT, clip[3] << 16 | clip[2])]
    for i, rect in enumerate(rects):
        writes += [(AUX_RECT[i] + 4 * k, v) for k, v in enumerate(rect)]
    writes += [(R.AUX_SC_CNTL, cntl)] + _fill(0, 0, 64, 64, colour)
    actual = _draw(t, card, prefill, writes)
    exp = R.Surface(prefill, PITCH_PX * 4, 4)
    model_fill(exp, 0, 0, 64, 64, colour, clip=clip, aux=(cntl, rects))
    _check(t, exp, actual, dict(aux_sc_cntl=cntl, rects=rects, clip=clip))


# ------------------------------------------------------------ scissor signs

SIGN_CASES = ["right-1fff", "right-2000", "right-3fff", "left-3ff0", "bottom-3fff", "default-3fff",
              "default-2000", "src-3fff", "aux-or-3fff", "aux-nand-neg"]


@test(requires=RAGE128_GL, cases=SIGN_CASES, seed=1)
def r128_gmc_scissor_sign(t, case):
    """Scissor edges with bit 13 set. A fill of (4, 4)-(59, 59) under: right-N
    SC_RIGHT = N (written through SC_BOTTOM_RIGHT with bottom 63); left-3ff0
    SC_LEFT = 0x3FF0; bottom-3fff SC_BOTTOM = 0x3FFF; default-N
    DEFAULT_SC_BOTTOM_RIGHT = N in both halves, loaded by the GMC; src-3fff a
    blit with SRC_SC_BOTTOM_RIGHT = (0x3FFF, 0x3FFF); aux-or-3fff an OR
    rectangle (0, 0x3FFF, 0, 63); aux-nand-neg a NAND rectangle (0x3FF0,
    0x3FFF, 0x3FF0, 0x3FFF). Expected: the card (every edge 14-bit signed,
    0x2000-0x3FFF negative): right-1fff, left-3ff0 and aux-nand-neg draw the
    whole fill, the others nothing."""
    card = R.card_for(t)
    rng = t.rng
    colour = R.random_colour(rng, 4)
    prefill = _prefill(rng)
    exp = R.Surface(prefill, PITCH_PX * 4, 4)
    flags = R.GMC_DEFAULT_FLAGS
    kind, val = case.rsplit("-", 1)
    val = int(val, 16) if kind != "aux-nand" else None
    clip = (0, 0, 0x1FFF, 0x1FFF)
    after, aux = [], None
    if kind in ("right", "left", "bottom"):
        flags |= R.GMC_DST_CLIPPING
        clip = {"right": (0, 0, val, 63), "left": (val, 0, 63, 63), "bottom": (0, 0, 63, val)}[kind]
        after = [(R.SC_TOP_LEFT, clip[1] << 16 | clip[0]), (R.SC_BOTTOM_RIGHT, clip[3] << 16 | clip[2])]
    elif kind == "default":
        after = []
        pre = [(R.DEFAULT_SC_BOTTOM_RIGHT, val << 16 | val)]
        clip = (0, 0, val, val)
    elif kind in ("aux-or", "aux-nand"):
        flags &= ~R.GMC_AUX_CLIP_DIS
        rect, cntl = ((0, 0x3FFF, 0, 63), 0x01) if kind == "aux-or" else ((0x3FF0, 0x3FFF, 0x3FF0, 0x3FFF), 0x03)
        after = [(AUX_RECT[0] + 4 * k, v) for k, v in enumerate(rect)] + [(R.AUX_SC_CNTL, cntl)]
        aux = (cntl, [rect, (0, 0, 0, 0), (0, 0, 0, 0)])
    if kind == "src":
        g = R.gmc(6, rop=R.ROP_SRCCOPY, flags=flags | R.GMC_SRC_CLIPPING)
        writes = [(R.DP_GUI_MASTER_CNTL, g), (R.SRC_SC_BOTTOM_RIGHT, 0x3FFF3FFF),
                  (R.DP_CNTL, R.DST_X_LEFT_TO_RIGHT | R.DST_Y_TOP_TO_BOTTOM), (R.SRC_Y_X, 40 << 16 | 2),
                  (R.DST_Y_X, 4 << 16 | 4), (R.DST_WIDTH_HEIGHT, 20 << 16 | 10)]
        # the source scissor clips the source position: with right = -1 every
        # source pixel is outside, so nothing is copied
    else:
        writes = (pre if kind == "default" else []) + [(R.DP_GUI_MASTER_CNTL, R.gmc(6, flags=flags))] + after
        writes += _fill(4, 4, 56, 56, colour)
        model_fill(exp, 4, 4, 56, 56, colour, clip=clip, aux=aux)
    actual = _draw(t, card, prefill, writes)
    _check(t, exp, actual, dict(case=case, colour=colour))
