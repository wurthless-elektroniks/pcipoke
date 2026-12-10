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
"""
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


# Card-specific bring-up, run after the generic part: {(vendor, device): function(rig, dev, card_state)}
CARD_SETUP = {
    (0x1002, 0x5245): rage128_of_init,      # Rage 128 GL PCI ("RE"), Apple OEM card
}


def boot(rig, state):
    cards = [d for d in rig.info.devices if d.is_display and d.bdf >> 8 != 0]
    if not cards:
        print("    no add-in display cards")
    for dev in cards:
        card = generic_card_setup(rig, dev)
        extra = CARD_SETUP.get((dev.vendor, dev.device))
        if extra:
            extra(rig, dev, card)
        state[dev.name] = card
