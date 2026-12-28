#!/usr/bin/env python3
"""device-tests/rage128_3d_time.py against a mock card with a raster and an engine that takes known times: the suite has to find them
again, with the agent losing the CPU for 4 ms in 8. Says nothing about the real card.

    python3 harness-tests/rage128_3d_time_test.py [-v]
"""
import json
import os
import struct
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, HERE)
import rage128_cce_pio_test as pt  # noqa: E402
import rage128_wait_until_test as wt  # noqa: E402
import r128_ucode  # noqa: E402
from pcipoke.runner import Runner, load_tests  # noqa: E402

LINE_US = 800 / (29.498 * 0xEF / 0x23 / 8)
wt.LINE_US = LINE_US
SIZES = (1, 3, 1, 1, 3, 1, 1, 2, 2, 1)
PIO_US = .2


def flt(d):
    return struct.unpack("<f", struct.pack("<I", d))[0]


class Card(wt.Card):
    """rate: pixels a microsecond, by the picture's depth; textured ones take twice as long. triangle: microseconds each. written: for a register write.
    Draws only mark the picture's memory. The engine works through whatever it's given at once and is busy until clock."""

    def __init__(self, rate=180.0, triangle=.7, written=.05, **options):
        self.rate, self.triangle, self.written, self.clock = rate, triangle, written, 0.0
        super().__init__(**options)
        self.window = 0x300                                     # the card's

    def power_on(self):
        super().power_on()
        self.vram, self.taken = bytearray(16 << 20), []
        self.r.update({0x200: 0x004F0063, 0x208: 0x01DF020C})
        self.pll = [0] * 64
        self.pll[3], self.pll[4], self.pll[10] = 0x23, 0x000300EF, 0x007D8B29

    def work(self):
        while True:
            if self.wait:
                if self.wait & 6 & ~self.seen:
                    return
                self.wait, self.clock = 0, max(self.clock, self.us)
            if not self.fifo:
                return
            if not self.taken:
                self.taken.append(self.fifo.pop(0))             # packets may be longer than the FIFO
            h = self.taken[0]
            n = 0 if h >> 30 == 2 else 2 if h >> 30 == 1 else (h >> 16 & 0x3FFF) + 1
            more = n + 1 - len(self.taken)
            self.taken += self.fifo[:more]
            del self.fifo[:more]
            if len(self.taken) <= n:
                return
            p, self.taken = self.taken[1:], []
            self.clock = max(self.clock, self.us)
            if h >> 30 == 0:
                for i, v in enumerate(p):
                    reg = ((h & 0x7FF) + (0 if h & 0x8000 else i)) << 2
                    self.r[reg] = v
                    if reg == 0x1720:
                        self.wait, self.seen = v, 0
                    else:
                        self.clock += self.written
            elif h >> 30 == 3:
                self.draw(h >> 8 & 0xFF, p)

    def draw(self, op, p):
        pixels = 640 * 480
        if op == 0x25:
            size = 3 + sum(n for i, n in enumerate(SIZES) if p[0] >> i & 1)
            v = [(flt(p[2 + k * size]), flt(p[3 + k * size])) for k in range(p[1] >> 16)]
            tris = [v[i:i + 3] for i in range(len(v) - 2)]
            if p[1] & 15 < 4:                                   # points and lines: as long as a triangle, and their pixels
                ends = [v[i:i + 2] for i in range(0, len(v), 2)] if p[1] & 15 == 2 else [[a, a] for a in v]
                self.clock += sum(self.triangle + max(abs(b[0] - a[0]), abs(b[1] - a[1]), 1) / self.rate for a, b in ends)
                return
            pixels = sum(abs((b[0] - a[0]) * (c[1] - a[1]) - (c[0] - a[0]) * (b[1] - a[1])) / 2 for a, b, c in tris)
            self.clock += len(tris) * self.triangle
        self.clock += pixels / self.rate * (2 if self.r.get(0x1C9C, 0) >> 4 & 1 and op == 0x25 else 1)
        if pixels > 300000:
            self.vram[:640 * 480 * 4] = b"\x11" * (640 * 480 * 4)

    def busy(self):
        return bool(self.fifo or self.taken or self.wait or self.clock > self.us)

    def write(self, off, v):
        if off >= 0x1400:
            assert self.mode == 0
            self.r[off] = v
        elif off == 0xF0 and v & 1:
            self.wait, self.clock, self.taken = 0, 0.0, []
            pt.Cce.write(self, off, v)
        else:
            pt.Cce.write(self, off, v)
        self.work()

    def read(self, off):
        if off == 0x0C:
            return self.pll[self.r.get(8, 0) & 63]
        if off == 0x1740:
            return 0x40 | self.busy() << 31
        return super().read(off)


class Rig(wt.Rig):
    def write_block(self, addr, data, width=4):
        if addr >= pt.REGS:
            for at in range(0, len(data), 4):
                self.m.write(addr - pt.REGS + at, int.from_bytes(data[at:at + 4], "little"))
            return self.m.advance(PIO_US * len(data) / 4)
        assert not self.m.busy() and self.m.mode == 0, "VRAM write while the CCE has the engine"
        self.m.vram[addr - pt.VRAM_BASE:addr - pt.VRAM_BASE + len(data)] = data

    def read_block(self, addr, length, width=4):
        assert not self.m.busy() and self.m.mode == 0, "VRAM read while the CCE has the engine"
        return bytes(self.m.vram[addr - pt.VRAM_BASE:addr - pt.VRAM_BASE + length])


def run(model, wanted):
    res = tempfile.mkdtemp()
    os.environ["RAGE128_SCENES"] = res
    runner = Runner(Rig(model), res, only=wanted, out=open(os.devnull, "w"))
    runner.boot_state = {runner.rig.info.devices[0].name: {"r128_init": {"ok": True}}}
    runner.booted_for = runner._boot_key(runner.rig.info)
    for t in load_tests([os.path.join(ROOT, "device-tests", "rage128_3d_time.py")]):
        if t.name in wanted:
            runner.run_test(t)
    runner.close()
    with open(os.path.join(res, "failures.jsonl")) as f:
        failed = [json.loads(line) for line in f]
    with open(os.path.join(res, "results.jsonl")) as f:
        got = {(r["case"], r["what"]): wt.plain(r["value"]) for r in map(json.loads, f)}
    return failed, got


def main():
    path = os.path.join(tempfile.mkdtemp(), "ucode.bin")
    with open(path, "wb") as f:
        f.write(r128_ucode.pack(pt.made_up_image()))
    os.environ["PCIPOKE_R128_UCODE"] = path
    check = pt.check
    wanted = {"r128_time_clocks": {"pll", "nops"}, "r128_time_fill": {"plain-16", "game", "z-reject-16-16"}, "r128_time_2d": {"clear-16"},
              "r128_time_shape": {"solid-4x4", "solid-32x32", "game-8x8"}, "r128_time_line": {"solid-level-128", "gouraud-slanted-32", "solid-point"}, "r128_time_state": {"solid-nothing", "solid-scratch"}, "r128_time_change": {"nothing", "draw", "texture"}}

    def near(a, b, tol):
        return abs(a - b) <= tol

    for rate, triangle, written in ((180.0, .7, .05), (95.0, 1.3, .4)):
        failed, got = run(Card(rate, triangle, written), wanted)
        check(not failed, f"every case runs {str(failed[:1])[:900]}")
        if "-v" in sys.argv:
            for k, v in got.items():
                print("    ", *k, str(v)[:220])
        time = lambda case: got[case, "time"]                   # noqa: E731
        check(near(time("plain-16")["Mpixels/s"], rate, rate * .01) and near(time("game")["Mpixels/s"], rate / 2, rate * .01), f"fill rates {time('plain-16')} {time('game')}")
        check(near(time("clear-16")["Mpixels/s"], rate, rate * .01), "the clear")
        want = {"solid-4x4": triangle + 8 / rate, "solid-32x32": triangle + 512 / rate, "game-8x8": triangle + 64 / rate}
        check(all(near(time(k)["us a triangle"], v, .06 if k[0] == "s" else .25) for k, v in want.items()),
              "triangles " + ", ".join(f"{k} {time(k)['us a triangle']:.2f} for {v:.2f}" for k, v in want.items()))
        want = {"solid-level-128": triangle + 128 / rate, "gouraud-slanted-32": triangle + 32 / rate, "solid-point": triangle + 1 / rate}
        check(all(near(time(k)["us each"], v, .15) for k, v in want.items()), "lines and points " + ", ".join(f"{k} {time(k)['us each']:.2f} for {v:.2f}" for k, v in want.items()))
        a, b = time("solid-nothing")["us each"], time("solid-scratch")["us each"]
        check(near(a, 2 * triangle + 512 / rate, .35) and near(b - a, written, .35), f"a rectangle {a:.2f} for {2 * triangle + 512 / rate:.2f}, a register write {b - a:.2f} for {written}")
        a, b, c = (time(k)["us each"] for k in ("nothing", "draw", "texture"))
        check(near(a, triangle + 256 / rate, .2) and near(b - a, written, .2) and near(c - a, 23 * written, .6), f"changes {b - a:.2f} for {written}, {c - a:.2f} for {23 * written:.2f}")
    print(f"\n{pt.failures} failure(s)")
    return 1 if pt.failures else 0


if __name__ == "__main__":
    sys.exit(main())
