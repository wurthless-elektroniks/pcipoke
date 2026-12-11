"""mach64 GT / GT-B (3D RAGE, RAGE II, II+DVD, IIC) state dump.

Reads back everything the onboard RAGE IIC's Open Firmware init sets up (see
yosemite-slop atirage/imac-rom-rage-iic-init.md), so the card's own state can be
compared with the iMac's sequence before anything is written:

  mach64_dump_pci        configuration space, BAR layout
  mach64_dump_rom        the card's expansion ROM (its x86 BIOS), saved whole,
                         with its header, PCI data structure and banner strings
  mach64_dump_regs       through the I/O BAR: the block 0 registers the init
                         sequence touches, plus the status/strap registers;
                         then all 32 PLL registers through CLOCK_CNTL
  mach64_dump_aperture   the same core registers through the memory aperture
                         (BAR0 + 0x7FFC00), next to the I/O values

What state it shows depends on how the run starts:
  - normally, _boot.py has already brought the RAGE II+DVD up from its captured
    BIOS init, so the dump shows the initialised card;
  - with PCIPOKE_CARD_SETUP=0 in the environment (and the rig freshly reset),
    _boot.py only turns decoding on, and the dump shows the power-on state;
  - with the rig's BIOS switched for one boot to initialise the add-in card (PCI
    video first), the card's own BIOS has run. _boot.py then refuses to run (the
    bridge in front of the card forwards VGA), so use --no-boot; the BIOS will
    already have turned on the card's decoding.

Everything is logged with t.result() (results.jsonl, files/); nothing is judged.
A case fails only if it can't run.

What is written: config 0x30 (ROM decode enable, put back afterwards) and the
PLL address byte of CLOCK_CNTL (byte 0x91, with the PLL write enable clear;
put back afterwards). DAC_REGS (0xC0) is never read, because reading it moves
the palette index. GUI and 3D registers are left alone: the engine's clock may
not be running yet. mach64_dump_aperture runs last because, on a card whose
aperture isn't set up, the reads might stall the bus; run it on its own
(--only mach64_dump_aperture) if that's a worry.

Register names are recalled from atyfb / Xorg atiregs.h, not checked against
an ATI document.
"""
import struct

from pcipoke import pci
from pcipoke.testing import test

ATI = 0x1002
# mach64 GT family: the register layout and PLL access below apply to these
GT_IDS = {0x4754: "3D RAGE / RAGE II (GT)", 0x4755: "RAGE II+DVD (GU)", 0x4756: "RAGE IIC PCI (GV)",
          0x4757: "RAGE IIC AGP (GW)", 0x4759: "RAGE IIC AGP (GZ)", 0x475A: "RAGE IIC AGP (GZ)"}

# Block 0 registers (byte offsets). Order: what the iMac init writes, then status and straps.
REGS = [
    (0x0A0, "BUS_CNTL"), (0x018, "CRTC_INT_CNTL"), (0x01C, "CRTC_GEN_CNTL"), (0x0D0, "GEN_TEST_CNTL"),
    (0x0AC, "EXT_MEM_CNTL"), (0x034, "MEM_ADDR_CONFIG"), (0x0B0, "MEM_CNTL"), (0x0E4, "CONFIG_STAT0"),
    (0x0C4, "DAC_CNTL"), (0x090, "CLOCK_CNTL"),
    (0x0E0, "CONFIG_CHIP_ID"), (0x0DC, "CONFIG_CNTL"), (0x094, "CONFIG_STAT1"), (0x098, "CONFIG_STAT2"),
    (0x02C, "MEM_BUF_CNTL"), (0x020, "DSP_CONFIG"), (0x024, "DSP_ON_OFF"), (0x014, "CRTC_OFF_PITCH"),
    (0x000, "CRTC_H_TOTAL_DISP"), (0x004, "CRTC_H_SYNC_STRT_WID"), (0x008, "CRTC_V_TOTAL_DISP"),
    (0x00C, "CRTC_V_SYNC_STRT_WID"), (0x078, "GP_IO"), (0x080, "SCRATCH_REG0"), (0x084, "SCRATCH_REG1"),
]
APERTURE_REGS = [(0x0E0, "CONFIG_CHIP_ID"), (0x0E4, "CONFIG_STAT0"), (0x0B0, "MEM_CNTL"),
                 (0x0DC, "CONFIG_CNTL"), (0x0A0, "BUS_CNTL")]
REG_BLOCK0_IN_APERTURE = 0x7FFC00

CLOCK_CNTL = 0x90
PLL_ADDR = CLOCK_CNTL + 1      # bits 7:2 PLL index, bit 1 PLL write enable
PLL_DATA = CLOCK_CNTL + 2
PLL_NAMES = {0x00: "MPLL_CNTL", 0x01: "VPLL_CNTL", 0x02: "PLL_REF_DIV", 0x03: "PLL_GEN_CNTL",
             0x04: "MCLK_FB_DIV", 0x05: "PLL_VCLK_CNTL", 0x06: "VCLK_POST_DIV", 0x07: "VCLK0_FB_DIV",
             0x08: "VCLK1_FB_DIV", 0x09: "VCLK2_FB_DIV", 0x0A: "VCLK3_FB_DIV", 0x0B: "PLL_EXT_CNTL",
             0x0C: "DLL_CNTL", 0x0D: "VFC_CNTL", 0x0E: "PLL_TEST_CNTL", 0x0F: "PLL_TEST_COUNT"}
REF_KHZ = 14318                # the iMac FCode's assumption; a PC card's BIOS says its own

# What the iMac's RAGE IIC FCode writes, for side-by-side reading of the dump
IMAC_IIC = {"BUS_CNTL": 0x6B33A040, "CRTC_GEN_CNTL": 0x01000240, "GEN_TEST_CNTL": 0,
            "EXT_MEM_CNTL": 0xA5004C01, "MEM_ADDR_CONFIG": 0, "MEM_CNTL": 0x006211B3,
            "CONFIG_STAT0 low 16": 0x001D, "DAC_CNTL": 0x80010102}
IMAC_IIC_PLL = {0x00: 0xCD, 0x01: 0xD5, 0x02: 0x1F, 0x03: 0x64, 0x04: 0xB5, 0x05: 0x03, 0x06: 0x03,
                0x07: 0xDA, 0x0B: 0x01, 0x15: 0xA4, 0x16: 0xCC, 0x17: 0x10}
MEM_TYPES = ["off", "DRAM", "EDO", "HPDRAM", "SDRAM", "SGRAM", "WRAM", "reserved"]


def _card(t):
    """The first mach64 GT-family card on the rig (requires= takes one ID only)."""
    for d in t.info.devices:
        if d.vendor == ATI and d.device in GT_IDS:
            t.device = d
            return d
    t.skip("no mach64 GT-family card")


def _io_base(t, dev):
    io = dev.bar(1)
    if not (io.assigned and io.is_io):
        t.result("I/O BAR", "BAR1 is not an assigned I/O range", bar1=repr(io))
        t.skip("BAR1 isn't an assigned I/O range")
    if not pci.command(t.rig, dev.bdf) & pci.CMD_IO:
        t.result("I/O BAR", "I/O decoding is off (run without --no-boot, or let the BIOS init the card)")
        t.skip("I/O decoding is off")
    return io.start


# ------------------------------------------------------------------ PCI

@test
def mach64_dump_pci(t):
    dev = _card(t)
    t.result("card", GT_IDS[dev.device], vendor_id=dev.vendor, device_id=dev.device, revision=dev.revision,
             subsys_vendor=dev.subsys_vendor, subsys_id=dev.subsys_id, class_code=dev.class_code)
    cfg = t.rig.cfg_dump(dev.bdf)
    t.result("config space", cfg)
    t.result("config dwords", {f"{o:#04x}": struct.unpack_from("<I", cfg, o)[0] for o in range(0, 0x100, 4)})
    # 0x40: the iMac FCode sets bits 3:2 (0x0C) before using the relocatable I/O BAR
    t.result("config 0x40", cfg[0x40], note="iMac FCode: (old & 0xFC) | 0x0C before using BAR1")
    for b in dev.bars:
        t.result(f"{'ROM' if b.index == 6 else f'BAR{b.index}'}", repr(b), start=b.start, size=b.size,
                 flags=b.flags)


# ------------------------------------------------------------------ ROM

def _rom_facts(t, rom):
    if rom[:2] != b"\x55\xAA":
        t.result("ROM signature", rom[:2], note="not 55 AA: ROM not decoded, or no ROM")
        return
    t.result("ROM length", rom[2] * 512, note="header byte 2 x 512")
    pcir = struct.unpack_from("<H", rom, 0x18)[0]
    if rom[pcir:pcir + 4] == b"PCIR":
        vendor, device = struct.unpack_from("<HH", rom, pcir + 4)
        t.result("ROM PCI data structure", {"offset": pcir, "vendor": vendor, "device": device,
                                            "class": int.from_bytes(rom[pcir + 0x0D:pcir + 0x10], "little"),
                                            "image_length": struct.unpack_from("<H", rom, pcir + 0x10)[0] * 512,
                                            "code_type": rom[pcir + 0x14], "indicator": rom[pcir + 0x15]})
    else:
        t.result("ROM PCI data structure", None, note=f"no PCIR at {pcir:#x}")
    t.result("ATI signature at 0x30", rom[0x30:0x39].decode("latin1"), note="ATI ROMs carry '761295520'")
    # Printable runs in the first 1 KB: part number, BIOS version and date, copyright
    text, runs = bytearray(), []
    for i, c in enumerate(rom[:0x400]):
        if 32 <= c < 127:
            text.append(c)
            continue
        if len(text) >= 6:
            runs.append((i - len(text), text.decode()))
        text = bytearray()
    t.result("ROM strings (first 1 KB)", [f"{o:#05x}: {s}" for o, s in runs])
    # atyfb's init_from_bios reads a clock table this way (written for later chips;
    # unverified on GT-B): ROM table at word 0x48, frequency table at word +0x10
    rom_table = struct.unpack_from("<H", rom, 0x48)[0]
    if 0 < rom_table < len(rom) - 0x12:
        freq_table = struct.unpack_from("<H", rom, rom_table + 0x10)[0]
        t.result("ROM table (word at 0x48)", rom_table, head=rom[rom_table:rom_table + 0x20])
        if 0 < freq_table < len(rom) - 0x20:
            t.result("frequency table (ROM table + 0x10)", freq_table, head=rom[freq_table:freq_table + 0x20],
                     note="layout per atyfb's init_from_bios, unverified for GT-B")


@test
def mach64_dump_rom(t):
    dev = _card(t)
    rom = dev.bar(6)
    if not rom.assigned:
        t.result("ROM", "the ROM BAR isn't assigned")
        t.skip("ROM BAR unassigned")
    if not pci.command(t.rig, dev.bdf) & pci.CMD_MEMORY:
        t.result("ROM", "memory decoding is off")
        t.skip("memory decoding is off")
    old = t.rig.cfg_read(dev.bdf, pci.ROM_BAR)
    t.result("ROM BAR register", old)
    t.rig.cfg_write(dev.bdf, pci.ROM_BAR, (old & ~0x7FF) | (rom.start & ~0x7FF) | 1)
    try:
        data = t.rig.read_block(rom.start, rom.size, 4)
    finally:
        t.rig.cfg_write(dev.bdf, pci.ROM_BAR, old)
    t.save("rom.bin", data)
    _rom_facts(t, data)


# ------------------------------------------------------------------ registers

@test(cases=["block0", "pll"])
def mach64_dump_regs(t, case):
    dev = _card(t)
    base = _io_base(t, dev)
    if case == "block0":
        with t.rig.batch() as b:
            reads = [(off, name, b.io_read(base + off, 4)) for off, name in REGS]
        values = {name: r.value for _, name, r in reads}
        for off, name, r in reads:
            extra = {"offset": off}
            if name in IMAC_IIC:
                extra["imac_iic_writes"] = IMAC_IIC[name]
            if name == "CONFIG_STAT0":
                extra["imac_iic_writes_low16"] = IMAC_IIC["CONFIG_STAT0 low 16"]
            t.result(name, r.value, **extra)
        chip = values["CONFIG_CHIP_ID"]
        t.result("CONFIG_CHIP_ID decoded", {"chip_type": chip & 0xFFFF, "class": (chip >> 16) & 0xFF,
                                            "revision": chip >> 24},
                 matches_pci_device=(chip & 0xFFFF) == dev.device)
        stat0 = values["CONFIG_STAT0"]
        t.result("memory type (CONFIG_STAT0 bits 2:0)", MEM_TYPES[stat0 & 7], raw=stat0 & 7,
                 note="aty_gt_ram names; the iMac FCode forces 5 (SGRAM)")
        t.result("MEM_CNTL size code (bits 3:0)", values["MEM_CNTL"] & 0xF,
                 note="iMac FCode sizing codes: 8 MB 0xB, 6 MB 9, 4 MB 7, 2 MB 3, else 1")
        if all(v == 0xFFFFFFFF for v in values.values()):
            t.result("warning", "every register read 0xFFFFFFFF: BAR1 isn't decoding",
                     config_40=t.rig.cfg_read(dev.bdf, 0x40, 1))
        return

    # PLL registers through CLOCK_CNTL's address/data bytes
    old_addr = t.rig.io_read(base + PLL_ADDR, 1)
    t.result("CLOCK_CNTL byte 1 before", old_addr)
    try:
        with t.rig.batch() as b:
            reads = []
            for index in range(0x20):
                b.io_write(base + PLL_ADDR, (index << 2) | (old_addr & 1), 1)   # write enable (bit 1) clear
                reads.append((index, b.io_read(base + PLL_DATA, 1)))
    finally:
        t.rig.io_write(base + PLL_ADDR, old_addr, 1)
    pll = {index: r.value for index, r in reads}
    for index, value in pll.items():
        extra = {"index": index}
        if index in IMAC_IIC_PLL:
            extra["imac_iic_writes"] = IMAC_IIC_PLL[index]
        t.result(f"PLL {index:#04x} {PLL_NAMES.get(index, '')}".rstrip(), value, **extra)
    ref_div, fb_div, post = pll[0x02], pll[0x04], pll[0x0B] & 7
    if ref_div:
        t.result("MCLK if the PLLs are programmed (MHz)",
                 round(2 * REF_KHZ * fb_div / ref_div / (1 << post) / 1000, 2),
                 note=f"2 x {REF_KHZ} kHz x MCLK_FB_DIV {fb_div} / PLL_REF_DIV {ref_div} / 2^{post}; "
                      "the iMac's is 83.6")


@test
def mach64_dump_aperture(t):
    dev = _card(t)
    io_base = _io_base(t, dev)
    ap = dev.bar(0)
    if not (ap.assigned and ap.is_mem and ap.size > REG_BLOCK0_IN_APERTURE):
        t.result("aperture", "BAR0 isn't an assigned memory range of at least 8 MB", bar0=repr(ap))
        t.skip("no usable BAR0")
    with t.rig.batch() as b:
        io = [(name, b.io_read(io_base + off, 4)) for off, name in APERTURE_REGS]
    t.result("aperture register block", ap.start + REG_BLOCK0_IN_APERTURE)
    # one read at a time, so a stall shows which register it was
    for (off, name), (_, r) in zip(APERTURE_REGS, io):
        t.note(f"reading {name} through the aperture")
        value = t.rig.read32(ap.start + REG_BLOCK0_IN_APERTURE + off)
        t.result(f"{name} via aperture", value, via_io=r.value, same=value == r.value)
