"""Rage 128 GL bring-up checks, after _boot.py replayed the Open Firmware init.

In order of risk: the first two only read registers below 0x1000; the rest
touch the GUI engine registers and VRAM, so they skip unless the replay's
readbacks matched MAME (t.boot[<card>]["r128_init"]["ok"]), since a card whose
clocks or memory controller aren't running may stall the bus there.
"""
from pcipoke.testing import test

RAGE128_GL = dict(vendor=0x1002, device=0x5245)

CONFIG_CNTL = 0x00E0
CONFIG_MEMSIZE = 0x00F8
CLOCK_CNTL_DATA = 0x000C
GUI_STAT = 0x1740
APERTURE_1 = 0x0200_0000         # BAR0 offset of linear aperture 1


def _init(t):
    card = t.boot.get(t.device.name, {})
    if "r128_init" not in card:
        t.skip("_boot.py didn't run the Rage 128 init")
    return card["r128_init"]


def _require_init_ok(t):
    if not _init(t)["ok"]:
        t.skip("the init replay's readbacks didn't match MAME")


def _regs(t):
    return t.device.bar(2).start


def _vram(t):
    return t.device.bar(0).start


@test(requires=RAGE128_GL)
def r128_init_readbacks(t):
    """Registers the firmware wrote and then read back during its init
    return what MAME returned. Power-on and PLL reads aren't judged: MAME
    only guesses the card's reset values (_boot.py prints them)."""
    for x in _init(t)["reads"]:
        if x["kind"] == "readback":
            t.check(f"readback {x['reg']:#06x}/{x['width']}", expected=x["mame"], actual=x["real"])


@test(requires=RAGE128_GL)
def r128_memsize(t):
    """CONFIG_MEMSIZE holds the 16 MB the firmware wrote, and CONFIG_CNTL has
    no aperture byte swapping (the firmware never sets it)."""
    _init(t)
    t.check("CONFIG_MEMSIZE", expected=0x0100_0000, actual=t.rig.read32(_regs(t) + CONFIG_MEMSIZE))
    t.check("CONFIG_CNTL swap bits", expected=0, actual=t.rig.read32(_regs(t) + CONFIG_CNTL), mask=0x1F)


@test(requires=RAGE128_GL)
def r128_gui_idle(t):
    """GUI_STAT after init: engine idle (GUI_ACTIVE, bit 31, clear) and the
    command FIFO empty (GUI_FIFOCNT, bits 11:0, 0x40 free entries)."""
    _require_init_ok(t)
    stat = t.rig.read32(_regs(t) + GUI_STAT)
    t.note(f"GUI_STAT {stat:#010x}")
    t.check("GUI_ACTIVE", expected=0, actual=stat, mask=0x8000_0000)
    t.check("busy bits 16-30", expected=0, actual=stat, mask=0x7FFF_0000)
    t.check("GUI_FIFOCNT", expected=0x40, actual=stat, mask=0xFFF)


@test(requires=RAGE128_GL, cases=range(16), seed=1)
def r128_vram_readback(t, case):
    """Random 4 KB blocks written through aperture 0 read back unchanged, one
    block in each MB of the 16 MB, at each access width in turn."""
    _require_init_ok(t)
    width = (4, 2, 1)[case % 3]
    offset = case * 0x10_0000 + (t.rng.randrange(0, 0x10_0000 - 4096) & ~3)
    data = bytes(t.rng.getrandbits(8) for _ in range(4096))
    t.rig.write_block(_vram(t) + offset, data, width)
    t.check("block", expected=data, actual=t.rig.read_block(_vram(t) + offset, len(data), 4),
            inputs=dict(offset=offset, width=width))


@test(requires=RAGE128_GL, seed=1)
def r128_aperture1_mirror(t):
    """With no swapping set, aperture 1 (BAR0 + 32 MB) shows the same bytes
    as aperture 0."""
    _require_init_ok(t)
    offset = 0x80_0000
    data = bytes(t.rng.getrandbits(8) for _ in range(256))
    t.rig.write_block(_vram(t) + offset, data, 4)
    t.check("aperture 1", expected=data, actual=t.rig.read_block(_vram(t) + APERTURE_1 + offset, len(data), 4))
