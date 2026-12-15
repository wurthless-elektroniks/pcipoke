"""Rage 128 GL table fog: the table's power-on contents and whether it reads back.

The fog table is 256 entries of 8 bits, indexed by the interpolated Z (255 =
no fog). A driver loads it by writing the start index to FOG_TABLE_INDEX
(0x1A14) and then the entries to FOG_TABLE_DATA (0x1A18), the index advancing
after each write (ATI's Software Development Guide; the addresses from
Windows 98 Direct3D traffic as 86Box captured it). Nothing documents the
power-on contents or a read path, and 86Box has none (it fills the table with
0xFF at reset). This suite only reads and writes the two registers; the Z to
index mapping needs 3D drawing and is left for the 3D probes.

The manual says many 3D registers can't be written while
MISC_3D_STATE_CNTL_REG (0x1CA0) SCALE_3D_FN (bits 9:8) is 0, its reset value,
so every write here is tried with SCALE_3D_FN at 0 and at 2 (texture/shading).
A DP_GUI_MASTER_CNTL write with bit 27 clear clears SCALE_3D_FN
(rage128_2d_gmc.py), so nothing here writes the GMC.

Run 20261215-092351: FOG_TABLE_DATA reads back the entry at the index in
bits 7:0 and reads don't move the index; writes keep bits 7:0 and advance the
8-bit index (wrapping). With SCALE_3D_FN = 0 data writes are dropped but
still advance the index, and reads return entry (index & 1); index writes
work. The table after a PCI reset, unwritten since power-up, looked like
uninitialised RAM (164 distinct values, no 0xFF). A GUI soft reset keeps it,
and so does a PCI reset (run 20261215-092729). After a cold power-up (run
20261215-092906) it held nearly the same values again (130 of 2048 bits
differed): the SRAM's power-up state, so the contents are undefined.

Everything is log-only (t.result). The tests depend on running in file order:

  r128_fog_poweron  rig rebooted first, and setup() here does no engine
                    reset, so the table is as the card's boot set-up left it
                    (the captured Open Firmware set-up doesn't touch these
                    registers). Reads only, then index writes:
                      plain: FOG_TABLE_INDEX, MISC_3D_STATE_CNTL_REG, then
                        FOG_TABLE_DATA 260 times in a row, then the index
                        again (do reads return entries, do they move it?)
                      indexed-fn0 / indexed-fn2: for each i, FOG_TABLE_INDEX
                        = i then FOG_TABLE_DATA read, with SCALE_3D_FN 0 and 2
                        (MISC_3D_STATE_CNTL_REG put back afterwards)
  r128_fog_write    fn0, fn2: with SCALE_3D_FN 0 or 2, FOG_TABLE_INDEX = 0
                    and 256 writes of a seeded pattern (random bits above bit
                    7, entries never 0xFF), then the index, the table read
                    back by index (with SCALE_3D_FN 2, so the index writes of
                    the readback can't be what's blocked), 16 reads in a row
                    from index 0, and three writes from index 0x80 with the
                    index read after each
  r128_fog_reset    a GUI soft reset (the usual engine_reset()), then the
                    table read back by index: does the reset clear it?

The table is left holding r128_fog_write's fn2 pattern (or whatever the card
did with it); SCALE_3D_FN is put back to what it was.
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
FOG_TABLE_INDEX = 0x1A14
FOG_TABLE_DATA = 0x1A18
MISC_3D_STATE_CNTL_REG = 0x1CA0
SCALE_3D_FN_MASK = 3 << 8
SCALE_3D_FN_TEXTURE = 2 << 8
GROUP = 32                              # index writes between FIFO waits


def setup(t):
    """Nothing: an engine reset here would come before the power-on reads."""


def _misc_with(old, fn):
    return (old & ~SCALE_3D_FN_MASK) | (fn << 8)


def _indexed_reads(card, b, first=0, count=256):
    """Queue FOG_TABLE_INDEX = i, FOG_TABLE_DATA read, for i in range."""
    reads = []
    for k, i in enumerate(range(first, first + count)):
        if k % GROUP == 0:
            card.wait_idle(b)
        b.write32(card.regs + FOG_TABLE_INDEX, i)
        reads.append(b.read32(card.regs + FOG_TABLE_DATA))
    return reads


def _summary(values):
    """Distinct values and how often, most common first (at most 8)."""
    counts = {}
    for v in values:
        counts[v] = counts.get(v, 0) + 1
    top = sorted(counts.items(), key=lambda kv: -kv[1])[:8]
    return {f"{v:#x}": n for v, n in top}


def _misc_set(t, card, value):
    with t.rig.batch() as b:
        card.queue_writes(b, [(MISC_3D_STATE_CNTL_REG, value)])
        card.wait_idle(b)
        back = b.read32(card.regs + MISC_3D_STATE_CNTL_REG)
    return back.value


@test(requires=RAGE128_GL, reboot="test", cases=["plain", "indexed-fn0", "indexed-fn2"], seed=1)
def r128_fog_poweron(t, case):
    """The table as the card's boot set-up left it (see the module docstring)."""
    card = R.card_for(t)
    if case == "plain":
        with t.rig.batch() as b:
            stat = b.read32(card.regs + R.GUI_STAT)
            index0 = b.read32(card.regs + FOG_TABLE_INDEX)
            misc = b.read32(card.regs + MISC_3D_STATE_CNTL_REG)
            data = [b.read32(card.regs + FOG_TABLE_DATA) for _ in range(260)]
            index1 = b.read32(card.regs + FOG_TABLE_INDEX)
            stat1 = b.read32(card.regs + R.GUI_STAT)
        values = [r.value for r in data]
        t.result("GUI_STAT before", stat.value)
        t.result("FOG_TABLE_INDEX before", index0.value)
        t.result("MISC_3D_STATE_CNTL_REG", misc.value)
        t.result("FOG_TABLE_DATA x260", values, summary=_summary(values))
        t.result("FOG_TABLE_INDEX after", index1.value)
        t.result("GUI_STAT after", stat1.value)
        return
    old = card.r(MISC_3D_STATE_CNTL_REG)
    fn = 0 if case.endswith("fn0") else 2
    misc = _misc_set(t, card, _misc_with(old, fn))
    with t.rig.batch() as b:
        reads = _indexed_reads(card, b)
        card.wait_idle(b)
        index1 = b.read32(card.regs + FOG_TABLE_INDEX)
    restored = _misc_set(t, card, old)
    values = [r.value for r in reads]
    t.result("MISC_3D_STATE_CNTL_REG during", misc, before=old, restored=restored)
    t.result("table by index", values, summary=_summary(values))
    t.result("FOG_TABLE_INDEX after", index1.value)


def _pattern(rng):
    """256 dwords: an 8-bit entry (never 0xFF, so it can't pass for an
    untouched entry in 86Box's reading) with random bits above it."""
    out = []
    for _ in range(256):
        e = rng.randrange(0, 255)
        out.append((rng.getrandbits(24) << 8) | e)
    return out


@test(requires=RAGE128_GL, cases=["fn0", "fn2"], seed=1)
def r128_fog_write(t, case):
    """Write a pattern with SCALE_3D_FN 0 or 2, read it back (see the module
    docstring). Logs what was written, what came back and how many entries
    match the written low bytes."""
    card = R.card_for(t)
    old = card.r(MISC_3D_STATE_CNTL_REG)
    fn = 0 if case == "fn0" else 2
    pattern = _pattern(t.rng)
    misc = _misc_set(t, card, _misc_with(old, fn))
    with t.rig.batch() as b:
        card.wait_idle(b)
        b.write32(card.regs + FOG_TABLE_INDEX, 0)
        for k, v in enumerate(pattern):
            if k % GROUP == 0:
                card.wait_idle(b)
            b.write32(card.regs + FOG_TABLE_DATA, v)
        card.wait_idle(b)
        index_after = b.read32(card.regs + FOG_TABLE_INDEX)
    t.result("written", pattern, misc=misc)
    t.result("FOG_TABLE_INDEX after 256 writes", index_after.value)

    _misc_set(t, card, _misc_with(old, 2))
    with t.rig.batch() as b:
        reads = _indexed_reads(card, b)
        card.wait_idle(b)
        b.write32(card.regs + FOG_TABLE_INDEX, 0)
        card.wait_idle(b)
        run = [b.read32(card.regs + FOG_TABLE_DATA) for _ in range(16)]
        index_run = b.read32(card.regs + FOG_TABLE_INDEX)
    values = [r.value for r in reads]
    low = sum(1 for v, p in zip(values, pattern) if (v & 0xFF) == (p & 0xFF))
    full = sum(1 for v, p in zip(values, pattern) if v == p)
    t.result("table by index", values, summary=_summary(values), low_byte_matches=low, dword_matches=full)
    t.result("16 reads from index 0", [r.value for r in run], index_after=index_run.value)

    # three writes from 0x80 (SCALE_3D_FN as for this case), the index after each
    _misc_set(t, card, _misc_with(old, fn))
    extra = [t.rng.randrange(0, 255) for _ in range(3)]
    with t.rig.batch() as b:
        card.wait_idle(b)
        b.write32(card.regs + FOG_TABLE_INDEX, 0x80)
        card.wait_idle(b)
        idx = [b.read32(card.regs + FOG_TABLE_INDEX)]
        for e in extra:
            b.write32(card.regs + FOG_TABLE_DATA, e)
            card.wait_idle(b)
            idx.append(b.read32(card.regs + FOG_TABLE_INDEX))
    _misc_set(t, card, _misc_with(old, 2))
    with t.rig.batch() as b:
        back = _indexed_reads(card, b, 0x80, 3)
    restored = _misc_set(t, card, old)
    t.result("three writes from 0x80", extra, index_reads=[r.value for r in idx],
             read_back=[r.value for r in back], restored_misc=restored)


@test(requires=RAGE128_GL, seed=1)
def r128_fog_reset(t):
    """A GUI soft reset, then the table read back by index with SCALE_3D_FN 2."""
    card = R.card_for(t)
    seen = card.engine_reset()
    old = card.r(MISC_3D_STATE_CNTL_REG)
    misc = _misc_set(t, card, _misc_with(old, 2))
    with t.rig.batch() as b:
        reads = _indexed_reads(card, b)
    restored = _misc_set(t, card, old)
    values = [r.value for r in reads]
    t.result("engine_reset", seen)
    t.result("table by index after the reset", values, summary=_summary(values), misc=misc,
             misc_before=old, restored=restored)
