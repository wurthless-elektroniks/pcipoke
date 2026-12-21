#!/usr/bin/env python3
"""device-tests/rage2_crossed.py and its report against a mock card that draws with tools/rage2_render.c (the mock of
rage2_vram_weak_test.py). Checks that the suite records all its drawing depends on and that the report draws it again,
and shows what the renderer predicts: pixels at negative X and past the pitch land in the rows around. Whether the card
does that is the card's to say.

    python3 harness-tests/rage2_crossed_test.py [-v]
"""
import os
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(ROOT, "client"))
sys.path.insert(0, os.path.join(ROOT, "tools"))
import rage2_crossed_report as rc  # noqa: E402
import rage2_vram_weak_test as vw  # noqa: E402
from pcipoke.runner import Runner, load_tests  # noqa: E402
from rage2_render import Renderer  # noqa: E402

failures = 0


def check(cond, what):
    global failures
    print(("ok   " if cond else "FAIL ") + what)
    if not cond:
        failures += 1


def main():
    with Renderer() as renderer:
        rig, res = vw.Rig(vw.Model(renderer)), tempfile.mkdtemp()
        runner = Runner(rig, res, out=open(os.devnull, "w"))
        runner.boot_state = {rig.info.devices[0].name: {"gu_init": {"ok": True, "vram_bytes": 4 << 20}}}
        runner.booted_for = runner._boot_key(rig.info)
        for t in load_tests([os.path.join(ROOT, "device-tests", "rage2_crossed.py")]):
            runner.run_test(t)
        runner.close()
        got = runner.summary
        check(all(sum(v.values()) == v["pass"] for v in got.values()) and sum(v["pass"] for v in got.values()) == 13,
              f"every case runs: {dict(got)}")
        a = rc.analyse(res, renderer)
        if "-v" in sys.argv:
            print(rc.report(a))
        exact = all(not sf["diff"] for r in a.values() for sf in r["surfaces"].values())
        check(len(a) == 13 and exact, "the report draws every case again")
        out = {c: r["surfaces"]["colour"]["outside"][1] for c, r in a.items()}
        # a pixel at X -n lands n pixels before its row: from -64, only the first row's 48 (-64..-17) leave the three rows;
        # across -4096..4095, rows 24..26 each cover rows 8..41 bar their 16 pixels, so the 31 other rows are all drawn
        check(out["ltr_by16_sc0"] == 0 and out["ltr_by16_left64"] == 48 and out["ltr_by16_full"] == 31 * 256
              and out["rtl_by16_left4096"] == 16 * 256, f"the renderer's prediction: {out}")
    print(f"\n{failures} failure(s)")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
