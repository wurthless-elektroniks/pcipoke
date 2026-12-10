"""Rage 128 GL 2D engine through direct register writes (engine probe plan,
step 0d and the start of step 1).

The first accesses to the FIFO'd GUI registers (0x1400 and up). Everything
skips unless _boot.py's Open Firmware replay checked out. Before each test,
setup() gives the engine a GUI soft reset the way XFree86's r128 driver does
(_rage128.Rage128.engine_reset); every case then writes all the 2D state it
depends on.

Expected values are what MAME's atirage128 does (yosemite-slop,
src/devices/bus/pci/rage128.cpp); a mismatch is a fact about the card to take
back into MAME. Tests that only characterise say so.

  r128_engine_reset      soft reset: engine idle afterwards, clocks and
                         GEN_RESET_CNTL restored, which 2D registers it clears
  r128_2d_reg_readback   which bits of the plain 2D state registers read back
  r128_gmc_alias         whether DP_GUI_MASTER_CNTL aliases DP_DATATYPE/DP_MIX
  r128_solid_fill        solid PATCOPY rectangles in 8, 15, 16 and 32 bpp,
                         both size triggers, against a pixel model; DST_X/DST_Y after
  r128_fill_offset       where DEFAULT_OFFSET and DST_PITCH_OFFSET's offset
                         field put a fill (their units)

Fills use DEFAULT_OFFSET 0 (the CRTC's scanout, which the firmware left
blanked), except in r128_fill_offset, so that they don't depend on the
offset units r128_fill_offset is there to find.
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
PITCH_PX = 1024                     # 8 pixels per DEFAULT_PITCH unit -> 128


def _init_ok(t):
    init = t.boot.get(t.device.name, {}).get("r128_init") if t.device else None
    return bool(init and init["ok"])


def _card(t):
    if not _init_ok(t):
        t.skip("_boot.py's Rage 128 init didn't run or didn't check out")
    return R.Rage128(t.rig, t.device)


def setup(t):
    # Runs before each test's first case and after a recovery. A skip here would
    # be logged as an error, so an unprepared card is left for the cases to skip.
    if _init_ok(t):
        t.r128_reset = R.Rage128(t.rig, t.device).engine_reset()


def _rng_colour(rng, bpp):
    """A colour whose pixel bytes aren't all equal (so a pixel can't match the
    prefill or the colour of a neighbouring byte offset by chance as easily)."""
    while True:
        c = rng.getrandbits(32)
        b = (c & ((1 << (8 * bpp)) - 1)).to_bytes(bpp, "little")
        if bpp == 1 or len(set(b)) > 1:
            return c


def _diff_box(expected, actual, base, pitch_bytes, bpp):
    """Differing pixels as (count, left, top, right, bottom) in pixel coordinates."""
    n, box = 0, None
    for i in range(0, min(len(expected), len(actual)), bpp):
        if expected[i:i + bpp] != actual[i:i + bpp]:
            n += 1
            y, x = divmod(base + i, pitch_bytes)
            x //= bpp
            box = (x, y, x, y) if box is None else (min(box[0], x), min(box[1], y), max(box[2], x), max(box[3], y))
    return (n,) + (box or ())


# ------------------------------------------------------------ soft reset

# Non-default 2D state written before the reset. The GMC goes first, with bits
# 3:0 set so that it loads no defaults over what follows.
_GMC_PROBE = R.gmc(6, flags=0xF)
_DP_MIX_PROBE = (R.ROP_PATCOPY << 16) | (R.SRC_SOURCE_MEMORY << 8)
RESET_WRITES = [
    (R.DP_GUI_MASTER_CNTL, _GMC_PROBE),
    (R.DEFAULT_OFFSET, 0x0012_3400),
    (R.DEFAULT_PITCH, 0x55),
    (R.DEFAULT_SC_BOTTOM_RIGHT, 0x0123_0456),
    (R.SC_TOP_LEFT, 0x0010_0020),
    (R.SC_BOTTOM_RIGHT, 0x0100_0200),
    (R.DST_PITCH_OFFSET, (0x40 << 21) | 0x800),
    (R.DST_Y_X, 0x0030_0040),
    (R.DP_CNTL, 0),
    (R.DP_DATATYPE, R.dp_datatype(6)),
    (R.DP_MIX, _DP_MIX_PROBE),
    (R.DP_BRUSH_FRGD_CLR, 0x1234_5678),
    (R.DP_WRITE_MASK, 0x00FF_00FF),
    (R.CLR_CMP_CNTL, 0x0100_0004),
    (R.AUX_SC_CNTL, 0x1),
]

# (register, expected before the reset, expected after it).
# Hardware (runs 20261209-074208 and -074531): the soft reset changes no
# register that reads back, the separate scissor and destination registers
# included. MAME's gui_reset() clears the scissors (to 0/0x1fff), GMC,
# DP_DATATYPE, DP_MIX, destination offset/pitch and position, and sets DP_CNTL
# to 3. SC_TOP_LEFT, SC_BOTTOM_RIGHT, DST_PITCH_OFFSET and DST_Y_X read 0 even
# straight after a write (MAME reads them back); they are write-only aliases
# that split as MAME splits them (DST_PITCH_OFFSET: offset field in 32-byte
# units, pitch in bits 30:21).
RESET_READS = [
    (R.DP_GUI_MASTER_CNTL, _GMC_PROBE, _GMC_PROBE),
    (R.DEFAULT_OFFSET, 0x0012_3400, 0x0012_3400),
    (R.DEFAULT_PITCH, 0x55, 0x55),
    (R.DEFAULT_SC_BOTTOM_RIGHT, 0x0123_0456, 0x0123_0456),
    (R.SC_TOP_LEFT, 0, 0),
    (R.SC_BOTTOM_RIGHT, 0, 0),
    (R.DST_PITCH_OFFSET, 0, 0),
    (R.DST_Y_X, 0, 0),
    (R.SC_LEFT, 0x20, 0x20),
    (R.SC_TOP, 0x10, 0x10),
    (R.SC_RIGHT, 0x200, 0x200),
    (R.SC_BOTTOM, 0x100, 0x100),
    (R.DST_OFFSET, 0x800 << 5, 0x800 << 5),
    (R.DST_PITCH, 0x40, 0x40),
    (R.DST_X, 0x40, 0x40),
    (R.DST_Y, 0x30, 0x30),
    (R.DP_CNTL, 0, 0),
    (R.DP_DATATYPE, R.dp_datatype(6), R.dp_datatype(6)),
    (R.DP_MIX, _DP_MIX_PROBE, _DP_MIX_PROBE),
    (R.DP_BRUSH_FRGD_CLR, 0x1234_5678, 0x1234_5678),
    (R.DP_WRITE_MASK, 0x00FF_00FF, 0x00FF_00FF),
    (R.CLR_CMP_CNTL, 0x0100_0004, 0x0100_0004),
    (R.AUX_SC_CNTL, 0x1, 0x1),
]


@test(requires=RAGE128_GL)
def r128_engine_reset(t):
    """GUI soft reset (GEN_RESET_CNTL SOFT_RESET_GUI), XFree86-style. Checks:
    the engine is idle with an empty FIFO afterwards; SOFT_RESET_GUI reads back
    as written; MCLK_CNTL and GEN_RESET_CNTL are restored. Then, with the 2D
    registers loaded with non-default values (RESET_WRITES), what they read
    before and after the reset (RESET_READS)."""
    card = _card(t)
    seen = getattr(t, "r128_reset", None) or card.engine_reset()
    print(f"      after setup()'s reset: GEN_RESET_CNTL {seen['gen_reset_cntl']:#010x}, "
          f"MCLK_CNTL {seen['mclk_cntl']:#010x}, CLOCK_CNTL_INDEX {seen['clock_cntl_index']:#04x}, "
          f"GUI_STAT {seen['gui_stat']:#010x}, PC_NGUI_CTLSTAT {seen['pc_flush']:#010x}")

    with t.rig.batch() as b:
        card.queue_writes(b, RESET_WRITES)
        card.wait_idle(b)
        before = [b.read32(card.regs + reg) for reg, _, _ in RESET_READS]
    for (reg, value, _), r in zip(RESET_READS, before):
        t.check(f"{R.NAMES[reg]} before the reset", expected=value, actual=r.value)
    print("      before the reset: " + ", ".join(f"{R.NAMES[reg]} {r.value:#x}"
                                                 for (reg, _, _), r in zip(RESET_READS, before)))

    seen = card.engine_reset()
    t.note(f"engine_reset saw {', '.join(f'{k} {v:#x}' for k, v in seen.items())}")
    t.check("GUI_STAT idle, FIFO empty", expected=R.FIFO_EMPTY, actual=seen["gui_stat"],
            mask=R.GUI_ACTIVE | R.GUI_FIFOCNT)
    t.check("PC_NGUI_CTLSTAT busy after the flush", expected=0, actual=seen["pc_flush"], mask=R.PC_BUSY)
    t.check("GEN_RESET_CNTL during the reset", expected=seen["gen_reset_cntl"] | R.SOFT_RESET_GUI,
            actual=seen["gen_in_reset"])
    t.check("GEN_RESET_CNTL after the reset", expected=seen["gen_reset_cntl"] & ~R.SOFT_RESET_GUI,
            actual=seen["gen_out_of_reset"])
    t.check("GEN_RESET_CNTL restored", expected=seen["gen_reset_cntl"], actual=card.r(R.GEN_RESET_CNTL))
    t.check("MCLK_CNTL restored", expected=seen["mclk_cntl"], actual=card.pll_r(R.PLL_MCLK_CNTL))

    with t.rig.batch() as b:
        after = [b.read32(card.regs + reg) for reg, _, _ in RESET_READS]
    for (reg, _, expected), r in zip(RESET_READS, after):
        t.check(f"{R.NAMES[reg]} after the reset", expected=expected, actual=r.value)
    print("      after the reset:  " + ", ".join(f"{R.NAMES[reg]} {r.value:#x}"
                                                 for (reg, _, _), r in zip(RESET_READS, after)))


# ------------------------------------------------------------ register readback

# Plain 2D state registers (writing them starts nothing) and the bits that
# read back. Hardware (run 20261209-074531, all-ones and random values); MAME
# keeps all 32 bits except where noted.
#   SC_TOP_LEFT, SC_BOTTOM_RIGHT, DST_Y_X, DST_PITCH_OFFSET, SRC_PITCH_OFFSET:
#     read 0 (write-only aliases; MAME reads them back).
#   DEFAULT_OFFSET, DST_OFFSET: bits 25:4 (MAME 25:0 for DST_OFFSET).
#   DEFAULT_PITCH bits 9:0 and 16, DST_PITCH 9:0 and 18:16 (MAME 9:0 for
#     both); what the high bits do is unknown.
#   DEFAULT_SC_BOTTOM_RIGHT: 14 bits each half.
#   DP_GUI_MASTER_CNTL: all but bit 31 (LD_BRUSH_Y_X).
#   DP_DATATYPE: 3:0, 11:8, 17:16, 31:29.  DP_MIX: 10:8, 23:16.
#   DP_CNTL: 8:0, 15, 17:16.  CLR_CMP_CNTL: 2:0, 10:8, 25:24.  AUX_SC_CNTL: 5:0.
#   Separate scissors and DST_X/DST_Y: 14 bits, as in MAME. Colours, write
#   mask, compare colours and mask: all 32.
ALIASES = ("SC_TOP_LEFT", "SC_BOTTOM_RIGHT", "DST_Y_X", "DST_PITCH_OFFSET", "SRC_PITCH_OFFSET")
READBACK = {
    "DEFAULT_OFFSET": 0x03FFFFF0,
    "DEFAULT_PITCH": 0x000103FF,
    "DEFAULT_SC_BOTTOM_RIGHT": 0x3FFF3FFF,
    "SC_TOP_LEFT": 0,
    "SC_BOTTOM_RIGHT": 0,
    "DST_Y_X": 0,
    "DST_PITCH_OFFSET": 0,
    "SC_LEFT": 0x3FFF,
    "SC_RIGHT": 0x3FFF,
    "SC_TOP": 0x3FFF,
    "SC_BOTTOM": 0x3FFF,
    "DST_OFFSET": 0x03FFFFF0,
    "DST_PITCH": 0x000703FF,
    "DST_X": 0x3FFF,
    "DST_Y": 0x3FFF,
    "SRC_PITCH_OFFSET": 0,
    "DP_GUI_MASTER_CNTL": 0x7FFFFFFF,
    "DP_DATATYPE": 0xE0030F0F,
    "DP_MIX": 0x00FF0700,
    "DP_CNTL": 0x000381FF,
    "DP_WRITE_MASK": 0xFFFFFFFF,
    "DP_BRUSH_FRGD_CLR": 0xFFFFFFFF,
    "DP_BRUSH_BKGD_CLR": 0xFFFFFFFF,
    "DP_SRC_FRGD_CLR": 0xFFFFFFFF,
    "DP_SRC_BKGD_CLR": 0xFFFFFFFF,
    "CLR_CMP_CNTL": 0x03000707,
    "CLR_CMP_CLR_SRC": 0xFFFFFFFF,
    "CLR_CMP_CLR_DST": 0xFFFFFFFF,
    "CLR_CMP_MASK": 0xFFFFFFFF,
    "AUX_SC_CNTL": 0x3F,
}


@test(requires=RAGE128_GL, cases=list(READBACK), seed=1)
def r128_2d_reg_readback(t, case):
    """Write 0, all ones and two random values to one register, waiting for
    the engine after each write, and read it back. Expected: the bits the card
    keeps (READBACK; the all-ones write gives the mask directly). The register
    is left at 0 (not at its old value: reading that would put state from
    before the run into the recording, which a MAME replay can't match), except
    the write-only aliases (writing them would change the registers they split
    into). Every test that draws sets the state it uses."""
    card = _card(t)
    reg = getattr(R, case)
    values = [0, 0xFFFFFFFF, t.rng.getrandbits(32), t.rng.getrandbits(32)]
    with t.rig.batch() as b:
        reads = []
        for v in values:
            card.queue_writes(b, [(reg, v)])
            card.wait_idle(b)
            reads.append(b.read32(card.regs + reg))
        if case not in ALIASES:
            card.queue_writes(b, [(reg, 0)])
            card.wait_idle(b)
    for v, r in zip(values, reads):
        t.check(f"{case} written {v:#010x}", expected=v & READBACK[case], actual=r.value)


# Hardware (run 20261209-074531): a GMC write sets DP_DATATYPE and DP_MIX
# fields as MAME's gmc_w() does, plus GMC bit 15 (CONVERSION_TEMP) into
# DP_DATATYPE bit 31; reading the GMC rebuilds it from them, bit 15 from
# DP_DATATYPE bit 31 (MAME keeps bit 15 in the GMC), and bit 31 (LD_BRUSH_Y_X)
# reads 0 (MAME returns it).
DP_DATATYPE_BITS = 0xE003_0F0F
DP_MIX_BITS = 0x00FF_0700


def _gmc_fields(gmc):
    """The DP_DATATYPE and DP_MIX fields a GMC write sets: (datatype, mix)."""
    dt = (((gmc >> 8) & 0xF) | ((gmc >> 4) & 0xF) << 8 | ((gmc >> 12) & 3) << 16
          | ((gmc >> 14) & 1) << 30 | ((gmc >> 15) & 1) << 31)
    mix = ((gmc >> 24) & 7) << 8 | ((gmc >> 16) & 0xFF) << 16
    return dt, mix


def _gmc_read(gmc, dt, mix):
    """The GMC as read: its own bits 30:27 and 3:0, the rest from DP_DATATYPE
    and DP_MIX."""
    return ((gmc & 0x7800_000F) | ((dt >> 8) & 0xF) << 4 | (dt & 0xF) << 8 | ((dt >> 16) & 3) << 12
            | ((dt >> 30) & 1) << 14 | ((dt >> 31) & 1) << 15 | ((mix >> 16) & 0xFF) << 16
            | ((mix >> 8) & 7) << 24)


@test(requires=RAGE128_GL, cases=range(4), seed=1)
def r128_gmc_alias(t, case):
    """Is DP_GUI_MASTER_CNTL an alias for fields of DP_DATATYPE and DP_MIX
    (manual: it sets the brush, source and destination datatypes, byte order,
    ROP3 and source)? MAME treats it so both ways. Step 1: DP_DATATYPE and
    DP_MIX zeroed, a random GMC written; read all three. Step 2: random
    DP_DATATYPE and DP_MIX written; read all three again. Expected: the
    hardware's behaviour (_gmc_fields/_gmc_read; MAME differs in bits 15 and
    31)."""
    card = _card(t)
    g, d, m = (t.rng.getrandbits(32) for _ in range(3))
    regs = (R.DP_GUI_MASTER_CNTL, R.DP_DATATYPE, R.DP_MIX)
    with t.rig.batch() as b:
        card.queue_writes(b, [(R.DP_DATATYPE, 0), (R.DP_MIX, 0), (R.DP_GUI_MASTER_CNTL, g)])
        card.wait_idle(b)
        step1 = [b.read32(card.regs + reg) for reg in regs]
        card.queue_writes(b, [(R.DP_DATATYPE, d), (R.DP_MIX, m)])
        card.wait_idle(b)
        step2 = [b.read32(card.regs + reg) for reg in regs]
    dt, mix = _gmc_fields(g)
    inputs = dict(gmc=g, datatype=d, mix=m)
    d, m = d & DP_DATATYPE_BITS, m & DP_MIX_BITS
    for name, exp, r in zip(("GMC", "DP_DATATYPE", "DP_MIX"), (_gmc_read(g, dt, mix), dt, mix), step1):
        t.check(f"after the GMC write: {name}", expected=exp, actual=r.value, inputs=inputs)
    for name, exp, r in zip(("GMC", "DP_DATATYPE", "DP_MIX"), (_gmc_read(g, d, m), d, m), step2):
        t.check(f"after DP_DATATYPE/DP_MIX writes: {name}", expected=exp, actual=r.value, inputs=inputs)


# ------------------------------------------------------------ solid fills

def _fill_cases(t):
    return [f"{name}-{i}" for name in R.DATATYPE_BY_NAME for i in range(8)]


def _fill_geometry(rng, i):
    """Rectangle for case number i: a single pixel at the origin, a column, a
    row, the full pitch width, then random ones."""
    if i == 0:
        return 0, 0, 1, 1
    if i == 1:
        return rng.randrange(0, 300), rng.randrange(0, 100), 1, rng.randrange(2, 64)
    if i == 2:
        return rng.randrange(0, 300), rng.randrange(0, 100), rng.randrange(2, 200), 1
    if i == 3:
        return 0, rng.randrange(0, 100), PITCH_PX, rng.randrange(1, 8)
    return rng.randrange(0, 300), rng.randrange(0, 100), rng.randrange(1, 200), rng.randrange(1, 64)


# Registers read after each fill, with what MAME's GMC write loads into them
# from default_state() (None: only read).
FILL_STATE = {
    R.DST_X: None,
    R.DST_Y: None,
    R.DST_OFFSET: 0,
    R.DST_PITCH: PITCH_PX // 8,
    R.SC_LEFT: 0,
    R.SC_TOP: 0,
    R.SC_RIGHT: 0x1FFF,
    R.SC_BOTTOM: 0x1FFF,
}


@test(requires=RAGE128_GL, cases=_fill_cases, seed=1)
def r128_solid_fill(t, case):
    """A solid PATCOPY rectangle, DEFAULT_OFFSET 0, pitch 1024 pixels, drawn
    into VRAM prefilled with random bytes (two rows and the rest of each row
    around it are read back too). Even cases start it with DST_WIDTH_HEIGHT,
    odd ones with DST_HEIGHT_WIDTH. Expected pixels: the colour's low bytes,
    little-endian, exactly inside the rectangle. Also DST_X and DST_Y
    afterwards (DST_Y_X reads 0 on the card): both unchanged (hardware, run
    20261209-075507, all 32 cases; MAME moves DST_Y down by the height). And
    what the GMC write (bits 3:0 clear) loaded from the defaults (FILL_STATE):
    DST_OFFSET/DST_PITCH from DEFAULT_OFFSET/DEFAULT_PITCH and the scissors
    from 0,0 to DEFAULT_SC_BOTTOM_RIGHT, as in MAME (hardware, same run).
    Pixels: exact on the card in all four depths with both triggers (same run)."""
    card = _card(t)
    name, i = case.rsplit("-", 1)
    i = int(i)
    dtype, bpp = R.DATATYPE_BY_NAME[name]
    x, y, w, h = _fill_geometry(t.rng, i)
    colour = _rng_colour(t.rng, bpp)
    trigger = R.DST_WIDTH_HEIGHT if i % 2 == 0 else R.DST_HEIGHT_WIDTH
    pitch_bytes = PITCH_PX * bpp
    top, bottom = max(0, y - 2), y + h + 2
    base, length = top * pitch_bytes, (bottom - top) * pitch_bytes
    prefill = bytes(t.rng.getrandbits(8) for _ in range(length))
    inputs = dict(datatype=name, x=x, y=y, w=w, h=h, colour=colour, trigger=R.NAMES[trigger])

    t.rig.write_block(card.vram + base, prefill, 4)
    with t.rig.batch() as b:
        card.queue_writes(b, card.default_state(dtype, PITCH_PX, 0)
                          + card.solid_fill(dtype, x, y, w, h, colour, trigger))
    card.finish()
    with t.rig.batch() as b:
        state = {reg: b.read32(card.regs + reg) for reg in FILL_STATE}
    state = {reg: r.value for reg, r in state.items()}
    t.stream_note("image", format=name, pitch=pitch_bytes)
    actual = t.rig.read_block(card.vram + base, length, 4)

    expected = R.model_fill(bytearray(prefill), base, pitch_bytes, bpp, x, y, w, h, colour)
    if not t.check("pixels", expected=bytes(expected), actual=actual, inputs=inputs):
        n, *box = _diff_box(expected, actual, base, pitch_bytes, bpp)
        t.note(f"{n} pixels differ, within x {box[0]}-{box[2]}, y {box[1]}-{box[3]}"
               f" (rectangle x {x}-{x + w - 1}, y {y}-{y + h - 1})")
        if actual == prefill:
            t.note("nothing was drawn in the region read back")
    t.check("DST_X afterwards", expected=x, actual=state[R.DST_X], inputs=inputs)
    t.check("DST_Y afterwards", expected=y, actual=state[R.DST_Y], inputs=inputs)
    for reg, value in FILL_STATE.items():
        if value is not None:
            t.check(f"{R.NAMES[reg]} loaded by the GMC", expected=value, actual=state[reg], inputs=inputs)


# ------------------------------------------------------------ offset units

SEARCH = 0x28_0000                  # VRAM searched for the fill: 2.5 MB, enough
                                    # for 64-byte units at 0x8400


@test(requires=RAGE128_GL, seed=1, cases=["default-0x8000", "default-0x8020", "default-0x8004",
                                         "default-0x8400", "pitch_offset-0x400", "pitch_offset-0x401"])
def r128_fill_offset(t, case):
    """Where a 4x1 32 bpp fill at (0, 0) lands for a given destination offset,
    found by searching the first 2.5 MB of VRAM for its 16 bytes. The window
    is zeroed first, so that a MAME replay of the recording sees the same bytes
    everywhere (it would otherwise differ wherever this run wrote nothing).
      default-V       DEFAULT_OFFSET = V, GMC loads it (bit 1 clear).
                      Hardware (run 20261209-075523): V bytes with bits
                      3:0 dropped (the register keeps bits 25:4), so
                      0x8004 lands at 0x8000. MAME: V bytes, all bits.
      pitch_offset-V  GMC bit 1 set, DST_PITCH_OFFSET offset field = V.
                      V * 32 bytes, as MAME and DRM's r128 have it
                      (hardware, same run).
    Prints and notes every place the pattern was found."""
    card = _card(t)
    path, value = case.split("-")
    value = int(value, 16)
    colour = _rng_colour(t.rng, 4)
    pattern = (colour & 0xFFFFFFFF).to_bytes(4, "little") * 4
    t.rig.write_block(card.vram, bytes(SEARCH), 4)
    writes = card.default_state(6, PITCH_PX, value if path == "default" else 0)
    if path == "default":
        writes += card.solid_fill(6, 0, 0, 4, 1, colour)
        expected = value & 0x03FF_FFF0
    else:
        fill = card.solid_fill(6, 0, 0, 4, 1, colour)
        fill[0] = (R.DP_GUI_MASTER_CNTL, R.gmc(6) | R.GMC_DST_PITCH_OFFSET_CNTL)
        fill.insert(1, (R.DST_PITCH_OFFSET, ((PITCH_PX // 8) << 21) | value))
        writes += fill
        expected = value * 32
    with t.rig.batch() as b:
        card.queue_writes(b, writes)
    card.finish()
    hits = R.find_all(t.rig.read_block(card.vram, SEARCH, 4), pattern)
    t.note(f"pattern {pattern[:4].hex()} x4 found at {[hex(h) for h in hits] or 'nowhere in the first 2.5 MB'}")
    print(f"      {case}: found at {', '.join(hex(h) for h in hits) or 'nowhere in the first 2.5 MB'}")
    t.check("fill lands at", expected=expected, actual=hits[0] if hits else -1, inputs=dict(colour=colour))
    t.check("found once", expected=1, actual=len(hits))
