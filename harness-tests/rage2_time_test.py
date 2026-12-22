#!/usr/bin/env python3
"""device-tests/rage2_time.py and tools/rage2_time_report.py against a mock engine that takes a set number of clocks
for a row and a pixel, behind a queue, over a network that answers late. Checks that the report gives those clocks back,
that every draw stays inside its surface, and that a plug that ends too soon is noticed.

    python3 harness-tests/rage2_time_test.py [-v]
"""
import collections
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
import rage2_clocks_report as clk  # noqa: E402
import rage2_clocks_test as ct  # noqa: E402
import rage2_fields_test as ft  # noqa: E402
import rage2_time_report as rep  # noqa: E402
from pcipoke.runner import Runner, load_tests  # noqa: E402

failures = 0
QUEUE = 20                      # draws the FIFO holds


def check(cond, what):
    global failures
    print(("ok   " if cond else "FAIL ") + what)
    if not cond:
        failures += 1


def cost(r, cut):
    """The mock's clocks a pixel, by the registers: numbers chosen to differ from mode to mode."""
    s3d, z = r.get(0x1FC, 0), r.get(0x14C, 0)
    if not s3d >> 6 & 3:
        return 0.25 if r.get(0x2D8) == 0x100 else 0.75
    c = 1 + (z & 1) + (0.5 if z & 0x100 else 0)
    if s3d >> 6 & 3 == 2:
        c += 0.25 + (1.5 if s3d & 1 << 25 else 0)
    return c + (0 if cut or not s3d >> 11 & 1 else 1.25)


class Model(ft.Model):
    def __init__(self, engine_mhz):
        super().__init__()
        self.hz, self.time, self.ends, self.draws3d = engine_mhz * 1e6, 0.0, collections.deque(), []

    def queue(self, clocks):
        self.ends.append(max(self.time, self.ends[-1] if self.ends else 0) + clocks / self.hz)

    def trap(self):
        lead, y, rows = ft.sext(self.dst_y_x >> 16, 13), ft.sext(self.dst_y_x, 15), self.lnth & 0x7FFF
        width = self.trail - lead if self.trail >= lead else 8191
        sc = self.scissor("3d")
        cut = y > sc[3] or y + rows <= sc[2]
        self.draws3d.append((lead, y, width, rows, cut))
        self.queue(rows * (3 + width * cost(self.r, cut)))
        if not cut:
            self.vram[0x100000:0x100004] = b"\x55" * 4

    def rect(self):
        width, rows = self.hw >> 16 & 0x1FFF, self.hw & 0x7FFF
        if self.r.get(0x100, 0) >> 22 == 512 // 8 and width <= 512:
            self.queue(rows * (3 + width * cost(self.r, False)))
        else:                                               # the suite's own clears
            start, colour = (self.r[0x100] & 0xFFFFF) * 8, self.r[0x2C4]
            self.vram[start:start + rows * 1024] = colour.to_bytes(4, "little") * (rows * 256)


class Rig(ft.Rig):
    def __init__(self, model, pll, slow_reply=0.0):
        super().__init__(model)
        self.card.pll = (pll * 2)[:32] if len(pll) == 16 else list(pll)
        self.rng, self.slow = random.Random(2), slow_reply

    def read(self, addr, width=4):
        if addr - ft.REGS == 0x338:
            self.m.time += self.slow
            return int(bool(self.m.ends) and self.m.ends[-1] > self.m.time)
        return super().read(addr, width)

    def poll(self, addr, mask, expect, timeout_us=100000, width=4):
        m, off = self.m, addr - ft.REGS
        if off in (0x338, 0x310) and m.ends:
            keep = 0 if off == 0x338 else QUEUE
            if len(m.ends) > keep:
                m.time = max(m.time, m.ends[-1 - keep])
            while m.ends and m.ends[0] <= m.time and len(m.ends) > 1:
                m.ends.popleft()
            if off == 0x338:
                m.time += self.rng.uniform(0.0002, 0.0007)
        return 0


def run(rig, only=None):
    res = tempfile.mkdtemp()
    runner = Runner(rig, res, out=open(os.devnull, "w"), only=only)
    runner.boot_state = {rig.info.devices[0].name: {"gu_init": {"ok": True, "vram_bytes": 4 << 20}}}
    runner.booted_for = runner._boot_key(rig.info)
    tests = {}
    for t in load_tests([os.path.join(ROOT, "device-tests", "rage2_time.py")]):
        t.fn.__globals__["now"] = lambda: rig.m.time
        tests[t.name] = t
        if only is None or t.name in only:
            runner.run_test(t)
    runner.close()
    return runner.summary, res, tests


def main():
    cards = []
    for name, pll in (("4755", ct.GU), ("4756", ct.GV)):
        mhz = clk.clocks(pll)[0]
        rig = Rig(Model(mhz), pll)
        s, res, tests = run(rig)
        check(all(sum(v.values()) == v["pass"] for v in s.values()),
              f"{name}: every case passes ({ {k: v['pass'] for k, v in s.items()} })")
        got = rep.card(res)
        cards.append(got)
        check(all(isinstance(m, dict) for m in got.values()), f"{name}: every case has a time")
        g = tests["rage2_time_shade"].fn.__globals__
        off = []
        for (test, case), m in got.items():
            c = {"rage2_time_shade": g["SHADED"], "rage2_time_tex": g["TEXTURED"], "rage2_time_cut": g["CUT"],
                 "rage2_time_width": g["WIDTHS"], "rage2_time_2d": g["TWO_D"]}[test][case]
            cntl = c.get("cntl", g["POINT"] if "step" in c else g["SHADE"])
            regs = {0x1FC: 0x41} if c.get("op") == "scale" else {0x2D8: 0x300 if c.get("op") == "copy" else 0x100} if "op" in c else {0x1FC: cntl, 0x14C: c.get("z", 0)}
            want = 3 + m["row_pixels"] * cost(regs, test == "rage2_time_cut")
            if abs(m["row"] / want - 1) > 0.01:
                off.append((test, case, m["row"], want))
        check(not off, f"{name}: the clocks come back to 1% {off[:3]}")
        inside = all(cut or lead == 0 and y == 0 and width <= 512 and (rows <= 1024 or width <= 64)
                     for lead, y, width, rows, cut in rig.m.draws3d)
        check(inside, f"{name}: every draw stays on its surface or is cut")
        print(f"     mock time {rig.m.time:.0f} s")
    text = rep.report(["4755", "4756"], cards, verbose=True)
    check(all(h in text for h in rep.TITLES.values()) and "by its width, 4756" in text, "the report renders")
    if "-v" in sys.argv:
        print(text)
    s, res, _ = run(Rig(Model(66.8), ct.GU, slow_reply=0.5), {"rage2_time_shade": {"555"}})
    check(rep.card(res)[("rage2_time_shade", "555")] == "late", "draws queued after the plug ended are marked late")
    print(f"\n{failures} failure(s)")
    return 1 if failures else 0


if __name__ == "__main__":
    assert dt
    sys.exit(main())
