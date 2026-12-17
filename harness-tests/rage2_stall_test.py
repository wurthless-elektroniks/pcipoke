#!/usr/bin/env python3
"""device-tests/rage2_stall.py and tools/rage2_stall_report.py against rage2_3d_regs_test.py's mock card
(86Box's walk, never stalls). Checks the plumbing, not the card.

    python3 harness-tests/rage2_stall_test.py [-v]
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
import rage2_stall_report as rep  # noqa: E402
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
    for t in load_tests([os.path.join(ROOT, "device-tests", "rage2_stall.py")]):
        runner.run_test(t)
    runner.close()
    s = runner.summary
    check(s["rage2_stall_phase"]["pass"] == 17 and s["rage2_stall_variant"]["pass"] == 17
          and s["rage2_trap_small"]["pass"] == 8 and s["rage2_stall_patience"]["pass"] == 5, "all 47 cases pass")
    a = rep.analyse(res)
    v = a["rage2_stall_variant as_is"]
    check(v["rows"] > 0 and v["86box_end"]["DST_Y"] == 300, f"suspect drawn, 86Box ends at row 300 ({v['86box_end']})")
    check(a["rage2_stall_phase all"]["rows"] > 0, "whole stream drawn")
    check("first_difference" in a["rage2_trap_small meet_sign"], "small cases compared with 86Box")
    pat = rep.patience(res)
    check(pat["wrap_1000"]["idle_ms"] == 10 and pat["p383"]["gave_up"] is False, "patience: mock idle at once")
    text = rep.report(a, "as_is", pat)
    check("rage2_stall_variant as_is: row" in text, "report renders with --rows")
    if "-v" in sys.argv:
        print(text)
    print(f"\n{failures} failure(s)")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
