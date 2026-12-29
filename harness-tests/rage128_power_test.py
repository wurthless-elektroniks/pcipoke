#!/usr/bin/env python3
"""device-tests/rage128_power.py against a mock card with registers, PLLs, a ROM, a raster and an interrupt line. It
checks the suite's sequences (INTA never left asserted, everything put back, no register it means to leave alone
read) and that cards that behave differently give different results. It says nothing about the real card.

    python3 harness-tests/rage128_power_test.py [-v]
"""
import json
import os
import random
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import rage128_cce_pio_test as pt  # noqa: E402
from rage128_wait_until_test import Batch, plain  # noqa: E402
from pcipoke import AgentError, pci  # noqa: E402
from pcipoke.runner import Runner, load_tests  # noqa: E402

ROM_ADDR, IRQ = 0xDA000000, 11
SUITE = os.path.join(pt.ROOT, "device-tests", "rage128_power.py")
POST = {0: 1, 1: 2, 2: 4, 3: 8, 4: 3, 5: 16, 6: 6, 7: 12}
UNTOUCHED = {0x04, 0x84, 0x98, 0xB4} | set(range(0xC00, 0xC40)) | set(range(0x1000, 0x1400)) | set(range(0x17C0, 0x17E4))


class Card:
    """again: a bit comes back while its cause lasts. now: VLINE set to the current line comes up at once. shared:
    acknowledging VBLANK clears CRTC_STATUS bit 1 too. survives: registers a reset leaves alone. idle_level: GUI_IDLE
    comes up whenever the engine is idle. blind: the interrupt controller never sees the card."""

    def __init__(self, again=False, now=False, shared=False, survives=(), idle_level=False, blind=False, unmasked=False,
                 set_up=True):
        self.again, self.now_too, self.shared, self.survives = again, now, shared, survives
        self.idle_level, self.blind, self.unmasked = idle_level, blind, unmasked
        self.r, self.reboots, self.us, self.lines = {}, 0, 0.0, 0.0
        rng = random.Random(3)
        self.rom = b"\x55\xAA\x80" + bytes(rng.getrandbits(8) for _ in range(0x12800 - 3)) + bytes(0x20000 - 0x12800)
        self.power_on()
        if set_up:
            self.r.update({0x200: 0x4F0063, 0x208: 0x01DF020C, 0x20C: 0x000201E9})
            self.pll[2:9] = [0, 0, 0x23, 0x300EF, 0, 0, 0][1:] + [3]
            self.pll[3], self.pll[4] = 0x23, 0x300EF

    def power_on(self):
        self.r = {**{reg: 0xDEAD for reg in range(0x1400, 0x2000, 4)}, 0x7FC: 0x400010A1,
                  **{reg: self.r[reg] for reg in self.survives if reg in self.r}}
        self.pll = [0] * 64
        self.status = self.save = self.busy_until = 0
        self.cfg = {0x3C: IRQ, 0x30: 0}

    # the raster runs on the PLL
    def rate(self):
        if self.pll[8] & 3 != 3:
            return 33e6 / 800 / 1e6
        div = self.pll[4 + (self.r.get(8, 0) >> 8 & 3)]
        ref = self.pll[3] & 0x3FF
        return 29.498 * (div & 0x7FF) / (ref or 1) / POST[div >> 16 & 7] / 800

    total = property(lambda self: (self.r.get(0x208, 0) & 0x7FF) + 1)
    line = property(lambda self: int(self.lines) % self.total)
    busy = property(lambda self: self.us < self.busy_until)
    asserted = property(lambda self: bool(self.status & self.r.get(0x40, 0)))

    def causes(self, line):
        sync = self.r.get(0x20C, 0) & 0x7FF
        return (line >= 480) | (line == self.r.get(0x210, 0) & 0x7FF) << 1 | (sync <= line < sync + 2) << 2

    def advance(self, us):
        was_busy = self.busy
        while us > 0:
            step = min(us, 5000)
            us -= step
            self.us += step
            end = self.lines + step * self.rate()
            for n in range(int(self.lines) + 1, int(end) + 1) if end - self.lines < 3000 else ():
                came = self.causes(n % self.total) & ~self.causes((n - 1) % self.total)
                self.status |= came
                self.save |= came & 1
            self.lines = end
        if was_busy and not self.busy or self.idle_level and not self.busy:
            self.status |= 1 << 19
        if self.again:
            self.status |= self.causes(self.line)

    def write(self, reg, value, width=4):
        old = self.r.get(reg & ~3, 0)
        shift = 8 * (reg & 3)
        lanes = (1 << 8 * width) - 1 << shift
        value = value << shift & lanes
        reg &= ~3
        if reg == 0x0C:
            i = self.r.get(8, 0)
            if i & 0x80:
                self.pll[i & 0x3F] = self.pll[i & 0x3F] & ~lanes | value & ~0x8000
            return
        if reg == 0x44:
            self.status &= ~value
            if self.shared and value & 1:
                self.save = 0
            return
        if reg == 0x5C:
            if value & 2:
                self.save = 0
            return
        if reg >= 0x1400 and reg == 0x1598:
            self.busy_until = max(self.us, self.busy_until) + (value >> 16) * (value & 0xFFFF) / 360 + 1
            self.status &= ~(1 << 19) if self.idle_level else 0xFFFFFFFF
        self.r[reg] = old & ~lanes | value
        if reg == 0x210:
            self.r[reg] &= 0x7FF
            if self.now_too and value & 0x7FF == self.line:
                self.status |= 2

    def read(self, reg):
        assert reg not in UNTOUCHED and reg not in (0x7DC, 0x7E0), f"read of {reg:#x}"
        if reg == 0x0C:
            return self.pll[self.r.get(8, 0) & 0x3F]
        return {0x44: self.status, 0x5C: int(self.line >= 480) | self.save << 1,
                0x210: self.r.get(0x210, 0) | self.line << 16, 0x214: (int(self.lines) + 1) // self.total,
                0x184: 0, 0x1740: 0x40 | self.busy << 31}.get(reg, self.r.get(reg, 0))


class Rig(pt.Rig):
    """An access takes a microsecond, or up to 4 ms if a pause gets in the way."""

    def __init__(self, model):
        super().__init__(model)
        rom = self.info.devices[0].bars[6]
        rom.start, rom.size = ROM_ADDR, 0x20000

    def step(self):
        phase = self.m.us % 8000
        self.m.advance(8001 - phase if phase > 4000 else 1)
        self.held = getattr(self, "held", 0) + 1 if self.m.asserted else 0
        assert self.held < 60, "INTA left asserted"

    def read(self, addr, width=4):
        self.step()
        return self.m.read((addr - pt.REGS) & ~3) >> 8 * (addr & 3) & (1 << 8 * width) - 1

    def read8(self, addr):
        return self.read(addr, 1)

    def read32(self, addr):
        return self.read(addr)

    def write(self, addr, value, width=4):
        self.step()
        self.m.write(addr - pt.REGS, value, width)

    def write32(self, addr, value):
        self.write(addr, value)

    def write8(self, addr, value):
        self.write(addr, value, 1)

    def batch(self):
        return Batch(self)

    def delay(self, us):
        self.m.advance(us)

    def poll(self, addr, mask, expect, timeout_us=100000, width=4):
        end = self.m.us + timeout_us
        while True:
            v = self.read(addr, width)
            if v & mask == expect:
                return v
            if self.m.us > end:
                raise AgentError(5, v, "POLL")
            self.m.advance(3)

    def io_read(self, port, width=1):
        self.step()
        requests = 0 if self.m.blind else self.m.asserted << IRQ
        mask = 0xFFFF & ~(1 << IRQ if self.m.unmasked else 0)
        return {0x20: requests, 0xA0: requests >> 8, 0x21: mask, 0xA1: mask >> 8, 0x4D0: 0, 0x4D1: 1 << IRQ - 8}[port] & 0xFF

    def cfg_read(self, bdf, off, width=4):
        return self.m.cfg.get(off, 0)

    def cfg_write(self, bdf, off, value, width=4):
        self.m.cfg[off] = value

    def read_block(self, addr, length, width=4):
        assert addr == ROM_ADDR and self.m.cfg[0x30] & 1, "ROM read while it's off"
        return self.m.rom[:length]

    def reboot(self, *args, **kwargs):
        self.m.reboots += 1
        self.m.power_on()


def run(model, ready=True):
    res = tempfile.mkdtemp()
    out = open(os.devnull, "w")
    runner = Runner(Rig(model), res, out=out)
    runner.boot_state = {runner.rig.info.devices[0].name: {"r128_init": {"ok": True}} if ready else {}}
    runner.booted_for = runner._boot_key(runner.rig.info)
    stdout, sys.stdout = sys.stdout, out
    try:
        for t in load_tests([SUITE]):
            runner.run_test(t)
    finally:
        sys.stdout = stdout
    runner.close()
    with open(os.path.join(res, "failures.jsonl")) as f:
        failed = {(r["test"], str(r["case"])): r.get("traceback") or r.get("message") or r.get("check") for r in map(json.loads, f)}
    with open(os.path.join(res, "results.jsonl")) as f:
        got = {(r["test"][5:], str(r["case"]), r["what"]): plain(r["value"]) for r in map(json.loads, f)}
    counts = {k: sum(v[k] for v in runner.summary.values()) for k in ("pass", "fail", "error", "hang", "crash", "skip")}
    return failed, got, counts


def main():
    check = pt.check
    pci.find_upstream_bridge = lambda rig, bdf: None
    pci.bar_registers = lambda rig, bdf: [0] * 6
    pci.set_command_bits = lambda rig, bdf, bits, clear=0: 3

    model = Card()
    failed, got, counts = run(model)
    check(counts["skip"] == 1 and counts["pass"] == sum(counts.values()) - 1, f"every case but the cold one passes ({counts})")
    for k, v in failed.items():
        print("    ", *k, str(v)[-600:])
    if "-v" in sys.argv:
        for k, v in got.items():
            print("   ", *k, str(v)[:230])
    check(model.reboots == 3 and model.r[0x40] == 0 and model.cfg[0x30] == 0, "three reboots, interrupts and ROM off")
    check(model.pll[4] == 0x300EF and model.pll[8] & 3 == 3 and not model.r[8] >> 8 & 3, "the pixel clock put back")
    check(got["power_dump", "marked", "kept over the reset"] == [], "nothing survives a reset")
    check([got["int_when", c, "line"] for c in ("vblank", "vsync", "vline-0", "vline-479", "vline-480", "vline-524",
                                                      "vline-525")] == [480, 0x1E9, 0, 479, 480, 524, None],
          "the lines where the bits come up")
    check(not any(got["int_now", "None", "VLINE"][k] for k in ("at once", "a few lines on")), "VLINE set to this line waits")
    base = got

    _, got, _ = run(Card(survives=(0x147C, 0x7FC)))
    check(got["power_dump", "marked", "kept over the reset"] == ["0x147c", "0x07fc"], "registers that survive a reset are found")
    for what, model, key in [("a bit that comes back", Card(again=True), ("int_again", "vblank", "status, line")),
                             ("VLINE coming up at once", Card(now=True), ("int_now", "None", "VLINE")),
                             ("one latch for both VBLANKs", Card(shared=True), ("int_ack", "vblank", "GEN_INT_STATUS, CRTC_STATUS")),
                             ("GUI_IDLE as a level", Card(idle_level=True), ("int_idle", "nothing", "GUI_IDLE, busy"))]:
        _, got, _ = run(model)
        check(got[key] != base[key], f"{what}: a different result")
    _, got, _ = run(Card(blind=True))
    check(("int_line", "vline", "INTA") in got, "INTA that can't be seen is said to be")
    _, _, counts = run(Card(unmasked=True))
    check(counts["skip"] == 5, f"an IRQ in use is left alone ({counts})")
    failed, got, counts = run(Card(set_up=False), ready=False)
    check(("power_dump", "cold", "before PLL") in got, f"the cold dump runs without the set-up ({counts})")
    print(f"\n{pt.failures} failure(s)")
    return 1 if pt.failures else 0


if __name__ == "__main__":
    sys.exit(main())
