#!/usr/bin/env python3
"""device-tests/rage2_blend67.py and tools/rage2_blend67_report.py against rage2_3d_regs_test.py's mock
card (plain trapezoids, no blending), plus the report on synthetic surfaces made with one rule. Checks
the plumbing, not the card.

    python3 harness-tests/rage2_blend67_test.py [-v]
"""
import importlib.util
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
import rage2_blend_test as bt  # noqa: E402
import rage2_blend67_report as rep  # noqa: E402
from pcipoke.runner import Runner, load_tests  # noqa: E402

failures = 0
TEST = {g: t for t, g in rep.GROUPS.items()}


def check(cond, what):
    global failures
    print(("ok   " if cond else "FAIL ") + what)
    if not cond:
        failures += 1


def suite():
    spec = importlib.util.spec_from_file_location("blend67_suite", os.path.join(ROOT, "device-tests", "rage2_blend67.py"))
    sys.modules.setdefault("pcipoke.testing", __import__("pcipoke.testing").testing)
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


def synthetic(rule, t):
    """A rage2_blend67 run whose 8888 surfaces follow `rule` (textured: the texel's alpha), 16 bpp
    surfaces with source 6/7 equal to 4/5."""
    s67 = suite()
    res = tempfile.mkdtemp()
    os.makedirs(os.path.join(res, "files"))
    texel_rgb = (0x84, 0x42, 0xC6)
    lines = []
    for (group, case), c in s67.CASES.items():
        code, bpp = s67.FORMATS[c["fmt"]]
        cntl = c["cntl"]
        fog, sc, dc = (cntl >> 11) & 3, (cntl >> 16) & 7, (cntl >> 19) & 7
        lines.append(json.dumps({"test": TEST[group], "case": case, "what": "setup", "value": dict(
            group=group, format=c["fmt"], bpp=bpp, rows=s67.ROWS, pitch=s67.PITCH, alpha_y_inc=s67.A_Y_INC,
            scale_3d_cntl=cntl, source=list(s67.SRC_B), texel=c["texel"], fog_colour=s67.FOG_COLOUR)}))
        bg, bl = [], []
        for y in range(s67.ROWS):
            a = min(255, (y * s67.A_Y_INC) >> 16)
            for x in range(s67.PITCH):
                if bpp == 2:
                    bg.append(0)
                    bl.append((4 if sc in (4, 6) else 5) * 1000 + x)        # 6 = 4, 7 = 5
                    continue
                bg.append(x * 0x010101)
                src, aa = s67.SRC_B, a
                if c["texel"] is not None:
                    src, aa = texel_rgb, 255 if c["texel"] & 0x8000 else 0
                p = 0
                for ch in range(3):
                    d = (s67.FOG_COLOUR >> (16 - 8 * ch)) & 255 if fog == 2 else x
                    p |= rep.predict(t, rule, src[ch], d, aa, sc, dc) << (16 - 8 * ch)
                bl.append(p)
        fmt = "I" if bpp == 4 else "H"
        for name, px in (("background", bg), ("blended", bl)):
            with open(os.path.join(res, "files", f"{TEST[group]}_{case}_{name}.zlib"), "wb") as f:
                f.write(zlib.compress(struct.pack(f"<{len(px)}{fmt}", *px)))
    with open(os.path.join(res, "results.jsonl"), "w") as f:
        f.write("\n".join(lines) + "\n")
    return res


def main():
    rig = ft.Rig(rt.Model3D())
    res = tempfile.mkdtemp()
    runner = Runner(rig, res, out=open(os.devnull, "w"))
    runner.boot_state = {rig.info.devices[0].name: {"gu_init": {"ok": True, "vram_bytes": 4 << 20}}}
    runner.booted_for = runner._boot_key(rig.info)
    for t in load_tests([os.path.join(ROOT, "device-tests", "rage2_blend67.py")]):
        runner.run_test(t)
    runner.close()
    s = runner.summary
    counts = {g: s[t]["pass"] for t, g in rep.GROUPS.items()}
    check(counts == {"tex": 18, "fog": 16, "bits": 10, "16bpp": 8}, f"all 52 cases pass ({counts})")

    blend_run = bt.synthetic()
    t, conflicts = rep.product_table(blend_run)
    check(len(t) > 60000 and not conflicts, f"product table from the synthetic blend run ({len(t)} entries)")
    text = rep.report(rep.analyse(res, blend_run))
    check("## fog" in text and "## 16bpp" in text, "report renders on the mock run")

    a = rep.analyse(synthetic("src alias", t), blend_run)
    check(not a["missing"], "synthetic: nothing missing")
    check(a["texel_colour"] == {"a0": [0x84, 0x42, 0xC6], "a1": [0x84, 0x42, 0xC6]}, "synthetic: texel colours read")
    exact = lambda k, col: a["fits"][k][col] == a["fits"][k]["of"]  # noqa: E731
    check(exact("fog:s6_d7", "src alias") and not exact("fog:s6_d7", "bitwise")
          and not exact("fog:s6_d7", "both alias"), "synthetic fog s6_d7: src alias only")
    check(exact("bits:bit10_s7_d0", "src alias") and not exact("bits:bit10_s7_d0", "bitwise"),
          "synthetic bits s7_d0: src alias, not bitwise")
    check(exact("tex:a1_s6_d0", "src alias (texel a)") and not exact("tex:a1_s6_d0", "src alias (iterator a)"),
          "synthetic tex a1_s6_d0: texel alpha, not the iterator's")
    check(exact("tex:a0_s4_d0", "bitwise (texel a)"), "synthetic tex a0_s4_d0: codes 4/5 fit every rule")
    check(a["16bpp"]["1555"] == {"s6 vs s4": 0, "s7 vs s5": 0, "s6 vs s7": 4096, "s4 vs s5": 4096},
          f"synthetic 16bpp: 6 = 4, 7 = 5 ({a['16bpp'].get('1555')})")
    if "-v" in sys.argv:
        print(rep.report(a))
    print(f"\n{failures} failure(s)")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
