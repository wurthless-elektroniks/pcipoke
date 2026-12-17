#!/usr/bin/env python3
"""device-tests/rage2_3d_st.py and tools/rage2_3d_st_report.py against rage2_3d_regs_test.py's mock card,
which walks trapezoids as 86Box does (no agent needed). Checks the plumbing, not the card.

    python3 harness-tests/rage2_3d_st_test.py [-v]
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
import rage2_3d_st_report as rep  # noqa: E402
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
    for t in load_tests([os.path.join(ROOT, "device-tests", "rage2_3d_st.py")]):
        runner.run_test(t)
    runner.close()
    s = runner.summary
    check(s["rage2_st_isolate"]["pass"] == 156 and s["rage2_3d_overflow"]["pass"] == 6, "all 162 cases pass")
    a = rep.analyse(res)
    iso = a["isolate"]
    check(all(v == 0 for v in iso["shade:none:half3"]["delta"].values()), "nothing set: nothing moves")
    check(iso["shade:T_Y_INC:vert3"]["delta"]["T_START"] == 3 * 0x40000, "T_Y_INC alone: T_START += 3 x it")
    check(iso["tex:S_XINC_START:right1"]["delta"]["S_START"] == 0x40000, "S_XINC_START alone, one step: S += it")
    check(iso["shade:S_START:init1"]["lead_steps"] == 2, "init1: two lead steps")
    ov = a["overflow"]
    check(len(ov["colour_span"]["rgb"]["4"]) == 32 and ov["z_span_up"]["z"] is not None, "overflow pixels and Z logged")
    text = rep.report(a)
    check("### tex, init1" in text and "## Overflow cases" in text, "report renders")
    if "-v" in sys.argv:
        print(text)
    print(f"\n{failures} failure(s)")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
