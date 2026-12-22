#!/usr/bin/env python3
"""device-tests/rage2_odds.py and tools/rage2_odds_report.py against a mock card that draws with rage2_render.c and a small scaler
of its own. Checks the suite's set-up and that the report gives the mock's rules back; it says nothing about the real card.

    python3 harness-tests/rage2_odds_test.py [-v]
"""
import os
import sys
import tempfile
import types

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(ROOT, "client"))
sys.path.insert(0, os.path.join(ROOT, "tools"))
import rage2_fields_test as ft  # noqa: E402
import rage2_odds_report as rep  # noqa: E402
import rage2_scaler_report as sc  # noqa: E402
from pcipoke.runner import Runner, load_tests  # noqa: E402
from rage2_render import Renderer, upload, write  # noqa: E402

failures = 0
SURF, ZBUF, SRC = 0x200000, 0x280000, 0x300000


def check(cond, what):
    global failures
    print(("ok   " if cond else "FAIL ") + what)
    if not cond:
        failures += 1


class Model(ft.Model):
    """mix: DP_MIX applies to 3D pixels; counts: the scaler's alpha and Z step."""

    def __init__(self, renderer, mix, counts):
        super().__init__()
        self.renderer, self.log, self.mix, self.counts = renderer, [], mix, counts
        self.dac, self.dac_cntl, self.index, self.state = [0x11] * 768, 0x8701200A, 0, 0

    def write(self, off, v):
        if off == 0x0D0 and not v & 0x100:
            self.log = []
        if off == 0x37C:
            if self.dac_cntl & 0x800:
                i = v >> 24
                self.dac[3 * i:3 * i + 3] = [v >> 16 & 255, v >> 8 & 255, v & 255]
            return
        if off >= 0x100:
            self.log.append((off, v))
        super().write(off, v)

    def rect(self):
        pass

    trap = rect

    def finish(self):
        if not any(o in (0x118, 0x120) for o, _ in self.log):
            return
        log, self.log = self.log, []
        regs = dict(log)
        if regs[0x1FC] >> 6 & 3 == 1:
            self.scale(regs)
            return
        size = 0x40000 if regs[0x2D0] & 15 == 6 else 0x20000
        if not self.mix:
            log = [(o, 0x00070007 if o == 0x2D4 else v) for o, v in log]
        stream = b"".join(upload(at, bytes(self.vram[at:at + k])) for at, k in ((SURF, size), (ZBUF, 0x20000)))
        image = self.renderer.draw(stream=stream + b"".join(write(*w) for w in log))
        out = image[SURF:SURF + size]
        self.vram[SURF:SURF + size] = out
        self.vram[ZBUF:ZBUF + 0x20000] = image[ZBUF:ZBUF + 0x20000]

    def scale(self, regs):
        r = lambda o: regs.get(o, 0)  # noqa: E731
        w, h, fmt, rows, dirs = r(0x1DC), r(0x1E0), r(0x2D0) >> 28, r(0x118) & 0x7FFF, r(0x330)
        inc = r(0x1F0)
        source = bytes(self.vram[SRC:SRC + w * h * 4])
        if fmt == 2:
            i11 = self.dac_cntl & 0x800
            source = b"".join(bytes((*self.dac[3 * i:3 * i + 3][::-1], 0)) for i in (v if i11 else 0x53 for v in source[:w * h]))
        c = dict(src=(w, h), pitch=w, fmt="8888", dst="8888", inc=(inc, inc), start=(0, 0), out=(w, h), at=(0, 0),
                 cntl=r(0x1FC) & ~(3 << 11), background=0)
        if fmt in (11, 12):
            # the two mocks: the chroma's two registers, or straight from BLUE; format 12 stays on row 0, or on the first drawn
            case = types.SimpleNamespace(setup=dict(width=w, height=h), writes=list(regs.items()))
            stay = "own" if fmt == 11 or self.counts else r(0x1F8) >> 16
            how = "own" if self.counts else "blue", stay
            colours = rep.yuv_picture(case, source, *how)
            picture = {(n % w, n // w): v for n, v in enumerate(colours)}
            four = rep.yuv_texels(case, source)
            filtered, any_of_four = not r(0x1FC) >> 8 & 1, not r(0x1FC) >> 8 & 3
        else:
            picture = sc.pixels(c, sc.Source(c, source), sc.BEST)
        for (x, y), v in picture.items():
            i, k = (y if dirs & 2 else rows - 1 - y) * w + (x if dirs & 1 else w - 1 - x), 1 if self.counts else 0
            if fmt in (11, 12):
                near, (across, down) = four[y * w + x]
                looked_at = [q for row in near for q in row] if any_of_four else [near[down][across]]
                if r(0x308) == 0x02000005 and any(((q[1] << 16 | q[0] << 8 | q[2]) ^ r(0x300)) & r(0x304) == 0 for q, _ in looked_at):
                    continue
                if r(0x1FC) >> 28 & 1 and not near[down][across][1]:
                    continue
            if r(0x1FC) & 1 << 11:
                a = rep.component(r(0x3F8) + k * (x * r(0x3F0) + y * r(0x3F4)))
                if r(0x1FC) >> 30:
                    a = 255 * near[1 if filtered else 0][1][1]
                d = int.from_bytes(self.vram[SURF + 4 * i:SURF + 4 * i + 4], "little")
                v = sum(min(255, sc.product(v >> s & 255, a) + sc.product(d >> s & 255, 255 - a)) << s for s in (0, 8, 16))
            self.vram[SURF + 4 * i:SURF + 4 * i + 4] = v.to_bytes(4, "little")
            if r(0x14C) & 0x100:
                z = rep.clamped_z(r(0x3EC) + k * (x * r(0x3E4) + y * r(0x3E8)))
                self.vram[ZBUF + 2 * i:ZBUF + 2 * i + 2] = z.to_bytes(2, "little")


class Rig(ft.Rig):
    def read_block(self, addr, length, width=4):
        self.m.finish()
        return super().read_block(addr, length, width)

    def read(self, addr, width=4):
        off, m = addr - ft.REGS, self.m
        if off == 0xC4:
            return m.dac_cntl
        if off == 0xC1:
            v, m.index = m.dac[m.index % 768], m.index + 1
            return v if m.dac_cntl & 0x100 else v >> 2
        return super().read(addr, width)

    def write(self, addr, value, width=4):
        off, m = addr - ft.REGS, self.m
        if off == 0xC4:
            m.dac_cntl = value
        elif off in (0xC0, 0xC3):
            m.index = 3 * value
        elif off == 0xC1:
            m.dac[m.index % 768], m.index = value, m.index + 1
        else:
            super().write(addr, value, width)


def run(model):
    rig, res = Rig(model), tempfile.mkdtemp()
    runner = Runner(rig, res, out=open(os.devnull, "w"))
    runner.boot_state = {rig.info.devices[0].name: {"gu_init": {"ok": True, "vram_bytes": 4 << 20}}}
    runner.booted_for = runner._boot_key(rig.info)
    before = list(model.dac)
    for t in load_tests([os.path.join(ROOT, "device-tests", "rage2_odds.py")]):
        runner.run_test(t)
    runner.close()
    got = runner.summary.values()
    check(all(sum(v.values()) == v["pass"] for v in got), f"every case passes ({sum(v['pass'] for v in got)})")
    check(model.dac == before and model.dac_cntl == 0x8701200A, "the screen's palette and DAC_CNTL are put back")
    return res


def by_name(text):
    """The report's rows by case, the first of a name (range/z, not line/z)."""
    out = {}
    for row in text.split("\n"):
        if row.startswith("| "):
            out.setdefault(row.split("|")[1].strip(), row)
    return out


def main():
    with Renderer() as renderer:
        text = rep.report(run(Model(renderer, mix=True, counts=True)))
        if "-v" in sys.argv:
            print(text)
        line = by_name(text)
        check("0x100-0x17f: 255, 0x180-0x1ff: 0" in line["colour"] and "0x100-0x17f: 0xffff, 0x180-0x1ff: 0x0" in line["z"], "the ranges")
        check("applied: all" in line["8888_xor"] and "ignored: all" not in line["555_not_or"], "DP_MIX applied")
        check(line["blend"].count("all by the rules") == 1 and "adds nothing to the carry: all" in line["last_pel"]
              and "it does: all" not in line["last_pel"], "lines")
        check("counts: all" in line["alpha_x"] and "increment counts: all" in line["z_y"], "the scaler's increments")
        check("as its palette colours: all" in line["cl8"] and "entry 0x53" in line["cl8_no_bit11"], "CL8")
        check(all("by the rules: all" in line[f"yuv{n}"] for n in ("11_ramp", "11_noise", "11_ramp_bit10", "11_double_nearest"))
              and "by the rules: all" in line["yuv11_double"], "YUV")
        rows = [r for r in text[text.index("## yuv"):text.index("## palette")].split("\n") if "by the rules" in r]
        check(len(rows) == 20 and all(": all" in r for r in rows), "the chroma's walk, format 12, compare, mask and alpha with YUV")
        check(all("added at every step: all" in line[n] for n in ("alpha_left", "alpha_up", "z_left", "z_up")), "the directions")
        check("256 as written" in line["800"] and "256 untouched" in line["400"], "TEX_PALETTE")
        text = rep.report(run(Model(renderer, mix=False, counts=False)))
        line = by_name(text)
        check("ignored: all" in line["8888_xor"] and "doesn't count: all" in line["alpha_y"] and "doesn't count: all" in line["z_x"]
              and "straight from BLUE: all" in line["chroma_start"] and "wrong" in line["fmt12_vacc"].split(";")[0]
              and "doesn't count: all" in line["alpha_left"],
              "a card with the other rules: found")
    print(f"\n{failures} failure(s)")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
