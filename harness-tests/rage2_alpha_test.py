#!/usr/bin/env python3
"""device-tests/rage2_alpha.py and tools/rage2_alpha_report.py against rage2_3d_regs_test.py's mock card
(plain white trapezoids, alpha bits left as the mock draws them). Checks the plumbing, not the card; the
86Box alpha model is checked on a few hand-worked pixels.

    python3 harness-tests/rage2_alpha_test.py [-v]
"""
import os
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(ROOT, "client"))
sys.path.insert(0, os.path.join(ROOT, "tools"))
import rage2_3d_regs_test as rt  # noqa: E402
import rage2_fields_test as ft  # noqa: E402
import rage2_alpha_report as rep  # noqa: E402
from pcipoke.runner import Runner, load_tests  # noqa: E402

failures = 0


def check(cond, what):
    global failures
    print(("ok   " if cond else "FAIL ") + what)
    if not cond:
        failures += 1


def main():
    rig = ft.Rig(rt.Model3D())
    res = tempfile.mkdtemp()
    runner = Runner(rig, res, out=open(os.devnull, "w"))
    runner.boot_state = {rig.info.devices[0].name: {"gu_init": {"ok": True, "vram_bytes": 4 << 20}}}
    runner.booted_for = runner._boot_key(rig.info)
    for t in load_tests([os.path.join(ROOT, "device-tests", "rage2_alpha.py")]):
        runner.run_test(t)
    runner.close()
    s = runner.summary
    check(s["rage2_alpha_dst"]["pass"] == 42 and s["rage2_alpha_tex"]["pass"] == 20, "all 62 cases pass")
    a = rep.analyse(res)
    check(len(a) == 62 and all("rows" in d for d in a.values()), "62 cases analysed with rows")
    check(all(d["background_ok"] == 512 for k, d in a.items() if not k.startswith("dst:4444")),
          "backgrounds read back as filled (1555, 8888)")
    # the 86Box alpha model on hand-worked pixels
    s1555 = dict(scale_3d_cntl=0x2C1, texel=None)
    check(rep.model_86box(s1555, "1555", 0, ["127", 0x7F0000, 0], 0) == 0
          and rep.model_86box(s1555, "1555", 0, ["128", 0x800000, 0], 0) == 1, "1555: bit set from 128")
    check(rep.model_86box(s1555, "1555", 31, ["ramp", 0, 0x40000], 0) == 0
          and rep.model_86box(s1555, "1555", 32, ["ramp", 0, 0x40000], 0) == 1, "ramp crosses 128 at x 32")
    keep = dict(scale_3d_cntl=0x2C1 | (1 << 11) | (1 << 19), texel=None)
    check(rep.model_86box(keep, "8888", 0, ["0", 0, 0], 0xAA000000) == 0xAA, "ZERO/ONE keeps destination alpha")
    tex = dict(scale_3d_cntl=0x01000281 | (1 << 30) | (1 << 28), texel=0x7C1F)
    check(rep.model_86box(tex, "1555", 0, ["255", 0xFF0000, 0], 0x8000) == "drop", "AMASK, texel alpha 0: dropped")
    check(rep.model_86box(dict(scale_3d_cntl=0x2C1 | (2 << 11), texel=None), "1555", 0, ["0", 0, 0], 0) is None,
          "fog: no model")
    text = rep.report(a, ("all",))
    check("## Alpha written" in text and "### dst:1555_set_plain" in text, "report renders")
    if "-v" in sys.argv:
        print(text[:4000])
    print(f"\n{failures} failure(s)")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
