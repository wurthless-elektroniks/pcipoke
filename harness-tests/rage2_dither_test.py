#!/usr/bin/env python3
"""device-tests/rage2_dither.py and tools/rage2_dither_report.py against rage2_3d_regs_test.py's mock card
(plain white trapezoids, no dithering, no blending). Checks the plumbing, not the card.

    python3 harness-tests/rage2_dither_test.py [-v]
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
import rage2_dither_report as rep  # noqa: E402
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
    for t in load_tests([os.path.join(ROOT, "device-tests", "rage2_dither.py")]):
        runner.run_test(t)
    runner.close()
    s = runner.summary
    check(s["rage2_dither_ordered"]["pass"] == 2 and s["rage2_dither_diffuse"]["pass"] == 26
          and s["rage2_dither_blend"]["pass"] == 12, "all 40 cases pass")
    a = rep.analyse(res)
    check(set(a["ordered"]) == {"555", "565"} and "green" in a["ordered"]["565"], "ordered analysed")
    check("repeat_44" in a["diffuse"] and any(k.startswith("third") for k in a["diffuse"]["repeat_44"]["rows"]),
          "repeat case: three draws")
    check(len(a["blend"]) == 12, "blend cases analysed")
    # the ordered fit against pixels made with the Rage Pro rule itself
    syn = tempfile.mkdtemp()
    os.makedirs(os.path.join(syn, "files"))
    open(os.path.join(syn, "results.jsonl"), "w").close()
    import struct
    import zlib
    for fmt in ("555", "565"):
        px = [0] * (256 * 32)
        for v in range(256):
            for cy in range(8):
                for cx in range(4):
                    rank = rep.RAGE_PRO[cy][cx]
                    r, b = rep.q_model(v, rank, 5), rep.q_model(v, rank, 5)
                    g = rep.q_model(v, rank, 5, True) if fmt == "555" else rep.q_model(v, rank, 6)
                    p = (r << 10) | (g << 5) | b if fmt == "555" else (r << 11) | (g << 5) | b
                    px[(8 * (v // 64) + cy) * 256 + 4 * (v % 64) + cx] = p
        with open(os.path.join(syn, "files", f"rage2_dither_ordered_{fmt}_surface.zlib"), "wb") as f:
            f.write(zlib.compress(struct.pack(f"<{len(px)}H", *px)))
    o = rep.ordered(syn, {})
    check(all(o[f][c]["rage_pro_fit"] == 1.0 and o[f][c]["table_is_rage_pro"] for f in o for c in o[f]),
          "ordered fit: Rage Pro pixels give 100% and the Rage Pro table, 555 and 565")
    text = rep.report(a)
    check("## Ordered, 565" in text and "## Error diffusion" in text and "## Blending" in text, "report renders")
    if "-v" in sys.argv:
        print(text[:3000])
    print(f"\n{failures} failure(s)")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
