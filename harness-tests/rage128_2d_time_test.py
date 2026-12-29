#!/usr/bin/env python3
"""device-tests/rage128_2d_time.py against a mock card whose drawing takes made-up times: the suite has to find them again. Says nothing about the real card.

    python3 harness-tests/rage128_2d_time_test.py [-v] [-a]     -a: every case, a few minutes; ONLY=size,big in the environment: these tests' cases, run only
"""
import json
import os
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path[:0] = [HERE, os.path.join(ROOT, "client"), os.path.join(ROOT, "tools")]
import rage128_3d_time_test as tt               # noqa: E402
import r128_ucode                               # noqa: E402
from pcipoke.runner import Runner, load_tests   # noqa: E402

pt, wt = tt.pt, tt.wt
CLOCK = 89.93


class Card(tt.Card):
    """Clocks: each: a rectangle's, char: a character's, line: a line's, and per dword; row: a row's; a byte's: fill and copy; flush: PC_GUI_CTLSTAT's."""

    def __init__(self, each=20, row=1.0, fill=1 / 16, copied=1 / 7.5, char=30, line=15, flush=60, written=2):
        self.c = dict(each=each, row=row, fill=fill, copied=copied, char=char, line=line, flush=flush)
        super().__init__(written=written / CLOCK)

    def spend(self, clocks):
        self.clock += clocks / CLOCK

    def draw(self, op, p):
        gmc, at = p[0], 1
        n = {2: 1, 4: 2, 6: 4, 7: 1, 3: 2}.get(gmc >> 8 & 15, 4)
        at += sum(gmc >> b & 1 for b in (0, 1, 2)) + 2 * (gmc >> 3 & 1)
        c = self.c
        if op == 0x9A:
            at += {13: 1, 0: 4, 10: {1: 16, 2: 32, 4: 64}[n]}[gmc >> 4 & 15]
            for k in range(at, len(p), 2):
                self.rectangle(p[k + 1] >> 16, p[k + 1] & 0xFFFF, n * c["fill"], p[k], n)
        elif op == 0x9B:
            at += gmc >> 4 & 15 == 13
            for k in range(at, len(p), 3):
                self.rectangle(p[k + 2] >> 16, p[k + 2] & 0xFFFF, n * c["copied"], p[k + 1], n)
        elif op in (0x93, 0x94):
            at += 2
            while at < len(p):
                size = p[at + 1] if op == 0x94 else 0
                w, h = (size & 0xFFFF, size >> 16) if op == 0x94 else (p[at] >> 16 & 255, p[at] >> 24)
                at += 3 + p[at + 2] if op == 0x94 else 1 + (w * h + 31) // 32
                self.spend(c["char"] + w * h / 2)
                self.mark(8 << 16 | 8, n)
        elif op == 0x95:
            points = p[at + (1 if gmc >> 4 & 15 == 13 else 3):]
            for a, b in zip(points, points[1:]):
                self.spend(c["line"] + 2 * max(abs((a >> 16) - (b >> 16)), abs((a & 0xFFFF) - (b & 0xFFFF))))
            self.mark(8 << 16 | 8, n)
        else:
            self.rectangle(640, 480, .5, 0, 4)

    def rectangle(self, w, h, clocks, place, n):
        self.spend(self.c["each"] + h * self.c["row"] + w * h * clocks)
        self.mark(place, n)
        if w * h > 30000:
            self.vram[:640 * 480 * 4] = b"\x11" * (640 * 480 * 4)

    def mark(self, place, n):
        at = ((place & 0xFFFF) * 640 + (place >> 16)) * n
        self.vram[at:at + n] = bytes(b ^ 0xFF for b in self.vram[at:at + n])


def run(model, wanted):
    res = tempfile.mkdtemp()
    runner = Runner(tt.Rig(model), res, only=wanted, out=open(os.devnull, "w"))
    runner.boot_state = {runner.rig.info.devices[0].name: {"r128_init": {"ok": True}}}
    runner.booted_for = runner._boot_key(runner.rig.info)
    for t in load_tests([os.path.join(ROOT, "device-tests", "rage128_2d_time.py")]):
        if t.name in wanted:
            runner.run_test(t)
    runner.close()
    with open(os.path.join(res, "failures.jsonl")) as f:
        failed = [json.loads(line) for line in f]
    with open(os.path.join(res, "results.jsonl")) as f:
        got = {(r["case"], r["what"]): wt.plain(r["value"]) for r in map(json.loads, f)}
    return failed, got


class Registers(dict):
    """The mock's registers, telling the card when one is written that starts something."""

    def __init__(self, card, *args):
        super().__init__(*args)
        self.card = card

    def __setitem__(self, reg, v):
        super().__setitem__(reg, v)
        c = self.card
        if reg == 0x1598 and c.mode:
            copied = self.get(0x1C84) or self.get(0x146C, 0) >> 16 & 255 == 0xCC
            c.rectangle(v >> 16, v & 0xFFFF, 4 * (c.c["copied"] if copied else c.c["fill"]), self.get(0x1594, 0), 4)
        elif reg == 0x1748 and c.mode:
            c.spend(c.c["flush"])


def main():
    path = os.path.join(tempfile.mkdtemp(), "ucode.bin")
    with open(path, "wb") as f:
        f.write(r128_ucode.pack(pt.made_up_image()))
    os.environ["PCIPOKE_R128_UCODE"] = path
    check = pt.check
    module = load_tests([os.path.join(ROOT, "device-tests", "rage128_2d_time.py")])[0].module
    every = {n: None for n in ("r128_2dt_size", "r128_2dt_align", "r128_2dt_big", "r128_2dt_text", "r128_2dt_line", "r128_2dt_state", "r128_2dt_bus")}
    some = {"r128_2dt_size": {"fill-32-1x1", "fill-32-16x16", "fill-8-64x64", "copy-32-8x8", "copy-32-64x8", "copy-8-1x64"}, "r128_2dt_big": {"fill-32", "copy-32"}, "r128_2dt_text": {"text-32-6x9", "host-32-16x16"},
            "r128_2dt_line": {"level-16", "slanted-64"}, "r128_2dt_state": {"copy-bare", "copy-bare-flush", "osx"}}
    assert module.WIDTH == 640
    for costs, wanted in (({}, every if "-a" in sys.argv else {"r128_2dt_" + n: None for n in os.environ["ONLY"].split(",")} if "ONLY" in os.environ else some), (dict(each=60, row=3.0, char=90, line=50, flush=200), some)):
        model = Card(**costs)
        power_on = model.power_on

        def on(power_on=power_on, model=model):
            power_on()
            model.r = Registers(model, model.r)
        model.power_on = on
        on()
        failed, got = run(model, wanted)
        check(not failed, f"every case runs {[(f['test'], f['case'], f.get('check') or f.get('message')) for f in failed][:4]}")
        if "-v" in sys.argv:
            for k, v in got.items():
                print("    ", *k, str(v)[:200])
        if "ONLY" in os.environ:
            return pt.failures
        c, clocks = model.c, lambda case: got[case, "time"]["clocks each"]           # noqa: B023,E731
        want = {"fill-32-1x1": c["each"] + c["row"] + .25, "fill-32-16x16": c["each"] + 16 * c["row"] + 64, "fill-8-64x64": c["each"] + 64 * c["row"] + 256, "copy-32-8x8": c["each"] + 8 * c["row"] + 34,
                "copy-32-64x8": c["each"] + 8 * c["row"] + 273, "copy-8-1x64": c["each"] + 64 * c["row"] + 8.5, "text-32-6x9": c["char"] + 27, "host-32-16x16": c["char"] + 128, "level-16": c["line"] + 32, "slanted-64": c["line"] + 128}
        check(all(abs(clocks(k) - v) <= 2 + 1.5 * got[k, "time"]["give or take, clocks"] + .02 * v for k, v in want.items()), "small ones " + ", ".join(f"{k} {clocks(k):.0f} for {v:.0f}" for k, v in want.items()))
        a, b = clocks("copy-bare"), clocks("copy-bare-flush")
        check(abs(b - a - c["flush"] - 2) < 25, f"a flush {b - a:.0f} for {c['flush'] + 2}")
        rate = got["fill-32", "time"]["pixels a clock"], got["copy-32", "time"]["pixels a clock"]
        check(abs(rate[0] - 4) < .1 and abs(rate[1] - 1.875) < .05, f"rates {rate}")
    print(f"\n{pt.failures} failure(s)")
    return 1 if pt.failures else 0


if __name__ == "__main__":
    sys.exit(main())
