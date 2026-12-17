#!/usr/bin/env python3
"""Tests for t.result()/t.save() logging and device-tests/mach64_dump.py, against
an in-process mock of a RAGE II+DVD (no agent needed).

    python3 harness-tests/mach64_dump_test.py
"""
import json
import os
import struct
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "client"))
from pcipoke.rig import Info  # noqa: E402
from pcipoke.runner import Runner, load_tests  # noqa: E402

failures = 0


def check(cond, what):
    global failures
    print(("ok   " if cond else "FAIL ") + what)
    if not cond:
        failures += 1


IO, APER, ROM_ADDR = 0xC000, 0xD0000000, 0xD8000000
BDF = 0x0104


class Result:
    def __init__(self, value=None):
        self.value = value


class MockCard:
    """Just enough of a mach64 GT-B: block 0 through I/O and the aperture, PLL
    index/data in CLOCK_CNTL bytes 1-2, a ROM decoded only while config 0x30 bit 0 is set."""

    def __init__(self):
        self.regs = {off: 0x11110000 + off for off in range(0, 0x100, 4)}
        self.regs[0xE0] = 0x9A004755        # CONFIG_CHIP_ID: rev, class, device
        self.regs[0xE4] = 0x00000005        # SGRAM
        self.regs[0x90] = 0x00000400        # CLOCK_CNTL, PLL index 1 selected
        self.pll = [0x40 + i for i in range(0x40)]
        self.pll[0x02], self.pll[0x04], self.pll[0x0B] = 0x1F, 0xB5, 0x01
        self.cfg = bytearray(256)
        struct.pack_into("<HH", self.cfg, 0, 0x1002, 0x4755)
        struct.pack_into("<H", self.cfg, 4, 0x0003)          # I/O + memory decoding on
        self.cfg[0x40] = 0x0C
        struct.pack_into("<I", self.cfg, 0x30, ROM_ADDR)
        rom = bytearray(64 << 10)
        rom[0:3] = b"\x55\xAA\x40"
        rom[0x30:0x39] = b"761295520"
        rom[0x50:0x60] = b"113-12345-678 B1"
        struct.pack_into("<H", rom, 0x18, 0x200)
        rom[0x200:0x204] = b"PCIR"
        struct.pack_into("<HH", rom, 0x204, 0x1002, 0x4755)
        struct.pack_into("<H", rom, 0x48, 0x300)
        struct.pack_into("<H", rom, 0x310, 0x400)
        rom[0x400:0x404] = b"\x1e\x37\x1f\x00"
        self.rom = bytes(rom)
        self.writes = []

    def reg_read(self, off, width):
        word = self.regs[off & ~3]
        if (off & ~3) == 0x90:
            word = (word & 0xFF00FFFF) | (self.pll[(word >> 10) & 0x3F] << 16)
        return (word >> (8 * (off & 3))) & ((1 << (8 * width)) - 1)

    def reg_write(self, off, value, width):
        self.writes.append(("reg", off, value, width))
        shift, mask = 8 * (off & 3), (1 << (8 * width)) - 1
        self.regs[off & ~3] = (self.regs[off & ~3] & ~(mask << shift)) | ((value & mask) << shift)


class MockRig:
    def __init__(self, card):
        self.card = card
        self.recorder = None
        self.info = Info({"proto_version": 1, "agent_version": "mock", "boot_id": b"\x01" * 16, "instance": 1,
                          "mem_total_kb": 65536, "mem_free_kb": 60000, "resv_base": 0, "resv_size": 0,
                          "flags": 0, "devices": [{
                              "bdf": BDF, "vendor": 0x1002, "device": 0x4755, "revision": 0x9A,
                              "header_type": 0, "class_code": 0x030000, "subsys_vendor": 0x1002,
                              "subsys_id": 0x4755, "bars": [
                                  {"start": APER, "size": 16 << 20, "flags": 0x200},
                                  {"start": IO, "size": 256, "flags": 0x100},
                                  {"start": 0, "size": 0, "flags": 0}, {"start": 0, "size": 0, "flags": 0},
                                  {"start": 0, "size": 0, "flags": 0}, {"start": 0, "size": 0, "flags": 0},
                                  {"start": ROM_ADDR, "size": 64 << 10, "flags": 0x200}]}]})

    # config space
    def cfg_read(self, bdf, off, width=4):
        return int.from_bytes(self.card.cfg[off:off + width], "little")

    def cfg_write(self, bdf, off, value, width=4):
        self.card.writes.append(("cfg", off, value, width))
        self.card.cfg[off:off + width] = value.to_bytes(width, "little")

    def cfg_dump(self, bdf):
        return bytes(self.card.cfg)

    # I/O
    def io_read(self, port, width=1):
        assert IO <= port < IO + 256, hex(port)
        return self.card.reg_read(port - IO, width)

    def io_write(self, port, value, width=1):
        assert IO <= port < IO + 256, hex(port)
        self.card.reg_write(port - IO, value, width)

    # memory
    def read32(self, addr):
        return self.read(addr, 4)

    def read(self, addr, width=4):
        if APER + 0x7FFC00 <= addr < APER + 0x800000:
            return self.card.reg_read(addr - APER - 0x7FFC00, width)
        raise AssertionError(f"unexpected memory read at {addr:#x}")

    def read_block(self, addr, length, width=4):
        assert addr == ROM_ADDR
        if self.card.rom is None:
            raise RuntimeError("mock: ROM read failed")
        return self.card.rom[:length] if self.card.cfg[0x30] & 1 else b"\xff" * length

    def batch(self):
        rig = self

        class Batch:
            def __enter__(self):
                return self

            def __exit__(self, *exc):
                return False

            def __getattr__(self, name):
                fn = getattr(rig, name)
                return lambda *a, **k: Result(fn(*a, **k))
        return Batch()


def run(card):
    rig = MockRig(card)
    out = tempfile.mkdtemp()
    runner = Runner(rig, out, out=open(os.devnull, "w"))
    for t in load_tests([os.path.join(ROOT, "device-tests", "mach64_dump.py")]):
        runner.run_test(t)
    runner.close()
    with open(os.path.join(out, "results.jsonl")) as f:
        lines = [json.loads(x) for x in f]
    return runner, out, lines


def main():
    card = MockCard()
    clock_before = card.regs[0x90]
    rom_bar_before = struct.unpack_from("<I", card.cfg, 0x30)[0]
    runner, out, lines = run(card)
    counts = {k: sum(v[k] for v in runner.summary.values()) for k in ("pass", "fail", "error", "hang", "skip")}
    check(counts["error"] == 0 and counts["fail"] == 0, f"no errors or failures ({counts})")
    check(counts["pass"] == 5, "all five cases ran")
    check(not os.path.getsize(os.path.join(out, "failures.jsonl")), "failures.jsonl is empty")
    by = {(x["test"], x["case"], x["what"]): x for x in lines}
    check(runner.results_logged == len(lines), f"{len(lines)} results logged")

    mc = by[("mach64_dump_regs", "block0", "MEM_CNTL")]
    check(mc["value"]["value"] == card.regs[0xB0] and mc["imac_iic_writes"]["hex"] == "0x6211b3",
          "MEM_CNTL logged with the iMac value beside it")
    cid = by[("mach64_dump_regs", "block0", "CONFIG_CHIP_ID decoded")]
    check(cid["value"]["chip_type"]["value"] == 0x4755 and cid["matches_pci_device"] is True, "chip ID decoded")
    check(by[("mach64_dump_regs", "block0", "memory type (CONFIG_STAT0 bits 2:0)")]["value"] == "SGRAM",
          "memory type named")
    check(not any(w[1] == 0xC0 for w in card.writes) and ("mach64_dump_regs", "block0", "DAC_REGS") not in by,
          "DAC_REGS not touched")

    ref = by[("mach64_dump_regs", "pll", "PLL 0x02 PLL_REF_DIV")]
    check(ref["value"]["value"] == 0x1F, "PLL_REF_DIV read through CLOCK_CNTL")
    check(by[("mach64_dump_regs", "pll", "PLL 0x1f")]["value"]["value"] == 0x40 + 0x1F, "PLL 0x1F read")
    check(by[("mach64_dump_regs", "pll", "MCLK if the PLLs are programmed (MHz)")]["value"] == 83.6,
          "MCLK worked out as 83.6 MHz for the iMac values")
    check(card.regs[0x90] == clock_before, "CLOCK_CNTL put back")
    check(not any(w[0] == "reg" and w[1] == 0x91 and w[2] & 2 for w in card.writes), "PLL write enable never set")
    check(all(w[0] == "cfg" and w[1] == 0x30 or w[0] == "reg" and w[1] == 0x91 for w in card.writes),
          "only config 0x30 and CLOCK_CNTL byte 1 written")

    check(struct.unpack_from("<I", card.cfg, 0x30)[0] == rom_bar_before, "ROM BAR put back")
    f = by[("mach64_dump_rom", None, "file rom.bin")]
    with open(os.path.join(out, f["value"]), "rb") as fh:
        check(fh.read() == card.rom, "ROM saved whole to " + f["value"])
    check(by[("mach64_dump_rom", None, "ATI signature at 0x30")]["value"] == "761295520", "ATI signature")
    check(any("113-12345-678" in s for s in by[("mach64_dump_rom", None, "ROM strings (first 1 KB)")]["value"]),
          "part number string found")
    check(by[("mach64_dump_rom", None, "ROM PCI data structure")]["value"]["device"]["value"] == 0x4755, "PCIR")

    ap = by[("mach64_dump_aperture", None, "CONFIG_STAT0 via aperture")]
    check(ap["same"] is True, "aperture and I/O agree")
    check(by[("mach64_dump_pci", None, "config 0x40")]["value"]["value"] == 0x0C, "config 0x40 logged")
    card_line = by[("mach64_dump_pci", None, "card")]
    check("1002:4755" in card_line["device"] and card_line["device_id"]["value"] == 0x4755,
          "the line's device field isn't overwritten")
    try:
        from pcipoke.testing import Context
        Context(None, None, None).result("x", 1, case=2)
        check(False, "reserved field names refused")
    except ValueError:
        check(True, "reserved field names refused")

    # results survive an error in the case
    card2 = MockCard()
    card2.rom = None                     # read_block raises
    runner2, out2, lines2 = run(card2)
    errs = runner2.summary["mach64_dump_rom"]["error"]
    check(errs == 1, "a broken ROM read is an error")
    check(any(x["test"] == "mach64_dump_rom" and x["what"] == "ROM BAR register" for x in lines2),
          "results logged before the error are kept")
    check(struct.unpack_from("<I", card2.cfg, 0x30)[0] == rom_bar_before, "ROM BAR put back after the error")

    # no card: everything skips, nothing logged
    card3 = MockCard()
    rig3 = MockRig(card3)
    rig3.info.devices = []
    out3 = tempfile.mkdtemp()
    r3 = Runner(rig3, out3, out=open(os.devnull, "w"))
    for t in load_tests([os.path.join(ROOT, "device-tests", "mach64_dump.py")]):
        r3.run_test(t)
    r3.close()
    # requires= skips a whole test once, so the two-case register dump counts one skip: four in all
    check(sum(v["skip"] for v in r3.summary.values()) == 4 and not os.path.exists(os.path.join(out3, "results.jsonl")),
          "no card: four skips (one per test), no results file")

    print(f"\n{failures} failure(s)")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
