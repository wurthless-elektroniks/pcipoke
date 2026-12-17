#!/usr/bin/env python3
"""device-tests/rage2_blend.py and tools/rage2_blend_report.py against rage2_3d_regs_test.py's mock card
(plain trapezoids, no blending), plus the report's models on synthetic pixels made by one of them. Checks
the plumbing, not the card.

    python3 harness-tests/rage2_blend_test.py [-v]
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
import rage2_blend_report as rep  # noqa: E402
from pcipoke.runner import Runner, load_tests  # noqa: E402

failures = 0


def check(cond, what):
    global failures
    print(("ok   " if cond else "FAIL ") + what)
    if not cond:
        failures += 1


def synthetic():
    """Surfaces made by '(x f + 127) / 255' terms added, codes 6 = own colour, 7 = one minus other."""
    import importlib.util
    spec = importlib.util.spec_from_file_location("blend_suite", os.path.join(ROOT, "device-tests", "rage2_blend.py"))
    sys.modules.setdefault("pcipoke.testing", __import__("pcipoke.testing").testing)
    suite = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(suite)
    res = tempfile.mkdtemp()
    os.makedirs(os.path.join(res, "files"))
    term = rep.TERMS["(x f + 127) / 255"]
    mean = {6: "own", 7: "inv other"}
    lines = []

    def write(test, case, rows, inc, fog, sc, dc, src):
        cntl = suite._cntl(fog, sc, dc)
        lines.append(json.dumps({"test": test, "case": case, "what": "setup", "value": dict(
            rows=rows, pitch=256, alpha_y_inc=inc, scale_3d_cntl=cntl, source=list(src), fog_colour=suite.FOG_COLOUR)}))
        bg, bl = [], []
        for y in range(rows):
            a = min(255, (y * inc) >> 16)
            for x in range(256):
                bg.append(x * 0x010101)
                p = 0
                for ch in range(3):
                    s = src[ch]
                    d = (suite.FOG_COLOUR >> (16 - 8 * ch)) & 255 if fog == 2 else x
                    ms = rep.MEANINGS[sc] if sc < 6 else mean[sc]
                    md = rep.MEANINGS[dc] if dc < 6 else mean[dc]
                    o = min(255, term(s, rep.factor(ms, s, d, a)) + term(d, rep.factor(md, d, s, a)))
                    p |= o << (16 - 8 * ch)
                bl.append(p)
        for name, px in (("background", bg), ("blended", bl)):
            with open(os.path.join(res, "files", f"{test}_{case}_{name}.zlib"), "wb") as f:
                f.write(zlib.compress(struct.pack(f"<{len(px)}I", *px)))

    for case, (fog, sc, dc, src) in suite.FULL.items():
        write("rage2_blend_full", case, 256, 0x10000, fog, sc, dc, src)
    for case in ("s6_d0", "s0_d7", "s4_d5"):
        sc, dc = (int(p[1:]) for p in case.split("_"))
        write("rage2_blend_codes", case, 16, 17 * 0x10000, 1, sc, dc, suite.SRC_B)
    with open(os.path.join(res, "results.jsonl"), "w") as f:
        f.write("\n".join(lines) + "\n")
    return res


def main():
    rig = ft.Rig(rt.Model3D())
    res = tempfile.mkdtemp()
    runner = Runner(rig, res, out=open(os.devnull, "w"))
    runner.boot_state = {rig.info.devices[0].name: {"gu_init": {"ok": True, "vram_bytes": 4 << 20}}}
    runner.booted_for = runner._boot_key(rig.info)
    for t in load_tests([os.path.join(ROOT, "device-tests", "rage2_blend.py")]):
        runner.run_test(t)
    runner.close()
    s = runner.summary
    check(s["rage2_blend_full"]["pass"] == 16 and s["rage2_blend_codes"]["pass"] == 64, "all 80 cases pass")
    text = rep.report(rep.analyse(res))
    check("## Factor codes" in text, "report renders on the mock run")
    a = rep.analyse(synthetic())
    check(not a["backgrounds"] and not a["missing"], "synthetic: backgrounds d = X")
    check(a["best_term"] == "(x f + 127) / 255", f"synthetic: best term found ({a['best_term']})")
    check(not a["curves"]["SRCALPHA at s = 255"], "synthetic: SRCALPHA curve exact")
    m = a["models"]["srcalpha_invsrcalpha_b"]
    check(list(m)[0].startswith("terms added") and m[list(m)[0]] == m["of"], "synthetic: terms-added model 100%")
    f = a["models"]["fog_srcalpha_invsrcalpha"]
    check(list(f)[0].endswith("d = fog colour") and f[list(f)[0]] == f["of"], "synthetic: fog colour model 100%")
    c = a["codes"]
    check(c["s6_d0"]["src"] == "own" and c["s0_d7"]["dst"] == "inv other", "synthetic: codes 6 and 7 named")
    if "-v" in sys.argv:
        print(rep.report(a))
    print(f"\n{failures} failure(s)")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
