#!/usr/bin/env python3
"""device-tests/rage2_cl8_fixed.py and tools/rage2_cl8_fixed_report.py against rage2_3d_regs_test.py's mock
card (which ignores the DAC ports and textures). Checks the plumbing, not the card.

    python3 harness-tests/rage2_cl8_fixed_test.py [-v]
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
import rage2_cl8_fixed_report as rep  # noqa: E402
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
    for t in load_tests([os.path.join(ROOT, "device-tests", "rage2_cl8_fixed.py")]):
        runner.run_test(t)
    runner.close()
    s = runner.summary
    check(s["rage2_cl8_fixed"]["pass"] == 21, f"all 21 cases pass ({s['rage2_cl8_fixed']})")
    rows = rep.rows(res)
    check(len(rows) == 21 and all(r[2] != "-" for r in rows), "every case logged its entries")
    if "-v" in sys.argv:
        print(rep.table(["chip", "case", "mask", "drawn", "entries", "commonest", "note"], rows))
    print(f"\n{failures} failure(s)")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
