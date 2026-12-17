#!/usr/bin/env python3
"""Tests for _boot.py's mach64 GT-B setup (mach64_gt_bios_init) against mock RAGE II+DVD and
RAGE IIC PCI cards (no agent needed). Reuses the mock from mach64_dump_test.py.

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


# The real cards' power-on states (mach64_dump.py runs 20261210-131526 and 20261217-140607): the BIOS
# captures that _mach64_gu_bios_init.py and _mach64_gv_bios_init.py came from ran against these.
GU_POWER_ON_REGS = {0x000: 0x00000000, 0x004: 0x00000000, 0x008: 0x00000000, 0x00c: 0x00000000, 0x014: 0x00000000,
                    0x018: 0x00000000, 0x01c: 0x04000000, 0x020: 0x00000000, 0x024: 0x00000000, 0x02c: 0x00000000,
                    0x034: 0x00000000, 0x078: 0x00003f30, 0x080: 0x00000000, 0x084: 0x00000000, 0x090: 0x00cc0000,
                    0x094: 0x00000000, 0x098: 0x00000000, 0x0a0: 0x80000001, 0x0ac: 0x00000000, 0x0b0: 0x00081878,
                    0x0c4: 0x07010080, 0x0d0: 0x00000008, 0x0dc: 0x00003502, 0x0e0: 0x9a004755, 0x0e4: 0x00000017}
GU_POWER_ON_PLL = [0xcc, 0xcc, 0x24, 0xdf, 0xf6, 0x04, 0x00, 0xfd, 0x8e, 0x9e, 0x65, 0x05, 0x22, 0x00, 0x00, 0x00]
GV_POWER_ON_REGS = {0x000: 0x00000000, 0x004: 0x00000000, 0x008: 0x00000000, 0x00c: 0x00000000, 0x014: 0x00000000,
                    0x018: 0x00000000, 0x01c: 0x04000000, 0x020: 0x00000000, 0x024: 0x00000000, 0x02c: 0x00000000,
                    0x034: 0x00000000, 0x078: 0x00003fd5, 0x080: 0x00000000, 0x084: 0x00000000, 0x090: 0x00cc0000,
                    0x094: 0x00100284, 0x098: 0x80230000, 0x0a0: 0x80000001, 0x0ac: 0x10000000, 0x0b0: 0x00081838,
                    0x0c4: 0x07010080, 0x0d0: 0x00000008, 0x0dc: 0x00003582, 0x0e0: 0x7a004756, 0x0e4: 0x00800094}
GV_POWER_ON_PLL = [0xcc, 0xcc, 0x24, 0xdf, 0xf6, 0x04, 0x00, 0xfd, 0x8e, 0x9e, 0x65, 0x05, 0x60, 0x00, 0x00, 0x00]


class SetupCard(dt.MockCard):
    """Adds PLL writes and a VRAM of vram_bytes that only works while works(regs) holds (the
    memory set up as the board needs), aliasing when MEM_CNTL claims more than there is."""

    def __init__(self, device, power_on_regs, power_on_pll, vram_bytes, works):
        super().__init__()
        self.device = device
        self.regs.update({k: 0 for k in self.regs})
        self.regs.update(power_on_regs)
        self.pll = list(power_on_pll) * 4
        self.vram_bytes, self.works = vram_bytes, works
        self.vram = {}
        self.delays = 0

    def reg_write(self, off, value, width):
        super().reg_write(off, value, width)
        if off == 0x92 and self.regs[0x90] & 0x200:              # PLL data with write enable
            self.pll[(self.regs[0x90] >> 10) & 0xF] = value & 0xFF

    def reg_read(self, off, width):
        v = super().reg_read(off, width)
        if off == 0xD0:                     # GEN_TEST_CNTL bit 3 is read-only 1 on the real cards
            v |= 0x8
        if self.device == 0x4756 and off == 0xAF:     # EXT_MEM_CNTL bit 28: read-only 1 on the RAGE IIC
            v |= 0x10
        elif self.device == 0x4756 and off == 0xAC and width == 4:
            v |= 0x10000000
        return v

    def vram_ok(self):
        return self.works(self.regs)

    def vram_addr(self, off):
        return off % self.vram_bytes


def dvd_card(good_byte3=0x25):
    """RAGE II+DVD: 4 MB SGRAM that works once EXT_MEM_CNTL byte 3 is good_byte3."""
    return SetupCard(0x4755, GU_POWER_ON_REGS, GU_POWER_ON_PLL, 4 << 20,
                     lambda r: (r[0xAC] >> 24) == good_byte3 and r[0xB0] & 0xF in (0x7, 0x9, 0xB))


def iic_card(vram_bytes=4 << 20, good_addr_config=0x101):
    """RAGE IIC PCI: SDRAM that works once MEM_ADDR_CONFIG is good_addr_config (HW_DEBUG either way)."""
    return SetupCard(0x4756, GV_POWER_ON_REGS, GV_POWER_ON_PLL, vram_bytes,
                     lambda r: r[0x34] & 0xFFFF == good_addr_config)


class SetupRig(dt.MockRig):
    VRAM_TOP = 0x7FFC00                     # the register block follows in the aperture

    def __init__(self, card):
        super().__init__(card)
        self.info.devices[0].device = card.device

    def write(self, addr, value, width=4):
        base = dt.APER
        if base <= addr < base + self.VRAM_TOP:
            if self.card.vram_ok():
                self.card.vram[self.card.vram_addr(addr - base)] = value
            return
        raise AssertionError(f"unexpected memory write at {addr:#x}")

    def read(self, addr, width=4):
        base = dt.APER
        if base <= addr < base + self.VRAM_TOP:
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


def check_readback(gu):
    for reg, want in gu["expected"].items():
        check(gu["regs"][reg] == want, f"{reg} {gu['regs'][reg]:#x} as expected")
    check(gu["pll"] == gu["expected_pll"], "every PLL reads back as the emulated BIOS left it")


def main():
    # ---- RAGE II+DVD
    card = dvd_card(good_byte3=0x25)
    state, text = run_boot(card)
    print(text, end="")
    gu = state[next(iter(state))].get("gu_init")
    check(gu is not None and gu["card"] == "RAGE II+DVD", "setup ran for 1002:4755")
    check(gu["ok"] and gu["ext_mem_cntl_byte3"] == 0x25 and gu["vram_bytes"] == 4 << 20,
          "4 MB with EXT_MEM_CNTL byte 3 0x25 found")
    check([(t["mem_cntl"], t["ext_mem_cntl_byte3"]) for t in gu["tries"]]
          == [(0xBB, 0x05), (0xBB, 0x25), (0xB9, 0x05), (0xB9, 0x25), (0xB7, 0x05), (0xB7, 0x25)],
          "tried in the BIOS's order, 8 and 6 MB alias")
    check(all(t["bad"] > 0 for t in gu["tries"][:-1]), "the failing tries reported their bad offsets")
    check(card.pll[2] == 0x21 and card.pll[4] == 0x9A, "PLL_REF_DIV 0x21 and MCLK_FB_DIV 0x9A programmed")
    check(card.regs[0xB0] & 0xF == 0x7, "MEM_CNTL size code 7 (4 MB)")
    check(card.regs[0xAC] >> 24 == 0x25, "EXT_MEM_CNTL byte 3 left at the passing value")
    check_readback(gu)
    check(card.regs[0x90] & 0xFF00 == 0, "CLOCK_CNTL PLL index left at 0, write enable clear")
    check(card.delays >= 100_000, f"BIOS waits replayed ({card.delays} us in all)")
    check("VRAM test passed" in text and "emulated BIOS left" not in text, "printout: pass, no readback differences")

    card2 = dvd_card(good_byte3=0x05)
    state2, _ = run_boot(card2)
    gu2 = state2[next(iter(state2))]["gu_init"]
    check(gu2["ok"] and gu2["chosen"][3] == 0x05 and len(gu2["tries"]) == 5, "bit 29 clear passing is kept first")

    card3 = dvd_card(good_byte3=0x99)
    state3, text3 = run_boot(card3)
    gu3 = state3[next(iter(state3))]["gu_init"]
    check(not gu3["ok"] and gu3["vram_bytes"] == 0 and "engine and VRAM tests will skip" in text3,
          "no setting works: not ok, said so")

    card4 = dvd_card()
    state4, text4 = run_boot(card4, env="0")
    check("gu_init" not in state4[next(iter(state4))] and "skipped" in text4, "PCIPOKE_CARD_SETUP=0 skips the setup")
    check(card4.pll[4] != 0x9A, "and leaves the PLLs alone")

    # ---- RAGE IIC PCI
    card5 = iic_card(4 << 20, good_addr_config=0x101)
    state5, text5 = run_boot(card5)
    print(text5, end="")
    gu5 = state5[next(iter(state5))].get("gu_init")
    check(gu5 is not None and gu5["card"] == "RAGE IIC PCI", "setup ran for 1002:4756")
    check(gu5["ok"] and gu5["vram_bytes"] == 4 << 20 and gu5["chosen"] == [0xB7, 0x101, 0x2, None],
          "4 MB with MEM_ADDR_CONFIG 0x101 found, first in the BIOS's order")
    check(len(gu5["tries"]) == 10 and gu5["tries"][0]["mem_addr_config"] == 0x202, "tried in the BIOS's order")
    check(card5.pll[2] == 0x1F and card5.pll[4] == 0xB4, "PLL_REF_DIV 0x1F and MCLK_FB_DIV 0xB4 programmed")
    check(card5.regs[0xB0] & 0xFF == 0xB7 and card5.regs[0x34] & 0xFFFF == 0x101 and (card5.regs[0x7C] >> 16) & 0xFF == 2,
          "MEM_CNTL, MEM_ADDR_CONFIG and HW_DEBUG left at the passing try")
    check_readback(gu5)
    check("emulated BIOS left" not in text5, "printout: no readback differences")

    card6 = iic_card(8 << 20, good_addr_config=0x202)
    state6, _ = run_boot(card6)
    gu6 = state6[next(iter(state6))]["gu_init"]
    check(gu6["ok"] and gu6["vram_bytes"] == 8 << 20 and len(gu6["tries"]) == 1, "8 MB found on the first try")

    card7 = iic_card(2 << 20, good_addr_config=0x0)
    state7, _ = run_boot(card7)
    gu7 = state7[next(iter(state7))]["gu_init"]
    check(gu7["ok"] and gu7["vram_bytes"] == 2 << 20 and gu7["chosen"][:2] == [0xB3, 0x0], "2 MB found")

    print(f"\n{failures} failure(s)")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
