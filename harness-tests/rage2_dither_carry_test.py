#!/usr/bin/env python3
"""device-tests/rage2_dither_carry.py and tools/rage2_dither_carry_report.py against a mock card whose 3D
engine works from the registers: edges, colours, Z, scissor, texture, both dither modes and a carry whose
restarts can be chosen. Checks that the suite draws what it says and that the report tells the rules apart;
what the card does is the card's to say.

    python3 harness-tests/rage2_dither_carry_test.py [-v]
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
import rage2_dither_carry_report as rep  # noqa: E402
import rage2_dither_report as dr  # noqa: E402
import rage2_fields_test as ft  # noqa: E402
from pcipoke.runner import Runner, load_tests  # noqa: E402

failures = 0


def check(cond, what):
    global failures
    print(("ok   " if cond else "FAIL ") + what)
    if not cond:
        failures += 1


class Model(ft.Model):
    """restart: when the carry goes back to 0 ("never", "trapezoid", "span"); killed: whether pixels that
    aren't drawn add to it; slip: the chance per row that it jumps; init: DITHER_INIT restarts it per span. The
    defaults are what the cards do."""

    def __init__(self, restart="never", killed=True, slip=0.0, init=True):
        super().__init__()
        self.restart, self.killed, self.slip, self.init = restart, killed, slip, init
        self.carry = [0, 0, 0]
        self.rng = random.Random(1)

    def write(self, off, v):
        if off == 0x0D0 and not v & 0x100:
            self.carry = [0, 0, 0]              # engine reset
        super().write(off, v)

    def trap(self):
        def r(o, bits=32):
            return ft.sext(self.r.get(o, 0), bits)
        cntl, s3d = self.r.get(0x130, 0), self.r[0x1FC]
        lead, y, trail = ft.sext(self.dst_y_x >> 16, 13), ft.sext(self.dst_y_x, 15), self.trail
        le, li, ld, te, ti, td = (r(o, 18) for o in (0x124, 0x128, 0x12C, 0x138, 0x13C, 0x140))
        assert cntl & 0x800 and cntl & 0x8000 and cntl & 2
        ldir, tdir, fill = (1 if cntl & b else -1 for b in (1, 0x2000, 0x4000))
        xi = [r(o, 25) & ~15 for o in (0x3C0, 0x3CC, 0x3D8)]
        yi = [r(o, 25) & ~15 for o in (0x3C4, 0x3D0, 0x3DC)]
        c = [r(o, 25) & ~15 for o in (0x3C8, 0x3D4, 0x3E0)]
        z, zx, zy = r(0x3EC, 29), r(0x3E4, 29), r(0x3E8, 29)
        fmt = {3: "555", 4: "565"}[self.r[0x2D0] & 15]
        left, right, top, bottom = self.scissor("3d")
        base, pitch = (self.r[0x100] & 0xFFFFF) * 8, (self.r[0x100] >> 22) * 8
        zb, zp, zc = (self.r.get(0x148, 0) & 0xFFFFF) * 8, (self.r.get(0x148, 0) >> 22) * 8, self.r.get(0x14C, 0)
        fcn = (s3d >> 6) & 3
        if self.restart == "trapezoid":
            self.carry = [0, 0, 0]
        for _ in range(self.lnth & 0x7FFF):
            while le > 0:
                lead, le = lead + ldir, le + ld
                c, z = [a + b for a, b in zip(c, xi)], z + zx
            while te > 0:
                trail, te = trail + tdir, te + td
            if self.restart == "span" or self.init and s3d & 8:
                self.carry = [0, 0, 0]
            if self.rng.random() < self.slip:
                self.carry = [(a + 7) & 15 for a in self.carry]
            n = (trail - lead) * fill
            for i in range(n + 8192 if n < 0 else n):
                x, sgn = ft.sext(lead + i * fill, 13), fill * ldir
                v = [rep.component(a + i * sgn * b) for a, b in zip(c, xi)]
                ok = left <= x <= right and top <= y <= bottom and self.r.get(0x2C8, 0) != 0
                at, zat = base + (y * pitch + x) * 2, zb + (y * zp + x) * 2
                if ok and zc & 1:
                    zz = min(0xFFFF, (z + i * sgn * zx) >> 12 & 0x1FFFF)
                    old = int.from_bytes(self.vram[zat:zat + 2], "little")
                    ok = {0: False, 1: zz < old, 7: True}[(zc >> 4) & 7]
                    if ok and zc & 0x100:
                        self.vram[zat:zat + 2] = zz.to_bytes(2, "little")
                if fcn == 2:
                    u = ((r(0x354, 28) + i * r(0x34C, 28)) >> 23) & 7
                    t = int.from_bytes(self.vram[self.r[0x1CC] + 2 * u:][:2], "little")
                    v = [dr._expand(t >> s & 31, 5, "replicate") for s in (10, 5, 0)]
                    if s3d >> 28 & 1 and not t >> 15:
                        ok = False
                    if self.r.get(0x308) == 0x02000005 and v[0] << 16 | v[1] << 8 | v[2] == self.r[0x300]:
                        ok = False
                if s3d >> 11 & 1:
                    old = dr.channels(int.from_bytes(self.vram[at:at + 2], "little"), fmt) if 0 <= x < pitch and y >= 0 else (0, 0, 0)
                    v = [min(255, a + dr._expand(b, dr._bits(fmt, k), "replicate")) for k, (a, b) in enumerate(zip(v, old))]
                q = []
                for k in range(3):
                    bits = dr._bits(fmt, k)
                    m = dr.m_full(v[k], bits, fmt == "555" and k == 1)
                    if s3d & 6 == 4:
                        q.append(min((1 << bits) - 1, (m + self.carry[k]) >> 4))
                        if ok or self.killed:
                            self.carry[k] = (self.carry[k] + m) & 15
                    elif s3d & 4:
                        rank = dr.RAGE_PRO[y % 8][x % 4]
                        q.append(dr.q_model(v[k], rank, bits, fmt == "555" and k == 1))
                        if ok or self.killed:
                            self.carry[k] = rank
                    else:
                        q.append(v[k] >> (8 - bits))
                        if ok or self.killed:
                            self.carry[k] = (self.carry[k] + (v[k] << bits - 4) + (v[k] >> 12 - bits)) & 15
                if ok:
                    p = q[0] << (10 if fmt == "555" else 11) | q[1] << 5 | q[2]
                    self.vram[at:at + 2] = p.to_bytes(2, "little")
            y, le, te = y + 1, le + li, te + ti
            c, z = [a + b for a, b in zip(c, yi)], z + zy


def run(model, only=None):
    rig = ft.Rig(model)
    res = tempfile.mkdtemp()
    runner = Runner(rig, res, out=open(os.devnull, "w"), only=only)
    runner.boot_state = {rig.info.devices[0].name: {"gu_init": {"ok": True, "vram_bytes": 4 << 20}}}
    runner.booted_for = runner._boot_key(rig.info)
    for t in load_tests([os.path.join(ROOT, "device-tests", "rage2_dither_carry.py")]):
        if only is None or t.name in only:
            runner.run_test(t)
    runner.close()
    return runner.summary, rep.analyse(res)


def main():
    s, a = run(Model())
    n = {k: sum(v.values()) for k, v in s.items()}
    check(all(v["pass"] == n[k] for k, v in s.items()), f"every case passes ({n})")
    st = a["steps"]
    check(all(r["before"] == r["seed"] for r in st.values()), "every first probe reads the seed's carry")
    check(st["nothing"]["seed"] == [3, 9, 15], "the seed leaves a different carry in each channel")
    drawing = rep_draws()
    walked = [c for c in st if c.split(":")[-1] in drawing]
    # the carry the mock keeps is the rule itself: "all" must fit, and alone wherever pixels were killed
    init = [c for c in walked if "init" in c and "ordered" not in c]
    check(all("all" in st[c]["fits"] for c in walked if "ordered" not in c and c not in init), "pixels all counted: 'all' fits every draw")
    check(all("last rank" in st[c]["fits"] for c in walked if "ordered" in c) and st["ordered_scissor"]["fits"] == ["last rank"],
          "ordered draws leave their last pixel's rank, drawn or not")
    check(all(st[c]["fits"] == ["restarts per span"] for c in init), f"DITHER_INIT restarts it per span ({init})")
    killed = ["scissor_right", "scissor_left", "scissor_top", "scissor_bottom", "scissor_all", "off_left", "off_top", "z_never", "z_part",
              "write_mask_0", "crossed", "texture_amask", "texture_key", "blend_scissor", "blend_z"]
    check(all(st[c]["fits"] == ["all"] for c in killed), "'all' is the only rule that fits where pixels were killed "
          + str({c: st[c]["fits"] for c in killed if st[c]["fits"] != ["all"]}))
    check(st["engine_reset"]["fits"] == ["cleared"] and st["565:engine_reset"]["fits"] == ["cleared"], "an engine reset shows as cleared")
    check(all(st[c]["fits"] == ["unchanged"] for c in ("nothing", "idle", "fill2d", "3d_off", "init_pulse", "565:nothing")),
          "steps that draw nothing in 3D: unchanged")
    check(all(r["span" if "init" in c else "never"] == r["of"] and r["coverage"] == 0 for c, r in a["draws"].items()),
          "drawings: every pixel by the rule")
    check(all(r["trapezoid"] < r["of"] for c, r in a["draws"].items() if "two_traps" in c)
          and all(r["never" if "init" in c else "span"] < r["of"] for c, r in a["draws"].items()), "and not by the other rules")
    check(all(r["identical"] and all(x["slips"] == [] and x["coverage"] == 0 for x in r["runs"]) for r in a["narrow"].values()),
          "narrow: no slips, nothing off")

    _, a = run(Model(killed=False), {"rage2_carry_step": None})
    check(all(a["steps"][c]["fits"] == ["drawn"] for c in ("scissor_right", "z_part", "texture_amask", "texture_key", "blend_z")),
          "a card that skips killed pixels: 'drawn'")
    _, a = run(Model(restart="span"), {"rage2_carry_step": None, "rage2_carry_draw": None})
    check(all(r["span"] == r["of"] > r["never"] for r in a["draws"].values()), "a card that restarts per span: found in the drawings")
    _, a = run(Model(restart="trapezoid"), {"rage2_carry_draw": None})
    check(all(r["trapezoid"] == r["of"] for c, r in a["draws"].items() if "init" not in c), "a card that restarts per trapezoid: found")
    _, a = run(Model(init=False), {"rage2_carry_step": {"draw_init"}, "rage2_carry_draw": None})
    check("all" in a["steps"]["draw_init"]["fits"] and a["draws"]["555:ramp_init"]["never"] == a["draws"]["555:ramp_init"]["of"],
          "a card that ignores DITHER_INIT: found")
    _, a = run(Model(slip=0.01), {"rage2_carry_narrow": {"w8_flat_noz", "w16_steep_z"}})
    got = {c: [len(x["slips"]) for x in r["runs"]] for c, r in a["narrow"].items()}
    check(all(1 <= k <= 12 for v in got.values() for k in v) and not any(r["identical"] for r in a["narrow"].values()),
          f"slips at 1 row in 100: found {got}")
    text = rep.report(a, rows=True)
    check("slips per drawing" in text and "rows" in text, "report renders")
    if "-v" in sys.argv:
        print(rep.report(run(Model())[1]))
    print(f"\n{failures} failure(s)")
    return 1 if failures else 0


def rep_draws():
    suite = load_tests([os.path.join(ROOT, "device-tests", "rage2_dither_carry.py")])[0].module
    return {n for n, steps in suite.STEPS.items() if any(s["op"] == "draw" for s in steps)}


if __name__ == "__main__":
    sys.exit(main())
