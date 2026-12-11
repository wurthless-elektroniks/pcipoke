#!/usr/bin/env python3
"""Tests for _boot.py's RAGE II+DVD setup (rage2dvd_bios_init) against a mock card
(no agent needed). Reuses the mock from mach64_dump_test.py.

    python3 harness-tests/mach64_setup_test.py
"""
import importlib.util
import io
import os
import sys
from contextlib import redirect_stdout

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(ROOT, "client"))
import mach64_dump_test as dt  # noqa: E402

failures = 0


def check(cond, what):
    global failures
    print(("ok   " if cond else "FAIL ") + what)
    if not cond:
        failures += 1


def load_boot():
    spec = importlib.util.spec_from_file_location("boot_under_test", os.path.join(ROOT, "device-tests", "_boot.py"))
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


# The real card's power-on state (pcipoke run 20261210-131526, mach64_dump.py): the BIOS capture
# that _mach64_gu_bios_init.py came from ran against these values.
POWER_ON_REGS = {0x000: 0x00000000, 0x004: 0x00000000, 0x008: 0x00000000, 0x00c: 0x00000000, 0x014: 0x00000000,
                 0x018: 0x00000000, 0x01c: 0x04000000, 0x020: 0x00000000, 0x024: 0x00000000, 0x02c: 0x00000000,
                 0x034: 0x00000000, 0x078: 0x00003f30, 0x080: 0x00000000, 0x084: 0x00000000, 0x090: 0x00cc0000,
                 0x094: 0x00000000, 0x098: 0x00000000, 0x0a0: 0x80000001, 0x0ac: 0x00000000, 0x0b0: 0x00081878,
                 0x0c4: 0x07010080, 0x0d0: 0x00000008, 0x0dc: 0x00003502, 0x0e0: 0x9a004755, 0x0e4: 0x00000017}
POWER_ON_PLL = [0xcc, 0xcc, 0x24, 0xdf, 0xf6, 0x04, 0x00, 0xfd, 0x8e, 0x9e, 0x65, 0x05, 0x22, 0x00, 0x00, 0x00]


class SetupCard(dt.MockCard):
    """Adds PLL writes, a 4 MB VRAM that only works once SGRAM is set up with the
    wanted EXT_MEM_CNTL byte 3, and aliasing when MEM_CNTL claims more than 4 MB."""

    def __init__(self, good_byte3=0x25):
        super().__init__()
        self.regs.update({k: 0 for k in self.regs})
        self.regs.update(POWER_ON_REGS)
        self.pll = list(POWER_ON_PLL) * 4
        self.good_byte3 = good_byte3
        self.vram = {}
        self.delays = 0

    def reg_write(self, off, value, width):
        super().reg_write(off, value, width)
        if off == 0x92 and self.regs[0x90] & 0x200:              # PLL data with write enable
            self.pll[(self.regs[0x90] >> 10) & 0xF] = value & 0xFF

    def reg_read(self, off, width):
        v = super().reg_read(off, width)
        if off == 0xD0:                     # GEN_TEST_CNTL bit 3 is read-only 1 on the real card
            v |= 0x8
        return v

    def vram_ok(self):
        return (self.regs[0xAC] >> 24) == self.good_byte3 and self.regs[0xB0] & 0xF in (0x7, 0x9, 0xB)

    def vram_addr(self, off):
        return off % (4 << 20)


class SetupRig(dt.MockRig):
    def write(self, addr, value, width=4):
        base = dt.APER
        if base <= addr < base + (4 << 20):
            if self.card.vram_ok():
                self.card.vram[self.card.vram_addr(addr - base)] = value
            return
        raise AssertionError(f"unexpected memory write at {addr:#x}")

    def read(self, addr, width=4):
        base = dt.APER
        if base <= addr < base + (4 << 20):
            if not self.card.vram_ok():
                return 0xFFFFFFFF
            return self.card.vram.get(self.card.vram_addr(addr - base), 0)
        return super().read(addr, width)

    def delay(self, us):
        self.card.delays += us

    def batch(self):
        b = super().batch()
        return b


def run_boot(card, env=None):
    rig = SetupRig(card)
    boot = load_boot()
    state = {}
    old = os.environ.get("PCIPOKE_CARD_SETUP")
    if env is not None:
        os.environ["PCIPOKE_CARD_SETUP"] = env
    try:
        out = io.StringIO()
        with redirect_stdout(out):
            boot.boot(rig, state)
    finally:
        if old is None:
            os.environ.pop("PCIPOKE_CARD_SETUP", None)
        else:
            os.environ["PCIPOKE_CARD_SETUP"] = old
    return state, out.getvalue()


def main():
    card = SetupCard(good_byte3=0x25)
    state, text = run_boot(card)
    print(text, end="")
    name = next(iter(state))
    gu = state[name].get("gu_init")
    check(gu is not None, "setup ran for 1002:4755")
    check(gu["ok"] and gu["ext_mem_cntl_byte3"] == 0x25, "bit 29 clear failed, bit 29 set passed and was kept")
    check([t["ext_mem_cntl_byte3"] for t in gu["tries"]] == [0x05, 0x25], "tried in the BIOS's order")
    check(gu["tries"][0]["bad"] > 0, "the failing try reported its bad offsets")
    check(card.pll[2] == 0x21 and card.pll[4] == 0x9A, "PLL_REF_DIV 0x21 and MCLK_FB_DIV 0x9A programmed")
    check(gu["pll"] == gu["expected_pll"], "every PLL reads back as the emulated BIOS left it")
    check(card.regs[0xB0] & 0xF == 0x7, "MEM_CNTL size code 7 (4 MB)")
    check(card.regs[0xAC] >> 24 == 0x25, "EXT_MEM_CNTL byte 3 left at the passing value")
    for reg in ("BUS_CNTL", "MEM_ADDR_CONFIG", "MEM_CNTL", "GEN_TEST_CNTL", "CONFIG_STAT0", "EXT_MEM_CNTL"):
        check(gu["regs"][reg] == gu["expected"][reg], f"{reg} {gu['regs'][reg]:#x} as expected")
    check(card.regs[0x90] & 0xFF00 == 0, "CLOCK_CNTL PLL index left at 0, write enable clear")
    check(card.delays >= 100_000, f"BIOS waits replayed ({card.delays} us in all)")
    check("VRAM test passed" in text and "emulated BIOS left" not in text, "printout: pass, no readback differences")

    card2 = SetupCard(good_byte3=0x05)
    state2, _ = run_boot(card2)
    gu2 = state2[next(iter(state2))]["gu_init"]
    check(gu2["ok"] and len(gu2["tries"]) == 1, "bit 29 clear passing stops after one try")

    card3 = SetupCard(good_byte3=0x99)
    state3, text3 = run_boot(card3)
    gu3 = state3[next(iter(state3))]["gu_init"]
    check(not gu3["ok"] and "engine and VRAM tests will skip" in text3, "no setting works: not ok, said so")

    card4 = SetupCard()
    state4, text4 = run_boot(card4, env="0")
    check("gu_init" not in state4[next(iter(state4))] and "skipped" in text4, "PCIPOKE_CARD_SETUP=0 skips the setup")
    check(card4.pll[4] != 0x9A, "and leaves the PLLs alone")

    print(f"\n{failures} failure(s)")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
