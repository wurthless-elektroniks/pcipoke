#!/usr/bin/env python3
"""device-tests/rage2_vram.py against rage2_3d_regs_test.py's mock card (whose VRAM and 2D fills always
work, whatever HW_DEBUG says). Checks the plumbing, not the card.

    python3 harness-tests/rage2_vram_test.py
"""
import json
import os
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(ROOT, "client"))
import rage2_3d_regs_test as rt  # noqa: E402
import rage2_fields_test as ft  # noqa: E402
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
    for t in load_tests([os.path.join(ROOT, "device-tests", "rage2_vram.py")]):
        runner.run_test(t)
    runner.close()
    s = runner.summary
    check(s["rage2_vram"]["pass"] == 2, f"both cases pass ({s['rage2_vram']})")
    rows = [json.loads(line) for line in open(os.path.join(res, "results.jsonl"))]
    by = {(r["case"], r["what"]): r["value"] for r in rows}
    check(by[("stream", "HW_DEBUG")]["value"] == 0xB, "stream case writes 0x0000000B")
    for case in ("boot", "stream"):
        for what in ("host", "clear (engine fill to 0, 32 bpp)", "fill32"):
            v = by.get((case, what))
            check(v is not None and v["wrong_low"]["value"] == 0 and v["wrong_high"]["value"] == 0,
                  f"{case} {what}: logged, nothing wrong on the mock")
        v = by.get((case, "fill16"))
        check(v is not None and [x["value"] for x in v["wrong_by_place"]] == [0, 0, 0, 0],
              f"{case} fill16: logged, nothing wrong on the mock")
    print(f"\n{failures} failure(s)")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
