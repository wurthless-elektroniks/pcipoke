#!/usr/bin/env python3
"""device-tests/rage2_z.py and tools/rage2_z_report.py against rage2_3d_regs_test.py's mock card (which
draws trapezoids but has no Z buffer), plus the report's plane model on a synthetic surface. Checks the
plumbing, not the card.

    python3 harness-tests/rage2_z_test.py [-v]
"""
import json
import os
import struct
import sys
import tempfile
import zlib

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(ROOT, "client"))
sys.path.insert(0, os.path.join(ROOT, "tools"))
import rage2_3d_regs_test as rt  # noqa: E402
import rage2_fields_test as ft  # noqa: E402
import rage2_z_report as rep  # noqa: E402
from pcipoke.runner import Runner, load_tests  # noqa: E402

failures = 0


def check(cond, what):
    global failures
    print(("ok   " if cond else "FAIL ") + what)
    if not cond:
        failures += 1


def synthetic():
    """A left-stepping trapezoid whose Z is the truncated plane, the last pixel of row 1 one off."""
    res = tempfile.mkdtemp()
    os.makedirs(os.path.join(res, "files"))
    z = dict(Z_START=0x0123456, Z_X_INC=0x0ABC, Z_Y_INC=0x1F0F3)
    setup = dict(mode="tex", pattern="left3", zset="frac", rows=2, lead_x=30, y=4, dst_cntl=0x6022, pitch=64, z=z)
    colour, zb = [0] * (64 * 16), [0x5A5A] * (64 * 16)
    for r, (x0, x1) in enumerate(((30, 40), (29, 40))):
        for x in range(x0, x1):
            colour[(4 + r) * 64 + x] = 0x7C1F
            zb[(4 + r) * 64 + x] = rep.depth(z["Z_START"] + r * z["Z_Y_INC"] - (x - 30) * z["Z_X_INC"])
    zb[5 * 64 + 39] += 1
    for name, px in (("colour", colour), ("z", zb)):
        with open(os.path.join(res, "files", f"rage2_z_plane_c_{name}.zlib"), "wb") as f:
            f.write(zlib.compress(struct.pack(f"<{len(px)}H", *px)))
    with open(os.path.join(res, "results.jsonl"), "w") as f:
        f.write(json.dumps({"test": "rage2_z_plane", "case": "c", "what": "setup", "value": setup}) + "\n")
    return res


def main():
    rig = ft.Rig(rt.Model3D())
    res = tempfile.mkdtemp()
    runner = Runner(rig, res, out=open(os.devnull, "w"))
    runner.boot_state = {rig.info.devices[0].name: {"gu_init": {"ok": True, "vram_bytes": 4 << 20}}}
    runner.booted_for = runner._boot_key(rig.info)
    for t in load_tests([os.path.join(ROOT, "device-tests", "rage2_z.py")]):
        runner.run_test(t)
    runner.close()
    s = runner.summary
    check(s["rage2_z_plane"]["pass"] == 81, "all 81 cases pass")
    a = rep.analyse(res)
    check(len(a) == 81 and all("drawn" in d for d in a.values()), "81 cases analysed")
    check("## Z written" in rep.report(a, ("all",)), "report renders")
    b = rep.analyse(synthetic())["c"]
    check(b["drawn"] == 21 and b["plane"] == 20, f"synthetic: plane model (DST_X_DIR clear) {b['plane']} of 21")
    check(b["rows"][1]["diff"][-1] == 1, "synthetic: the odd pixel shows as +1")
    if "-v" in sys.argv:
        print(rep.report(rep.analyse(synthetic()), ("all",)))
    print(f"\n{failures} failure(s)")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
