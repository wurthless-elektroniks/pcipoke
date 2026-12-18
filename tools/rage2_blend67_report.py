#!/usr/bin/env python3
"""Tables from a device-tests/rage2_blend67.py run.

    tools/rage2_blend67_report.py RESULTS_DIR --table BLEND_RUN [--json]

BLEND_RUN is a device-tests/rage2_blend.py run on the same card: its single-term cases give the blend
product T(x, f) (see tools/rage2_blend_report.py), and every ARGB8888 case here is checked against
out = min(255, T(s, Fsrc) + T(d, Fdst)) with factor codes 0..5 as documented and 6/7 under each rule:

  bitwise     6 = a OR other, 7 = 255 - (a AND other) on both sides (the RAGE II+DVD)
  src alias   source 6/7 = 4/5 (a, 255 - a), destination bitwise (the PCI RAGE IIC)
  both alias  6/7 = 4/5 on both sides
  dst alpha   6 = destination alpha, 7 = one minus it; the 3D engine writes alpha 0, so 0 and 255

"other" is the other side's colour channel, d the background read back (X in every channel), or the fog
colour (DP_FRGD_CLR) for fog cases. a is the alpha iterator's integer (17 a row), or for textured cases
under TEX_MAP_AEN the texel's alpha (0 or 255); both are tried. A textured case's s is read off its
texture's ONE/ZERO case (out = T(s, 255) = s).

  tex, fog, bits  per case, channel values each rule explains (of rows x 256 x 3)
  16bpp           per format, whether source 6/7 drew the same pixels as 4/5

--json prints the analysis as JSON.
"""
import argparse
import json
import os
import struct
import sys
import zlib

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
from rage2_fields_report import table  # noqa: E402
from rage2_dither_report import load  # noqa: E402
import rage2_blend_report as blend  # noqa: E402

RULES = ("bitwise", "src alias", "both alias", "dst alpha")
GROUPS = {"rage2_blend67_tex": "tex", "rage2_blend67_fog": "fog", "rage2_blend67_bits": "bits",
          "rage2_blend67_16bpp": "16bpp"}


def code_factor(rule, side, code, own, other, a):
    if code < 6:
        return blend.factor(blend.MEANINGS[code], own, other, a)
    inv = code == 7
    if rule == "dst alpha":
        return 255 if inv else 0
    if rule == "both alias" or (rule == "src alias" and side == "src"):
        return 255 - a if inv else a
    return 255 - (a & other) if inv else a | other


def product_table(blend_run):
    """T[(x, f)] from a rage2_blend.py run's single-term cases."""
    data = load(blend_run)
    full = {}
    for (test, case), recs in data.items():
        if test == "rage2_blend_full" and "setup" in recs:
            smp, _ = blend.samples(blend_run, test, case, recs["setup"]["value"])
            if smp:
                full[case] = {"samples": smp}
    t, conflicts = blend.product_table(full)
    return t, conflicts


def surface(results, test, case, name, bpp):
    path = os.path.join(results, "files", f"{test}_{case}_{name}.zlib")
    if not os.path.exists(path):
        return None
    data = zlib.decompress(open(path, "rb").read())
    return struct.unpack(f"<{len(data) // bpp}{'I' if bpp == 4 else 'H'}", data)


def predict(t, rule, s, d, a, sc, dc):
    fs = code_factor(rule, "src", sc, s, d, a)
    fd = code_factor(rule, "dst", dc, d, s, a)
    if (s, fs) not in t or (d, fd) not in t:
        return None
    return min(255, t[(s, fs)] + t[(d, fd)])


def analyse(results, blend_run):
    t, conflicts = product_table(blend_run)
    data = load(results)
    setups = {(GROUPS[test], case): recs["setup"]["value"] for (test, case), recs in data.items()
              if test in GROUPS and "setup" in recs}
    out = {"table_entries": len(t), "table_conflicts": conflicts, "fits": {}, "16bpp": {}, "missing": [],
           "texel_colour": {}}
    test_of = {g: k for k, g in GROUPS.items()}

    def pix(group, case, name):
        s = setups[(group, case)]
        return surface(results, test_of[group], case, name, s["bpp"])

    # textured source colours from the ONE/ZERO cases
    for (group, case), s in setups.items():
        if group == "tex" and case.endswith("_s1_d0"):
            bl = pix(group, case, "blended")
            if bl:
                c = bl[0]
                out["texel_colour"][case.split("_")[0]] = [(c >> 16) & 255, (c >> 8) & 255, c & 255]

    for (group, case), s in sorted(setups.items()):
        if group == "16bpp":
            continue
        bg, bl = pix(group, case, "background"), pix(group, case, "blended")
        if bg is None or bl is None:
            out["missing"].append(f"{group}:{case}")
            continue
        cntl = s["scale_3d_cntl"]
        fog, sc, dc = (cntl >> 11) & 3, (cntl >> 16) & 7, (cntl >> 19) & 7
        src = s["source"]
        alphas = {"iterator": None}
        if s.get("texel") is not None:
            tex = case.split("_")[0]
            if tex not in out["texel_colour"]:
                out["missing"].append(f"{group}:{case} (no ONE/ZERO case for {tex})")
                continue
            src = out["texel_colour"][tex]
            alphas["texel"] = 255 if s["texel"] & 0x8000 else 0
        res = {}
        for a_name, a_fixed in alphas.items():
            for rule in RULES:
                ok = 0
                for y in range(s["rows"]):
                    a = a_fixed if a_fixed is not None else min(255, (y * s["alpha_y_inc"]) >> 16)
                    for x in range(s["pitch"]):
                        b, p = bg[y * s["pitch"] + x], bl[y * s["pitch"] + x]
                        for ch, sh in enumerate((16, 8, 0)):
                            d = (s["fog_colour"] >> sh) & 255 if fog == 2 else (b >> sh) & 255
                            ok += predict(t, rule, src[ch], d, a, sc, dc) == (p >> sh) & 255
                res[f"{rule} ({a_name} a)" if len(alphas) > 1 else rule] = ok
        out["fits"][f"{group}:{case}"] = dict(of=s["rows"] * s["pitch"] * 3, fog=fog, src=sc, dst=dc, **res)

    for fmt in ("1555", "565"):
        row = {}
        for a, b in ((6, 4), (7, 5), (6, 7), (4, 5)):
            ca, cb = f"{fmt}_s{a}_d0", f"{fmt}_s{b}_d0"
            if ("16bpp", ca) not in setups or ("16bpp", cb) not in setups:
                continue
            pa, pb = pix("16bpp", ca, "blended"), pix("16bpp", cb, "blended")
            if pa is None or pb is None:
                continue
            row[f"s{a} vs s{b}"] = sum(x != y for x, y in zip(pa, pb))
        if row:
            out["16bpp"][fmt] = row
    return out


def report(a):
    lines = [f"Blend product T: {a['table_entries']} entries, {a['table_conflicts']} conflicting.", ""]
    if a["texel_colour"]:
        lines.append("Texel colours as drawn (ONE/ZERO): " + ", ".join(
            f"{k} ({', '.join(f'0x{v:02X}' for v in c)})" for k, c in sorted(a["texel_colour"].items())))
        lines.append("")
    for group in ("tex", "fog", "bits"):
        rows = [(k.split(":", 1)[1], v) for k, v in a["fits"].items() if k.startswith(group + ":")]
        if not rows:
            continue
        cols = [c for c in rows[0][1] if c not in ("of", "fog", "src", "dst")]
        lines.append(f"## {group}: channel values explained")
        lines.append("")
        body = []
        for case, v in rows:
            full = [c for c in cols if v[c] == v["of"]]
            body.append([case, v["of"]] + [v[c] for c in cols] + [", ".join(full) or "-"])
        lines.append(table(["case", "of"] + cols + ["exact"], body))
        lines.append("")
    if a["16bpp"]:
        lines.append("## 16bpp: pixels that differ between two cases (source code against source code, over ZERO)")
        lines.append("")
        cols = sorted({c for r in a["16bpp"].values() for c in r})
        lines.append(table(["format"] + cols, [[f] + [r.get(c, "-") for c in cols] for f, r in a["16bpp"].items()]))
        lines.append("")
    if a["missing"]:
        lines.append("Missing: " + ", ".join(a["missing"]))
    return "\n".join(lines)


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("results")
    ap.add_argument("--table", required=True, metavar="BLEND_RUN")
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args()
    a = analyse(args.results, args.table)
    if args.json:
        json.dump(a, sys.stdout, indent=1)
        print()
    else:
        print(report(a))


if __name__ == "__main__":
    main()
