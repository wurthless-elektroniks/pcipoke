#!/usr/bin/env python3
"""device-tests/rage2_scaler.py and tools/rage2_scaler_report.py against a mock card that scales from its registers, by rules a
test can change: checks that the suite programs what it says, and that the report finds the rules again. The mock draws with
the report's own model, so this says nothing about the real scaler.

    python3 harness-tests/rage2_scaler_test.py [-v]
"""
import os
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(ROOT, "client"))
sys.path.insert(0, os.path.join(ROOT, "tools"))
import rage2_fields_test as ft  # noqa: E402
import rage2_scaler_report as rep  # noqa: E402
from pcipoke.runner import Runner, load_tests  # noqa: E402

failures = 0
FORMATS = {3: "555", 4: "565", 6: "8888", 7: "332", 15: "4444"}
SURF, SRC, ZBUF = 0x200000, 0x300000, 0x280000


def check(cond, what):
    global failures
    print(("ok   " if cond else "FAIL ") + what)
    if not cond:
        failures += 1


class Model(ft.Model):
    """rules: the report's, changed; off: what doesn't apply to a scaled pixel; vacc: whether SCALE_VACC moves on."""

    def __init__(self, off=(), vacc=True, **rules):
        super().__init__()
        self.rules, self.off, self.vacc = {**rep.BEST, **rules}, off, vacc

    def write(self, off, v):
        alias = {0x1F0: 0x3C0, 0x1F4: 0x3CC, 0x1EC: 0x350}
        off = alias.get(off, off)
        if off in (0x3C0, 0x3C8, 0x3CC, 0x1F8):
            v &= 0x01FFFFF0 if self.rules["low 4 bits"] == "dropped" else 0x01FFFFFF
        if off == 0x3C8 and not self.r.get(0x1FC, 0) >> 6 & 3:
            return
        if off == 0x110:
            self.hw = (v & 0x1FFF) << 16 | self.hw & 0x7FFF
            self.rect()
        elif off == 0x114:
            self.hw = self.hw & 0x1FFF0000 | v & 0x7FFF
        elif off == 0x11C:
            self.dst_y_x = (v & 0x1FFF) << 16 | self.dst_y_x & 0x7FFF
            self.hw = (v >> 16 & 0x1FFF) << 16 | self.hw & 0x7FFF
            self.rect()
        else:
            super().write(off, v)

    def read(self, off):
        return super().read({0x1F0: 0x3C0, 0x1F4: 0x3CC, 0x1EC: 0x350}.get(off, off))

    def rect(self):
        r = lambda o: self.r.get(o, 0)  # noqa: E731
        if r(0x1FC) >> 6 & 3 != 1:
            return super().rect()
        if r(0x2D8) >> 8 & 7 != 5 or not r(0x1DC) or not r(0x1E0):
            return
        fmt, dst = FORMATS[r(0x2D0) >> 28], FORMATS[r(0x2D0) & 15]
        n = 4 if dst == "8888" else 2
        surface = (r(0x100) >> 22) * 8
        x0, y0 = self.dst_y_x >> 16, self.dst_y_x & 0x7FFF
        c = dict(src=(r(0x1DC), r(0x1E0)), pitch=r(0x350), fmt=fmt, dst=dst, inc=(r(0x3C0), r(0x3CC)), start=(r(0x3C8), r(0x1F8)),
                 out=(self.hw >> 16, self.hw & 0x7FFF), at=(x0, y0), cntl=r(0x1FC), background=int.from_bytes(self.vram[SURF:SURF + 4], "little"),
                 x_dir=1 if r(0x330) & 1 else -1, y_dir=1 if r(0x330) & 2 else -1, write_mask=r(0x2C8))
        if r(0x2D4) >> 16 != 7:
            c["mix"] = r(0x2D4)
        if r(0x14C):
            c["z"] = r(0x3EC) >> 12
        size = (c["src"][1] + 16) * c["pitch"] * {"8888": 4, "332": 1}.get(fmt, 2)
        at = r(0x1C0)
        assert at == SRC and (r(0x100) & 0xFFFFF) * 8 == SURF
        src = rep.Source(c, bytes(self.vram[at:at + size]))
        for (x, y), v in rep.pixels(c, src, self.rules, off=self.off).items():
            if v is not None:
                a = SURF + (y * surface + x) * n
                self.vram[a:a + n] = v.to_bytes(n, "little")
        if self.vacc:
            self.r[0x1F8] = rep.left(c["start"][1], c["inc"][1], c["out"][1])


def run(model, only=None):
    rig, res = ft.Rig(model), tempfile.mkdtemp()
    runner = Runner(rig, res, out=open(os.devnull, "w"), only=only or {})
    runner.boot_state = {rig.info.devices[0].name: {"gu_init": {"ok": True, "vram_bytes": 4 << 20}}}
    runner.booted_for = runner._boot_key(rig.info)
    for t in load_tests([os.path.join(ROOT, "device-tests", "rage2_scaler.py")]):
        if not only or t.name in only:
            runner.run_test(t)
    runner.close()
    return runner.summary, res


def ties(tables, rule):
    top = max(r[1] for r in tables[rule])
    return [r[0] for r in tables[rule] if r[1] == top]


def main():
    summary, res = run(Model())
    check(all(sum(v.values()) == v["pass"] for v in summary.values()), f"every case passes ({sum(v['pass'] for v in summary.values())})")
    cases, stuck = rep.read(res)
    best, tables, _ = rep.fit(cases)
    check(not stuck and best == rep.BEST, "the report finds the mock's rules")
    for rule in rep.RULES:
        check(ties(tables, rule) == [best[rule]], f"  and nothing else explains as many cases: {rule} {ties(tables, rule)[1:] or ''}")
    drawn = [c for c in cases if rep.plain(c)]
    check(len(drawn) >= 65 and all(c.score(best, full=True)[0] == len(c.px) for c in drawn), f"all {len(drawn)} plain cases exact")
    named = {c.name: rep.readings(c, best) for c in cases if c.name.split("/")[0] in ("mode", "start")}
    odd = {k: v for k, v in named.items() if not v[0].startswith(("as set", "nothing drawn", "the second draw starts again across and goes on"))}
    check(not odd, f"mode and start cases read as set {odd or ''}")
    check(named["start/again"] == ["the second draw starts again across and goes on down"], "a second draw goes on down only")
    check(named["mode/src_colour"] == ["nothing drawn"] and named["mode/mix_xor"] == ["as set"] and named["mode/z_far"] == ["nothing drawn"],
          "each reading by itself")
    text = rep.report(res, True)
    check("## Rules" in text and "## Registers after a draw" in text and "stripes_across" in text, "report renders")
    if "-v" in sys.argv:
        print(text)

    other = {"filter": (5, "at once, rounded"), "past the source": "reads on", "low 4 bits": "count", "an accumulator's remainder": "signed, 22 bits",
             "DST_X_DIR, DST_Y_DIR clear": rep.RULES["DST_X_DIR, DST_Y_DIR clear"][1], "dither": "the carry restarts at each row",
             "5 and 6 bit source": "zeros below", "alpha for the blender": "filtered",
             "mask of a filtered pixel": rep.RULES["mask of a filtered pixel"][1], "a pixel's sample": "half a source pixel before"}
    _, res = run(Model(off=("mix", "Z"), vacc=False, **other))
    cases, _ = rep.read(res)
    best, _, _ = rep.fit(cases)
    check(best == other | {k: v for k, v in best.items() if k not in other}, f"a card with every rule different: found { {k: v for k, v in best.items() if other[k] != v} or ''}")
    named = {c.name: rep.readings(c, best) for c in cases if c.name.split("/")[0] in ("mode", "start")}
    check(named["mode/mix_xor"] == ["mix doesn't apply"] and named["mode/z_far"] == ["Z doesn't apply"]
          and named["start/again"] == ["the second draw starts again across and starts again down"], "and what doesn't apply")
    for how in ("down, then across, each rounded", "across, then down, as the texture filter", "at once, cut"):
        for bits in (3, 4):
            _, res = run(Model(filter=(bits, how)), {"rage2_scaler_filter": None})
            best, tables, _ = rep.fit(rep.read(res)[0])
            check(ties(tables, "filter") == [(bits, how)], f"filter {bits} bits, {how}: found")
    print(f"\n{failures} failure(s)")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
