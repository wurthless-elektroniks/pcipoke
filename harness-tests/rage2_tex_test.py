#!/usr/bin/env python3
"""device-tests/rage2_tex.py and tools/rage2_tex_report.py against rage2_3d_regs_test.py's mock card (no
texturing: it draws plain trapezoids), plus the report's models on synthetic surfaces drawn by them.
Checks the plumbing, not the card.

    python3 harness-tests/rage2_tex_test.py [-v]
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
import rage2_tex_report as rep  # noqa: E402
from pcipoke.runner import Runner, load_tests  # noqa: E402

failures = 0


def check(cond, what):
    global failures
    print(("ok   " if cond else "FAIL ") + what)
    if not cond:
        failures += 1


def suite():
    spec = importlib.util.spec_from_file_location("tex_suite", os.path.join(ROOT, "device-tests", "rage2_tex.py"))
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    import pcipoke.testing as testing
    testing._registry.clear()
    return m


def synthetic(m):
    """Surfaces drawn by the report's own models: palette right, addressing right, mip by 86Box's LOD."""
    res = tempfile.mkdtemp()
    os.makedirs(os.path.join(res, "files"))
    lines = []

    def save(test, case, setup, px):
        lines.append(json.dumps({"test": test, "case": case, "what": "setup", "value": setup}))
        with open(os.path.join(res, "files", f"{test}_{case}_surface.zlib".replace(":", "_")), "wb") as f:
            f.write(zlib.compress(struct.pack(f"<{len(px)}I", *px)))

    def st_of(d):
        v = {n: 0 for n in m.ST}
        v.update({k: x & 0xFFFFFFFF for k, x in d.items()})
        return v

    save("rage2_tex_palette", "cl8", dict(rows=64, pitch=64), [rep.PAL[16 * (y // 4) + x // 4] for y in range(64) for x in range(64)])
    for case in ("s_step_odd:32x32", "quadratic:32x32", "wrap:32x8"):
        name, shape = case.split(":")
        tsp, w, h = m.SHAPES[shape]
        st = st_of(m.ADDR[name])
        px = []
        for y in range(32):
            for x in range(64):
                u = (rep.coord(st, "S", x, y) >> 21) & (w - 1)
                v = (rep.coord(st, "T", x, y) >> 21) & (h - 1)
                px.append((((u << 3) | (u >> 2)) << 16) | (((v << 3) | (v >> 2)) << 8))
        save("rage2_tex_addr", case, dict(rows=32, pitch=64, st=st, tex_size_pitch=tsp), px)
    for case in ("iso_2.9", "ramp", "x3_y3_cross3"):
        st = st_of(m.MIP[case])
        px = []
        for y in range(32):
            for x in range(64):
                lv = rep.lod_86box(st, x)
                n, shift = 64 >> lv, 26 - (6 - lv)
                u, v = (rep.coord(st, "S", x, y) >> shift) & (n - 1), (rep.coord(st, "T", x, y) >> shift) & (n - 1)
                val = u | (v << 6) | (lv << 12)
                r, g, b = val >> 10, (val >> 5) & 31, val & 31
                px.append((((r << 3) | (r >> 2)) << 16) | (((g << 3) | (g >> 2)) << 8) | ((b << 3) | (b >> 2)))
        save("rage2_tex_mip", case, dict(rows=32, pitch=64, st=st), px)
    st = st_of(m.FILT["mag_bilinear"]["st"])
    fn = rep.LERPS["(a(256-f)+bf+128)>>8"]
    px = []
    for y in range(256):
        for x in range(256):
            u, fu = rep._axis(rep.coord(st, "S", x, y), 1, 8)
            v, fv = rep._axis(rep.coord(st, "T", x, y), 1, 8)
            r = fn(255 * (u & 1), 255 * (((u + 1) & 31) & 1), fu)
            g = fn(255 * (v & 1), 255 * (((v + 1) & 31) & 1), fv)
            cb = lambda uu, vv: 255 * (uu & vv & 1)                                   # noqa: E731
            b = fn(fn(cb(u, v), cb((u + 1) & 31, v), fu), fn(cb(u, (v + 1) & 31), cb((u + 1) & 31, (v + 1) & 31), fu), fv)
            px.append((r << 16) | (g << 8) | b)
    save("rage2_tex_filter", "mag_bilinear", dict(rows=256, pitch=256, st=st, background=0), px)
    st = st_of(m.STODD["rows_odd"]["st"])
    ws, wt = rep.st_walk(st, "S", 64, mx=True, my=True), rep.st_walk(st, "T", 64, mx=True, my=True)
    px = []
    for y in range(64):
        for x in range(64):
            u, v = ((ws[y][0] + x * ws[y][1]) >> 21) & 31, ((wt[y][0] + x * wt[y][1]) >> 21) & 31
            px.append((((u << 3) | (u >> 2)) << 16) | (((v << 3) | (v >> 2)) << 8))
    save("rage2_tex_st", "rows_odd", dict(rows=64, pitch=64, st=st), px)
    # the 6d follow-up cases, each drawn by the variant named after it (the report's own pixel walk)
    for case, variant in (("lowbits_x2", "first-order masked at every step"),
                          ("lowbits_y2", "first-order masked at load only"),
                          ("lowbits_xy2", "first-order masked at load only"),
                          ("lowbits_x2_rtl", "first-order masked at every step"),
                          ("span_odd_rtl", "first-order masked once a row (fits run 20261216-152459)"),
                          ("span_neg_odd", "first-order masked once a row, toward zero"),
                          ("rows_neg_odd", "first-order masked once a row, toward zero")):
        c = m.STODD[case]
        setup = dict(rows=64, pitch=64, st=st_of(c["st"]), rtl=c.get("rtl", False))
        save("rage2_tex_st", case, setup, rep.st_pixels(setup, variant))
    with open(os.path.join(res, "results.jsonl"), "w") as f:
        f.write("\n".join(lines) + "\n")
    return res


def main():
    rig = ft.Rig(rt.Model3D())
    res = tempfile.mkdtemp()
    runner = Runner(rig, res, out=open(os.devnull, "w"))
    runner.boot_state = {rig.info.devices[0].name: {"gu_init": {"ok": True, "vram_bytes": 4 << 20}}}
    runner.booted_for = runner._boot_key(rig.info)
    for t in load_tests([os.path.join(ROOT, "device-tests", "rage2_tex.py")]):
        runner.run_test(t)
    runner.close()
    s = runner.summary
    m = suite()
    n = {"palette": len(m.PALETTE), "addr": len(m.ADDR_CASES), "mip": len(m.MIP), "lod": len(m.LOD), "dac": len(m.DAC),
         "cl8": len(m.CL8), "macpal": len(m.MACPAL),
         "filter": len(m.FILT), "mipblend": len(m.MIPBLEND), "st": len(m.STODD)}
    check(all(s[f"rage2_tex_{k}"]["pass"] == v for k, v in n.items()), f"all {sum(n.values())} cases pass")
    a = rep.analyse(res)
    text = rep.report(a, ("all",))
    check("## Mip level" in text and "## Level thresholds" in text and len(a["lod"]) == n["lod"],
          "report renders on the mock run, level thresholds included")
    check(len(a["dac"]) == n["dac"] and "## Palette through the DAC" in text, "DAC cases analysed and shown")
    check(len(a["cl8"]) == n["cl8"] and "## CL8 texels" in text, "CL8 cases analysed and shown")
    check(len(a["macpal"]) == n["macpal"] and "## The Mac driver's palette" in text, "Mac palette cases analysed and shown")
    check(len(a["filter"]) == n["filter"] and len(a["mipblend"]) == n["mipblend"] and "## Filtering" in text,
          "filter and mip-blend cases analysed and shown")
    check(len(a["st"]) == n["st"] and "## S/T low bits" in text, "S/T low-bit cases analysed and shown")
    check(rep.lod_9_8(9 * (1 << 20) // 8) == 1 and rep.lod_9_8(9 * (1 << 20) // 8 - 1) == 0
          and rep.lod_9_8(9 * (1 << 20) // 4) == 2, "9/8 rule: level 1 from 1.125 texels, 2 from 2.25")
    b = rep.analyse(synthetic(m))
    check(b["palette"]["cl8"]["own"] == 4096, "synthetic: palette entries found")
    check(all(d["hits"]["model"] == d["of"] for d in b["addr"].values()), "synthetic: addressing model 100%")
    check(b["addr"]["quadratic:32x32"]["hits"]["k(k+1)/2"] < b["addr"]["quadratic:32x32"]["of"],
          "synthetic: the quadratic variant tells k(k-1)/2 from k(k+1)/2")
    check(all(d["86box_level"] == d["of"] and d["texel_at_level"] == d["of"] for d in b["mip"].values()),
          "synthetic: 86Box's level and the texel at it 100%")
    check(set(b["mip"]["ramp"]["levels"]) != {0}, f"synthetic: the ramp crosses levels {b['mip']['ramp']['levels']}")
    # on a map of 0 and 255 the card's own rounding ("halves") fits as well, so look among the best
    fb = next((m for m in b["filter"]["mag_bilinear"]["best_models"] if m[0].endswith("8 bits, (a(256-f)+bf+128)>>8")), ["not found", None])
    check(fb[0].startswith("half-texel offset") and fb[1] == [b["filter"]["mag_bilinear"]["fit_of"]] * 3,
          f"synthetic: bilinear by 86Box's rule found exactly ({fb[0]})")
    h = b["st"]["rows_odd"]["hits"]
    check(h["every increment (6c)"] == 4096 and h["span only"] < 4096 and h["none (86Box)"] < 4096,
          f"synthetic: rows_odd by the 6c rule tells the walks apart ({h})")
    for case, variant, rivals in (("lowbits_x2", "first-order masked at every step", ("once a row", "at load")),
                                  ("lowbits_y2", "first-order masked at load only", ("every step", "once a row")),
                                  ("lowbits_xy2", "first-order masked at load only", ("every step", "once a row")),
                                  ("lowbits_x2_rtl", "first-order masked at every step", ("once a row (",)),
                                  ("span_odd_rtl", "first-order masked once a row (fits run 20261216-152459)", ("none (86Box)",)),
                                  ("span_neg_odd", "first-order masked once a row, toward zero", ("once a row (",)),
                                  ("rows_neg_odd", "first-order masked once a row, toward zero", ("once a row (",))):
        h = b["st"][case]["hits"]
        worse = {n: h[n] for n in h if any(r in n for r in rivals)}
        check(h[variant] == 4096 and worse and all(v < 4096 for v in worse.values()),
              f"synthetic: {case} tells {variant!r} from {sorted(worse.items())}")
    if "-v" in sys.argv:
        print(rep.report(b, ("all",)))
    print(f"\n{failures} failure(s)")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
