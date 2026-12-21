#!/usr/bin/env python3
"""device-tests/rage2_clocks.py and tools/rage2_clocks_report.py against mock cards with clocks of their own and a
mock network that answers late. Checks the crystal, engine and memory clocks the report gives, that the PLLs are
only read, and that the CRTC is put back.

    python3 harness-tests/rage2_clocks_test.py [-v]
"""
import os
import random
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(ROOT, "client"))
sys.path.insert(0, os.path.join(ROOT, "tools"))
import mach64_dump_test as dt  # noqa: E402
import rage2_clocks_report as rep  # noqa: E402
import rage2_fields_test as ft  # noqa: E402
from pcipoke import AgentError  # noqa: E402
from pcipoke.runner import Runner, load_tests  # noqa: E402

failures = 0
# PLL registers after each card's bring-up (_boot.py), 0x10 up as far as they matter
GU = [0xAD, 0xD5, 0x21, 0x14, 0x9A, 0x03, 0xFB, 0xE8, 0xC4, 0, 0, 0xE1, 0xA6, 0x1B, 0, 0]
GV = [0xAD, 0xD5, 0x1F, 0x64, 0xB4, 0xA3, 0xFF, 0xDA, 0xF5, 0, 0, 0xC1, 0xA6, 0x1B, 0, 0,
      0, 0, 0x80, 0, 0x10, 0xA2, 0xCC, 0x10] + [0] * 8


def check(cond, what):
    global failures
    print(("ok   " if cond else "FAIL ") + what)
    if not cond:
        failures += 1


class Model(ft.Model):
    """A walk that takes time instead of drawing: pixels per engine clock."""

    def __init__(self, engine, per_clock):
        super().__init__()
        self.rate, self.busy_until, self.time = engine * 1e6 * per_clock, 0, 0.0

    def trap(self):
        self.busy_until = self.time + 50e-6 + 8191 * (self.lnth & 0x7FFF) / self.rate


class Rig(ft.Rig):
    """crystal: MHz; frames: False for a CRTC that never blanks."""

    def __init__(self, model, pll, crystal, frames=True):
        super().__init__(model)
        self.card.pll = (pll * 2)[:32] if len(pll) == 16 else list(pll)
        self.rng, self.frames, self.crtc, self.crtc_log = random.Random(1), frames, {0x1C: 0x4A000240}, []
        self.vclk = rep.clocks(self.card.pll, crystal)[2] * 1e6

    def late(self):
        self.m.time += self.rng.uniform(0.0002, 0.0007)         # the reply's way back

    def read(self, addr, width=4):
        off = addr - ft.REGS
        return self.crtc.get(off, 0) if 0 <= off < 0x20 else super().read(addr, width)

    def write(self, addr, value, width=4):
        off = addr - ft.REGS
        if 0 <= off < 0x20:
            self.crtc[off] = value
            self.crtc_log.append((off, value))
        else:
            super().write(addr, value, width)

    def poll(self, addr, mask, expect, timeout_us=100000, width=4):
        off, m = addr - ft.REGS, self.m
        if off == 0x18:
            if not self.frames or not self.crtc[0x1C] & 0x02000000:
                raise AgentError(5, 0, "POLL")
            total, disp = (self.crtc[8] & 0x7FF) + 1, (self.crtc[8] >> 16 & 0x7FF) + 1
            line = ((self.crtc[0] & 0x1FF) + 1) * 8 / self.vclk
            at = m.time / line % total
            blank = at >= disp
            if blank != bool(expect):
                m.time += ((disp if expect else total) - at) * line + 1e-9
            if expect:
                self.late()
            return expect
        if off == 0x338 and m.busy_until > m.time:
            if m.busy_until - m.time > timeout_us / 1e6:
                m.time += timeout_us / 1e6
                raise AgentError(5, 1, "POLL")
            m.time = m.busy_until
            self.late()
            return 0
        return super().poll(addr, mask, expect, timeout_us, width)


def run(rig):
    res = tempfile.mkdtemp()
    runner = Runner(rig, res, out=open(os.devnull, "w"))
    runner.boot_state = {rig.info.devices[0].name: {"gu_init": {"ok": True, "vram_bytes": 4 << 20}}}
    runner.booted_for = runner._boot_key(rig.info)
    for t in load_tests([os.path.join(ROOT, "device-tests", "rage2_clocks.py")]):
        g = t.fn.__globals__
        g["now"] = lambda: rig.m.time
        g["sleep"] = lambda s: setattr(rig.m, "time", rig.m.time + s)
        runner.run_test(t)
    runner.close()
    return runner.summary, res


def main():
    e, m, v = rep.clocks(GU)
    check(abs(e - 66.82) < 0.01 and e == m and abs(v - 25.17) < 0.01, f"II+DVD's PLLs: engine {e:.2f}, memory {m:.2f}, VCLK {v:.2f}")
    e, m, v = rep.clocks(GV)
    check(abs(e - 74.82) < 0.01 and abs(m - 83.14) < 0.01 and abs(v - 25.17) < 0.01,
          f"IIC PCI's PLLs: engine {e:.2f}, memory {m:.2f}, VCLK {v:.2f}")
    cards = []
    for name, pll, crystal in (("II+DVD", GU, 14.307), ("IIC", GV, 14.3182)):
        engine = rep.clocks(pll, crystal)[0]
        rig = Rig(Model(engine, 1.25), pll, crystal)
        s, res = run(rig)
        check(len(s) == 3 and all(c["pass"] == 1 for c in s.values()), f"{name}: the cases pass")
        c = rep.card(res)
        c["name"] = name
        cards.append(c)
        check(abs(c["crystal"] / crystal - 1) < 1e-4, f"{name}: crystal {c['crystal']:.4f} for {crystal}")
        check(rig.crtc[0x1C] == 0x4A000240 and not any(k == "reg" and off == 0x91 and value & 2 for k, off, value, _ in rig.card.writes),
              f"{name}: CRTC put back, PLL writes never enabled")
        check(not any(value & 0x02000000 and not value & 0x04000000 for off, value in rig.crtc_log[:-1] if off == 0x1C),
              f"{name}: the CRTC never fetches pixels")
        check(abs(c["rate"] / engine / 1.25 - 1) < 5e-4, f"{name}: {c['rate'] / engine:.4f} pixels a clock for 1.25")
    text = rep.report(cards)
    check("walks 1.12" in text and "memory clocks 1.24" in text, "the report compares the cards")
    if "-v" in sys.argv:
        print(text)
    s, res = run(Rig(Model(66.8, 1), GU, 14.3182, frames=False))
    check(all(c["pass"] == 1 for c in s.values()) and "crystal" not in rep.card(res) and "not measured" in rep.report([rep.card(res)]),
          "a CRTC that never blanks is logged, and the walk still runs")
    s, res = run(Rig(Model(6.68, 1), GU, 14.3182))
    check("rate" not in rep.card(res), "a walk that outlasts the wait is logged as stuck")
    print(f"\n{failures} failure(s)")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
