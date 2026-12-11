"""Once-per-boot setup for the cards under test.

The runner calls boot(rig, state) once per rig boot (start of a run, after every
reboot, after a crash in which the rig rebooted). Tests see state as t.boot.

The rig's BIOS is set to use its onboard video only, so no add-in card's ROM
runs at POST (a Mac card's ROM couldn't anyway). The BIOS or Linux still assign
each card its address ranges (BARs); no driver claims the card, so its decoding
stays switched off. This hook does the generic part for every add-in display
card (not on bus 0, where the rig's own integrated graphic chip lives):

  - checks each address range the card has is assigned,
  - checks the bridge in front of it does not forward legacy VGA addresses
    (those belong to the onboard graphics),
  - turns on memory and I/O decoding for the ranges it has,
  - records the ranges in state[<bdf>] for tests.

Card-specific bring-up (clocks, memory controller, captured init sequences)
goes below, keyed on vendor/device, so that only fitted cards are touched.
Set PCIPOKE_CARD_SETUP=0 in the environment to skip it and leave the cards at
their power-on state (decoding is still turned on), e.g. for mach64_dump.py.
"""
import os

from pcipoke import pci


def generic_card_setup(rig, dev):
    """Returns {"bars": [...], "command": value} for the card."""
    regs = pci.bar_registers(rig, dev.bdf)
    io = mem = False
    for i, bar in enumerate(dev.bars[:6]):
        raw = regs[i]
        if bar.assigned:
            io |= bar.is_io
            mem |= bar.is_mem
        elif raw & ~0xF and raw != 0xFFFFFFFF:
            print(f"    {dev.name} BAR{i}: register holds {raw:#010x} but the kernel lists it as unassigned")
    bridge = pci.find_upstream_bridge(rig, dev.bdf)
    if bridge is not None and pci.bridge_forwards_vga(rig, bridge):
        raise RuntimeError(f"bridge {bridge.name} forwards legacy VGA to {dev.name}'s bus; "
                           "it would clash with the onboard graphics")
    bits = (pci.CMD_IO if io else 0) | (pci.CMD_MEMORY if mem else 0)
    command = pci.set_command_bits(rig, dev.bdf, bits)
    print(f"    {dev}: decoding {'I/O ' if io else ''}{'memory' if mem else ''}, command {command:#06x}")
    return {"bars": [b for b in dev.bars if b.assigned], "command": command}


# ---------------------------------------------------------------- Rage 128 GL

# Register offsets used below (ATI RAGE 128 VR/GL Register Reference Manual)
R128_MM_INDEX, R128_MM_DATA = 0x00, 0x04
R128_CLOCK_CNTL_INDEX, R128_CLOCK_CNTL_DATA = 0x08, 0x0C

# How the captured accesses reach the registers: "mmio" through BAR2 directly,
# or "io" through BAR1's MM_INDEX/MM_DATA pair, as the Mac firmware itself did
# before its BARs were assigned. Both should land on the same register file.
R128_SETUP_PATH = "mmio"


def _load_sibling(name):
    """Import a module that sits next to this file (the runner doesn't put the
    test directory on sys.path)."""
    import importlib.util
    import os
    path = os.path.join(os.path.dirname(os.path.abspath(__file__)), name + ".py")
    spec = importlib.util.spec_from_file_location(f"pcipoke_boot_{name}", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def rage128_of_init(rig, dev, card):
    """Replay the Apple Rage 128 GL Open Firmware's card setup, captured in MAME
    (macyosemite, ROM 113-57407-204) and converted by tools/mame_setup_trace.py
    into _rage128_of_init.py: PLLs and clocks, memory controller and SDRAM
    mode set, DLL, then a 640x480 8 bpp CRTC mode with the display left
    blanked (CRTC_EXT_CNTL DISPLAY_DIS). DDC and the monitor sense that
    follow in the firmware are left out. The firmware sets no byte swapping
    (CONFIG_CNTL is never written), so there's nothing Mac-only to drop.

    The firmware's reads are replayed too and compared with what MAME
    returned. Each read is one of:
      readback  every byte was written earlier in the replay: must match MAME
      power-on  some byte wasn't written yet: the card's reset value, which
                MAME only guesses, so it's reported, not judged
      pll       CLOCK_CNTL_DATA: reported only (power-on bytes, bits that don't
                read back as written, and MAME's byte-write bug at capture time)
    card["r128_init"]["ok"] (all readbacks match) gates the tests that touch
    the engine or VRAM."""
    ops = _load_sibling("_rage128_of_init").OPS
    regs, io = dev.bar(2), dev.bar(1)
    if (R128_SETUP_PATH == "io" and not io.assigned) or (R128_SETUP_PATH == "mmio" and not regs.assigned):
        raise RuntimeError(f"{dev.name}: the {R128_SETUP_PATH} BAR isn't assigned")

    reads, pll_index, written = [], 0, set()
    with rig.batch() as b:
        for delay, rw, reg, width, value in ops:
            lanes = set(range(reg, reg + width))
            if rw == "w" and reg == R128_CLOCK_CNTL_INDEX:
                pll_index = value & 0x3F
            if (reg & ~3) == R128_CLOCK_CNTL_DATA:
                kind = "pll"
            else:
                kind = "readback" if lanes <= written else "power-on"
                if rw == "w":
                    written |= lanes
            if delay:
                b.delay(delay)
            if R128_SETUP_PATH == "mmio":
                addr = regs.start + reg
                r = b.write(addr, value, width) if rw == "w" else b.read(addr, width)
            else:
                b.io_write(io.start + R128_MM_INDEX, reg & ~3, 4)
                port = io.start + R128_MM_DATA + (reg & 3)
                r = b.io_write(port, value, width) if rw == "w" else b.io_read(port, width)
            if rw == "r":
                reads.append((reg, width, value, r, kind, pll_index))

    results, ok = [], True
    for reg, width, mame, r, kind, index in reads:
        results.append({"reg": reg, "width": width, "mame": mame, "real": r.value, "kind": kind,
                        "pll": index if kind == "pll" else None})
        if kind == "readback" and r.value != mame:
            ok = False
    card["r128_init"] = {"ok": ok, "reads": results, "path": R128_SETUP_PATH}

    print(f"    {dev.name}: Rage 128 Open Firmware init replayed ({len(ops)} accesses via {R128_SETUP_PATH})")
    for x in results:
        if x["kind"] != "readback" or x["real"] != x["mame"]:
            if x["kind"] == "pll":
                where = f"PLL[{x['pll']:02x}]" + (f" byte {x['reg'] & 3}" if x["width"] < 4 else "")
            elif x["kind"] == "power-on":
                where = f"power-on {x['reg']:#06x}"
            else:
                where = f"MISMATCH {x['reg']:#06x}"
            digits = 2 * x["width"]
            same = "" if x["kind"] == "readback" else ("  same" if x["real"] == x["mame"] else "  DIFFERS")
            print(f"      {where:16} real {x['real']:#0{digits + 2}x}, MAME {x['mame']:#0{digits + 2}x}{same}")
    # A "power-on" read that returns what the replay itself writes last means the
    # card wasn't reset since an earlier replay: those reads aren't power-on values.
    last = {reg: value for _, rw, reg, width, value in ops if rw == "w" and width == 4}
    if any(x["kind"] == "power-on" and x["width"] == 4 and x["real"] != x["mame"] and last.get(x["reg"]) == x["real"]
           for x in results):
        print(f"    {dev.name}: the card still holds an earlier replay's settings (no reset since); "
              "power-on and PLL reads above aren't power-on values. Reboot the rig for those.")
    if not ok:
        print(f"    {dev.name}: readbacks differ from MAME; engine and VRAM tests will skip")


# ---------------------------------------------------------------- RAGE II+DVD

# mach64 block 0 registers (byte offsets into the I/O BAR; names as in atyfb / atiregs.h)
M64_CLOCK_CNTL, M64_BUS_CNTL, M64_EXT_MEM_CNTL, M64_MEM_CNTL = 0x90, 0xA0, 0xAC, 0xB0
M64_GEN_TEST_CNTL, M64_CONFIG_CNTL, M64_CONFIG_CHIP_ID, M64_CONFIG_STAT0 = 0xD0, 0xDC, 0xE0, 0xE4
M64_MEM_ADDR_CONFIG = 0x34
M64_REGS_IN_APERTURE = 0x7FFC00         # block 0 at the top of the 8 MB little-endian aperture

# The board: four Hitachi HM5283206FP10 (256K x 32 SGRAM, 10 ns) = 4 MB, two 64-bit banks.
# Crystal marked "14.307Z"; the BIOS assumes 14.32 MHz, so its MCLK (PLL_REF_DIV 0x21, MCLK_FB_DIV
# 0x9A) is 66.8 MHz nominal, about 66.76 MHz if the crystal really is 14.307 MHz.
GU_VRAM_BYTES = 4 << 20
GU_SIZE_CODE = 0x7                      # MEM_CNTL bits 3:0 for 4 MB (BIOS and iMac FCode: 8 B, 6 9, 4 7, 2 3)
GU_TEST_STRIDE = 0x10000


def _gu_pattern(offset):
    """A different dword for every 64 KB step, so aliasing (less memory than set) shows."""
    return ((offset >> 16) * 0x9E3779B1 + 0x5A17C3E5) & 0xFFFFFFFF


def _gu_vram_test(rig, vram, size):
    """Write a distinct dword at every 64 KB (and the last dword), then read them all back;
    then the same with every value inverted. Returns the offsets that didn't read back."""
    offsets = list(range(0x100, size, GU_TEST_STRIDE)) + [size - 4]
    bad = set()
    for invert in (0, 0xFFFFFFFF):
        with rig.batch() as b:
            for o in offsets:
                b.write(vram + o, _gu_pattern(o) ^ invert, 4)
            reads = [(o, b.read(vram + o, 4)) for o in offsets]
        bad |= {o for o, r in reads if r.value != _gu_pattern(o) ^ invert}
    return sorted(bad)


def rage2dvd_bios_init(rig, dev, card):
    """Bring up the RAGE II+DVD from the card's own BIOS POST, captured by running the BIOS in an
    x86 emulator (tools/mach64_bios_run.py) and converted by tools/mach64_bios_replay.py into
    _mach64_gu_bios_init.py: PLLs (MCLK 66.8 MHz), DLL calibration, SGRAM mode set, BUS_CNTL,
    MEM_CNTL / EXT_MEM_CNTL, CONFIG_STAT0 memory type (SGRAM), MEM_BUF_CNTL and the rest of the
    core registers, all through the I/O BAR as the BIOS does it.

    The emulated BIOS couldn't size memory (no VRAM behind it), so sizing is done here: MEM_CNTL
    gets the 4 MB code, then each EXT_MEM_CNTL byte 3 value the BIOS tries (bit 29 clear, then
    set) is followed by the BIOS's memory init block and a VRAM test through the aperture; the
    first that passes is kept. card["gu_init"]["ok"] (VRAM test passed) gates tests that touch
    VRAM or the engine. The BIOS leaves the drawing engine disabled (GEN_TEST_CNTL = 0); tests
    that use it must reset and enable it themselves (GEN_TEST_CNTL bit 8).

    Left out: the BIOS's VGA mode set, palette, DDC and its config-space write of the subsystem
    ID (0x4C)."""
    init = _load_sibling("_mach64_gu_bios_init")
    io, ap = dev.bar(1), dev.bar(0)
    if not (io.assigned and io.is_io):
        raise RuntimeError(f"{dev.name}: BAR1 (I/O) isn't assigned")
    if not (ap.assigned and ap.is_mem and ap.size > M64_REGS_IN_APERTURE):
        raise RuntimeError(f"{dev.name}: BAR0 (aperture) isn't assigned")
    chip = rig.io_read(io.start + M64_CONFIG_CHIP_ID, 4)
    if chip & 0xFFFF != dev.device:
        raise RuntimeError(f"{dev.name}: CONFIG_CHIP_ID reads {chip:#010x} through BAR1; the I/O BAR isn't decoding")

    def replay(ops):
        with rig.batch() as b:
            for delay, off, width, value in ops:
                if delay:
                    b.delay(delay)
                b.io_write(io.start + off, value, width)

    replay(init.PRE)
    tries = []
    chosen = None
    for byte3 in init.EXT_MEM_CNTL_BYTE3_TRIES:
        replay([(0, M64_MEM_CNTL, 1, init.MEM_CNTL_BYTE0_HIGH | GU_SIZE_CODE),
                (0, M64_EXT_MEM_CNTL + 3, 1, byte3)] + init.MEM_INIT)
        bad = _gu_vram_test(rig, ap.start, GU_VRAM_BYTES)
        tries.append({"ext_mem_cntl_byte3": byte3, "bad_offsets": [hex(o) for o in bad[:16]], "bad": len(bad)})
        if not bad:
            chosen = byte3
            break
    replay(init.POST)

    # Read back what matters, with the write enable clear for the PLLs
    with rig.batch() as b:
        regs = {name: b.io_read(io.start + off, 4) for name, off in (
            ("BUS_CNTL", M64_BUS_CNTL), ("MEM_ADDR_CONFIG", M64_MEM_ADDR_CONFIG), ("EXT_MEM_CNTL", M64_EXT_MEM_CNTL),
            ("MEM_CNTL", M64_MEM_CNTL), ("GEN_TEST_CNTL", M64_GEN_TEST_CNTL), ("CONFIG_CNTL", M64_CONFIG_CNTL),
            ("CONFIG_STAT0", M64_CONFIG_STAT0))}
        plls = []
        for index in range(16):
            b.io_write(io.start + M64_CLOCK_CNTL + 1, index << 2, 1)
            plls.append(b.io_read(io.start + M64_CLOCK_CNTL + 2, 1))
        b.io_write(io.start + M64_CLOCK_CNTL + 1, 0, 1)
    regs = {k: r.value for k, r in regs.items()}
    plls = [r.value for r in plls]
    # What the emulated BIOS left (MEM_CNTL with the 4 MB code, EXT_MEM_CNTL byte 3 as chosen), except
    # GEN_TEST_CNTL bit 3: read-only on the card (1 at power-on and after writing 0; run 20261210-133053).
    # First run on the card (same run): 4 MB passed with EXT_MEM_CNTL byte 3 = 0x05 (bit 29 clear).
    expected = {"BUS_CNTL": 0x73330040, "MEM_ADDR_CONFIG": 0x31, "MEM_CNTL": 0x104211B0 | GU_SIZE_CODE,
                "GEN_TEST_CNTL": 0x8, "CONFIG_STAT0": 0x15,         # GEN_TEST_CNTL bit 3 reads 1 whatever is written
                "EXT_MEM_CNTL": ((chosen or 0) << 24) | 0x010001}
    expected_pll = [0xAD, 0xD5, 0x21, 0x14, 0x9A, 0x03, 0xFB, 0xE8, 0xC4, 0x00, 0x00, 0xE1, 0xA6, 0x1B, 0x00, 0x00]
    card["gu_init"] = {"ok": chosen is not None, "ext_mem_cntl_byte3": chosen, "tries": tries,
                       "regs": regs, "pll": plls, "expected": expected, "expected_pll": expected_pll}

    print(f"    {dev.name}: RAGE II+DVD BIOS init replayed ({len(init.PRE)}+{len(init.MEM_INIT)}+{len(init.POST)} writes)")
    for t in tries:
        print(f"      4 MB, EXT_MEM_CNTL byte 3 {t['ext_mem_cntl_byte3']:#04x}: "
              + ("VRAM test passed" if not t["bad"] else f"{t['bad']} offsets wrong, first {t['bad_offsets'][:4]}"))
    for name, value in regs.items():
        if name in expected and value != expected[name]:
            print(f"      {name:16} {value:#010x}, the emulated BIOS left {expected[name]:#010x}")
    for i, (got, want) in enumerate(zip(plls, expected_pll)):
        if got != want:
            print(f"      PLL[{i:#04x}]       {got:#04x}, the emulated BIOS left {want:#04x}")
    if chosen is None:
        print(f"    {dev.name}: VRAM test failed with every setting; engine and VRAM tests will skip")


# Card-specific bring-up, run after the generic part: {(vendor, device): function(rig, dev, card_state)}
CARD_SETUP = {
    (0x1002, 0x5245): rage128_of_init,      # Rage 128 GL PCI ("RE"), Apple OEM card
    (0x1002, 0x4755): rage2dvd_bios_init,   # RAGE II+DVD (mach64 GU), PC card, ATI BIOS 113-40110-100
}


def boot(rig, state):
    cards = [d for d in rig.info.devices if d.is_display and d.bdf >> 8 != 0]
    if not cards:
        print("    no add-in display cards")
    for dev in cards:
        card = generic_card_setup(rig, dev)
        extra = CARD_SETUP.get((dev.vendor, dev.device))
        if extra and os.environ.get("PCIPOKE_CARD_SETUP", "1") == "0":
            print(f"    {dev.name}: card setup skipped (PCIPOKE_CARD_SETUP=0)")
        elif extra:
            extra(rig, dev, card)
        state[dev.name] = card
