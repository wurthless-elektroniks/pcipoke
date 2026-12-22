#!/usr/bin/env python3
"""device-tests/rage2_compare.py and tools/rage2_compare_report.py against a mock card whose colour compare can be changed. It draws
with rage2_render.c (3D and 2D) and rage2_scaler_report.py's model, then puts back the pixels its rules drop. So this checks the
suite's set-up and whether the report can tell the rules apart, not the real card.

    python3 harness-tests/rage2_compare_test.py [-v]
"""
import os
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(ROOT, "client"))
sys.path.insert(0, os.path.join(ROOT, "tools"))
import rage2_compare_report as rep  # noqa: E402
import rage2_fields_test as ft  # noqa: E402
import rage2_recorded as rec  # noqa: E402
import rage2_scaler_report as sc  # noqa: E402
from pcipoke.runner import Runner, load_tests  # noqa: E402
from rage2_render import Renderer, upload, write  # noqa: E402

failures = 0
SURF, ZBUF, TEX = 0x200000, 0x280000, 0x300000
FORMATS = {2: "cl8", 3: "555", 4: "565", 6: "8888", 15: "4444"}
RELATION = {0: lambda e: False, 1: lambda e: True, 4: lambda e: not e, 5: lambda e: e}


def check(cond, what):
    global failures
    print(("ok   " if cond else "FAIL ") + what)
    if not cond:
        failures += 1


class Model(ft.Model):
    """spelling: how a texel is compared; which: the texel of a filtered pixel that counts, with SCALE_3D_CNTL bit 9 clear (set: the one
    at the position); z_kept: Z isn't written for a dropped pixel."""

    def __init__(self, renderer, palette, spelling="top bits repeated", which="any", z_kept=True):
        super().__init__()
        self.renderer, self.palette, self.log = renderer, palette, []
        self.spelling, self.which, self.z_kept = spelling, which, z_kept

    def write(self, off, v):
        if off == 0x0D0 and not v & 0x100:
            self.log = []
        if off >= 0x100:
            self.log.append((off, v))
        super().write(off, v)

    def rect(self):
        pass

    trap = rect

    def finish(self):
        """Everything since the reset, onto what was uploaded."""
        if not any(o in (0x118, 0x120) for o, _ in self.log):
            return
        log, self.log = self.log, []
        regs = dict(log)
        uploads = [(at, bytes(self.vram[at:at + n])) for at, n in ((SURF, 0x10000), (TEX, 0x10000), (ZBUF, 0x8000))]
        case = rec.Recorded.__new__(rec.Recorded)
        fcn, cntl = regs[0x1FC] >> 6 & 3, regs[0x1FC]
        dst, fmt = FORMATS[regs[0x2D0] & 15], FORMATS[regs[0x2D0] >> 28 or regs[0x2D0] >> 8 & 15]
        size = 128 * 128 * (4 if dst == "8888" else 2)
        case.places, case.uploads, case.writes, case.chip = [(SURF, size), (ZBUF, 0x8000)], uploads, log, "II+DVD"
        c = dict(size=128, map=32, fmt=fmt, dst=dst, cntl=cntl, key=regs[0x300], cmp=regs[0x308], palette=self.palette, mask=regs[0x304],
                 scale=fcn == 1, lines=not regs.get(0x120, 0x8000) & 0x8000, step=regs.get(0x34C, 1 << 19) / (1 << 21))
        if not fcn:
            c["op"] = "copy" if regs[0x2D8] == 0x300 else "fill"
        case.setup = c
        under = list(rep.words(case.under(), dst))
        if fcn == 1:
            base, z = [b if b == u else b & 0xFFFFFF for b, u in zip(rep.scaled(case), under)], None
        else:
            surfaces = case.redraw(self.renderer, self.palette, case.changed(r308=0, r2D4=0x00070007))
            base, z = list(rep.words(surfaces[0], dst)), surfaces[1]
        if regs[0x2D4] >> 16 == 5:
            base = [a ^ b for a, b in zip(base, under)]
        drop = self.drops(c, case, base, under)
        out = [u if d else b for b, u, d in zip(base, under, drop)]
        self.vram[SURF:SURF + size] = b"".join(v.to_bytes(size >> 14, "little") for v in out)
        if z and regs.get(0x14C, 0) & 0x100:
            z = bytearray(z)
            for i, d in enumerate(drop):
                if d and self.z_kept:
                    z[2 * i:2 * i + 2] = uploads[2][1][2 * i:2 * i + 2]
            self.vram[ZBUF:ZBUF + len(z)] = z

    def drops(self, c, case, base, under):
        masking = c["cntl"] & rep.MASK and "op" not in c
        out = [False] * len(under)
        for what in (["mask"] if masking else []) + ["compare"]:
            cc = dict(c, cmp=0) if what == "mask" else dict(c, cntl=c["cntl"] & ~rep.MASK)
            if what == "compare" and c["cmp"] & 7 not in (1, 4, 5):
                continue
            names, _ = rep.readings(cc, case, base, under)
            source = 2 if what == "mask" else c["cmp"] >> 24 & 3
            if source == 0:
                stem = "the destination"
            elif source == 1:
                stem = "the source" if c.get("op") == "copy" else "the pixel to be written"
            elif source == 2 and "op" not in c and c["cntl"] >> 6 & 3 != 3:
                stem = "the texel"
                if not c["cntl"] & 0x200 and "any of the four texels" in " ".join(names):
                    stem = {"any": "any of the four texels", "all": "all four texels"}[self.which]
            else:
                continue
            tail = [n for n in names if n.startswith(stem)]
            spelling = "own bits" if source != 2 else "palette colour" if c["fmt"] == "cl8" else self.spelling
            name = next((n for n in tail if n == f"{stem} ({spelling})"), tail[0])
            relation = RELATION[5 if what == "mask" else c["cmp"] & 7]
            out = [o or (e is not None and relation(e)) for o, e in zip(out, names[name])]
        return out


class Rig(ft.Rig):
    def read_block(self, addr, length, width=4):
        self.m.finish()
        return super().read_block(addr, length, width)


def run(model):
    rig, res = Rig(model), tempfile.mkdtemp()
    runner = Runner(rig, res, out=open(os.devnull, "w"))
    runner.boot_state = {rig.info.devices[0].name: {"gu_init": {"ok": True, "vram_bytes": 4 << 20}}}
    runner.booted_for = runner._boot_key(rig.info)
    for t in load_tests([os.path.join(ROOT, "device-tests", "rage2_compare.py")]):
        model.palette = t.fn.__globals__["PALETTE"]
        runner.run_test(t)
    runner.close()
    got = runner.summary.values()
    check(all(sum(v.values()) == v["pass"] for v in got), f"every case passes ({sum(v['pass'] for v in got)})")
    return res


def main():
    with Renderer() as renderer:
        res = run(Model(renderer, None))
        if "-v" in sys.argv:
            print(rep.report(res))
        got = {c.name: rep.judge(c, renderer) for c in rec.read(res, "rage2_compare_")}
        check(all(g[0] for g in got.values()), f"every case has a reading {[k for k, g in got.items() if not g[0]]}")
        check(not any(g[4] for g in got.values()), f"every pixel is either drawn or left {[(k, g[4]) for k, g in got.items() if g[4]]}")
        fits = {k: g[0] for k, g in got.items()}
        check(fits["function/texel_equal"][0] == "the texel equal" and fits["function/texel_not_equal"][0] == "the texel not equal"
              and fits["function/dst_equal"] == ["the destination equal"] and fits["function/texel_fn6"] == ["never"]
              and fits["function/src_always"] == ["always"], "the functions and the sources")
        check(fits["format/555_repeat"][0] == "the texel (top bits repeated) equal"
              and fits["format/cl8_repeat"][0] == "the texel (palette colour) equal"
              and fits["with/modulate"] == ["the texel equal"] and fits["with/blend_src"] == ["the pixel to be written equal"]
              and fits["format/8888_nothing"] == ["always"], "how a texel is widened")
        check(fits["filter/novis_compare"] == ["any of the four texels equal"] and fits["filter/vis_compare"] == ["the texel equal"]
              and fits["filter/novis_mask"] == ["any of the four texels masked"], "which filtered texel")
        check(got["with/z_write"][5] == "no Z where dropped", "Z of a dropped pixel")
        res = run(Model(renderer, None, spelling="own bits", which="all", z_kept=False))
        got = {c.name: rep.judge(c, renderer) for c in rec.read(res, "rage2_compare_")}
        fits = {k: g[0] for k, g in got.items()}
        check(fits["format/555_own"] == ["the texel (own bits) equal"] and fits["filter/novis_compare"] == ["all four texels equal"]
              and got["with/z_write"][5] == "Z written where dropped", "a card with other rules: found")
    print(f"\n{failures} failure(s)")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
