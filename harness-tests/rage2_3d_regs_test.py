#!/usr/bin/env python3
"""device-tests/rage2_3d_regs.py and tools/rage2_3d_regs_report.py against a mock card (no agent needed).

    python3 harness-tests/rage2_3d_regs_test.py [-v]

The mock extends rage2_fields_test.py's: 3D registers masked to 86Box's fields (colours 0x01FFFFF0, Z
0x1FFFFFFF, edge terms 18 bits), the S/T and colour blocks ignoring writes while SCALE_3D_FCN is 0,
SCALE_X_INC an alias of RED_X_INC, and trapezoids walked as 86Box walks them (the report's own model), so
the report must find every edge and interpolator equal to 86Box and a zero residual where the lead
steps evenly. This checks the plumbing, not the card.
"""
import importlib.util
import os
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(ROOT, "client"))
sys.path.insert(0, os.path.join(ROOT, "tools"))
import rage2_fields_test as ft  # noqa: E402
import rage2_3d_regs_report as rep  # noqa: E402
from pcipoke.runner import Runner, load_tests  # noqa: E402

failures = 0


def check(cond, what):
    global failures
    print(("ok   " if cond else "FAIL ") + what)
    if not cond:
        failures += 1


def load(path, name):
    spec = importlib.util.spec_from_file_location(name, path)
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


suite = load(os.path.join(ROOT, "device-tests", "rage2_3d_regs.py"), "suite3d")
NAME = {v: k for k, v in suite.REG3D.items()}
MASK = {}
for _n, _o in suite.REG3D.items():
    if _n.startswith(("RED", "GREEN", "BLUE", "ALPHA")):
        MASK[_o] = 0x01FFFFF0
    elif _n in ("Z_START", "Z_X_INC", "Z_Y_INC"):
        MASK[_o] = 0x1FFFFFFF
    elif "BRES" in _n:
        MASK[_o] = 0x3FFFF


class Model3D(ft.Model):
    def write(self, off, v):
        if off == 0x1F0:
            off = 0x3C0                                     # SCALE_X_INC is RED_X_INC
        if off >= 0x340 and not (self.r.get(0x1FC, 0) >> 6) & 3:
            return                                          # 3D off: the S/T and colour blocks ignore writes
        if off in MASK:
            v &= MASK[off]
        super().write(off, v)

    def read(self, off):
        return super().read(0x3C0 if off == 0x1F0 else off)

    def trap(self):
        r = lambda o: self.r.get(o, 0)                      # noqa: E731
        setup = dict(cntl=r(0x130), rows=self.lnth & 0x7FFF, lead_x=ft.sext(self.dst_y_x >> 16, 13),
                     trail_x=self.trail, y=ft.sext(self.dst_y_x, 15),
                     lead=[rep.sx(r(o), 18) for o in (0x124, 0x128, 0x12C)],
                     trail=[rep.sx(r(o), 18) for o in (0x138, 0x13C, 0x140)])
        before = {n: r(o) for o, n in NAME.items()}
        m = rep.model(setup, before)
        super().trap()
        self.dst_y_x = ((m["DST_X"] & 0x1FFF) << 16) | (m["DST_Y"] & 0x7FFF)
        self.r[0x124], self.r[0x138] = m["DST_BRES_ERR"] & 0x3FFFF, m["TRAIL_BRES_ERR"] & 0x3FFFF
        self.lnth = (self.lnth & 0x7FFF) | ((m["TRAIL_X"] & 0x7FFF) << 16)
        for n, v in m["interp"].items():
            o = suite.REG3D[n]
            self.r[o] = v & MASK.get(o, 0xFFFFFFFF)


def main():
    model = Model3D()
    rig = ft.Rig(model)
    res = tempfile.mkdtemp()
    runner = Runner(rig, res, out=open(os.devnull, "w"))
    runner.boot_state = {rig.info.devices[0].name: {"gu_init": {"ok": True, "vram_bytes": 4 << 20}}}
    runner.booted_for = runner._boot_key(rig.info)
    for t in load_tests([os.path.join(ROOT, "device-tests", "rage2_3d_regs.py")]):
        runner.run_test(t)
    runner.close()
    s = runner.summary
    check(s["rage2_3d_readback"]["pass"] == 53 and s["rage2_3d_live"]["pass"] == 22, "all 75 cases pass")
    a = rep.analyse(res)
    text = rep.report(a)
    rb = a["readback"]
    check(rb["RED_START"]["fcn3"]["mask"] == 0x01FFFFF0 and rb["RED_START"]["fcn3"]["pattern_and_mask"],
          "RED_START: mask 0x01fffff0, patterns consistent")
    check(rb["RED_START"]["fcn0"]["mask"] == 0, "RED_START: writes ignored with SCALE_3D_FCN 0")
    check(rb["DST_BRES_ERR"]["fcn0"]["mask"] == 0x3FFFF, "DST_BRES_ERR: 18 bits in both passes")
    check("RED_X_INC" in rb["SCALE_X_INC"]["fcn3"]["also_changed"], "SCALE_X_INC: its alias RED_X_INC found")
    lv = a["live"]
    check(all(all(x == y for x, y in d["edges"].values()) for d in lv.values()), "edges: mock = 86Box model")
    check(all(i["86box_raw"] == i["after_raw"] for d in lv.values() for i in d["interp"].values()),
          "interpolators: mock = 86Box model")
    check(lv["half_7"]["lead_steps_measured"] == 3 and lv["two_3"]["lead_steps_measured"] == 6,
          f"lead steps: half 7 rows 3, two 3 rows 6 ({lv['half_7']['lead_steps_measured']}, "
          f"{lv['two_3']['lead_steps_measured']})")
    check(lv["init_pos_3"]["lead_steps_86box"] == 2, "init_pos: 86Box's two steps before the first row")
    check(lv["half_3"]["interp"]["GREEN_START"]["residual"] == 0, "residual 0 when steps match")
    check(lv["tie_nosign_4"]["lead_steps_86box"] != lv["tie_sign_4"]["lead_steps_86box"],
          "BRES_SIGN changes the tie walk")
    check("## Edges after each trapezoid" in text and "## S/T" in text, "report renders")
    if "-v" in sys.argv:
        print(text)
    print(f"\n{failures} failure(s)")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
