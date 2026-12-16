#!/usr/bin/env python3
"""Tables from a device-tests/rage2_alpha.py run.

    tools/rage2_alpha_report.py RESULTS_DIR [--rows CASE ...] [--json]

  summary   per case: whether the background read back as filled, how many pixels the rows changed, and
            of the 512 pixels how many have the alpha field 0, the background's alpha, and 86Box's alpha
            (see below); how many have the source colour or kept the background's colour; and whether
            anything changed past the surface's 16-bit size (an ARGB4444 write that is really wider)
  rows      (--rows CASE, or every case with --rows all) each row's alpha field per pixel, one digit or
            two per pixel, and the pixels as runs of raw values

86Box's alpha (vid_ati_mach64_3d.c at ed0ff7fb6): the iterator's integer clamped to 0..255; with texturing
TEX_MAP_AEN takes the texel's (0 or 255), TEX_AMASK_AEN drops a pixel whose texel alpha bit is 0
(TEX_AMASK_MODE: makes it 255 where 1); blending (ALPHA_FOG 1) mixes it with the destination's like a colour
channel, factors 6 and 7 counting as one; packed as bit 15 = alpha >= 128 (ARGB1555), the byte (ARGB8888) or
the top nibble (ARGB4444). Fog has no model here.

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

TEX_MAP_AEN, TEX_AMASK_AEN, TEX_AMASK_MODE = 1 << 30, 1 << 28, 1 << 29


def raw(results, test, case, name):
    path = os.path.join(results, "files", f"{test}_{case}_{name}.zlib")
    if not os.path.exists(path):
        return None
    return zlib.decompress(open(path, "rb").read())


def pixels(data, bpp, count):
    n = min(count, len(data) // bpp)
    return list(struct.unpack(f"<{n}{'H' if bpp == 2 else 'I'}", data[:n * bpp]))


def alpha_field(fmt, p):
    return {"1555": p >> 15, "8888": p >> 24, "4444": p >> 12}[fmt]


def alpha8(fmt, p):
    return {"1555": 255 * (p >> 15), "8888": p >> 24, "4444": 17 * (p >> 12)}[fmt]


def pack_alpha(fmt, a):
    return {"1555": int(a >= 128), "8888": a, "4444": a >> 4}[fmt]


def colour_bits(fmt, p):
    return p & {"1555": 0x7FFF, "8888": 0xFFFFFF, "4444": 0xFFF}[fmt]


def src_colour(fmt, c):
    r, g, b = c
    if fmt == "1555":
        return ((r >> 3) << 10) | ((g >> 3) << 5) | (b >> 3)
    if fmt == "8888":
        return (r << 16) | (g << 8) | b
    return ((r >> 4) << 8) | ((g >> 4) << 4) | (b >> 4)


def iterator(a_start, a_inc, x):
    v = (a_start + x * a_inc) >> 16
    return max(0, min(255, v))


def factor(code, sa, da, source):
    other = da if source else sa
    return {0: 0, 1: 255, 2: other, 3: 255 - other, 4: sa, 5: 255 - sa}.get(code, 255)


def model_86box(s, fmt, x, row, dst):
    """86Box's packed alpha field for one pixel, or None (fog), or 'drop' (the pixel isn't written)."""
    cntl = s["scale_3d_cntl"]
    a = iterator(row[1], row[2], x)
    if s.get("texel") is not None and (cntl >> 6) & 3 == 2 and cntl & TEX_MAP_AEN:
        ta = 255 if s["texel"] & 0x8000 else 0
        if cntl & TEX_AMASK_AEN:
            if not cntl & TEX_AMASK_MODE:
                if not ta & 1:
                    return "drop"
            elif ta & 1:
                a = 255
        else:
            a = ta
    fog = (cntl >> 11) & 3
    if fog == 2:
        return None
    if fog == 1:
        da = alpha8(fmt, dst)
        src, dsc = (cntl >> 16) & 7, (cntl >> 19) & 7
        a = max(0, min(255, (a * factor(src, a, da, True) + da * factor(dsc, a, da, False) + 127) // 255))
    return pack_alpha(fmt, a)


def analyse_case(results, test, case, recs):
    s = recs["setup"]["value"]
    fmt, bpp, pitch, nrows = s["format"], s["bpp"], s["pitch"], s["rows"]
    n = pitch * nrows
    bgd, drd = raw(results, test, case, "background"), raw(results, test, case, "drawn")
    out = {"format": fmt, "scale_3d_cntl": s["scale_3d_cntl"], "background": s["background"], "texel": s.get("texel")}
    stuck = [w for w in ("prepared", "done") if w in recs and recs[w].get("stuck") is not None]
    if stuck:
        out["stuck"] = stuck
    if bgd is None:
        return out
    bg = pixels(bgd, bpp, n)
    out["background_ok"] = sum(p == s["background"] for p in bg)
    if drd is None:
        return out
    dr = pixels(drd, bpp, n)
    out["beyond_changed"] = sum(a != b for a, b in zip(bgd[n * bpp:], drd[n * bpp:]))
    rows = s["alpha_rows"]
    counts = dict(changed=0, alpha_zero=0, alpha_kept=0, alpha_86box=0, model_pixels=0, colour_src=0, colour_bg=0)
    src = src_colour(fmt, s["colour"])
    per_row = []
    for y in range(nrows):
        line, row = dr[y * pitch:(y + 1) * pitch], rows[y] if y < len(rows) else ["-", 0, 0]
        for x, p in enumerate(line):
            b = bg[y * pitch + x]
            counts["changed"] += p != b
            af = alpha_field(fmt, p)
            counts["alpha_zero"] += af == 0
            counts["alpha_kept"] += af == alpha_field(fmt, b)
            m = model_86box(s, fmt, x, row, b)
            if m == "drop":
                m = alpha_field(fmt, b)
            if m is not None:
                counts["model_pixels"] += 1
                counts["alpha_86box"] += af == m
            counts["colour_src"] += colour_bits(fmt, p) == src
            counts["colour_bg"] += colour_bits(fmt, p) == colour_bits(fmt, b)
        width = 2 if fmt == "8888" else 1
        alphas = "".join(f"{alpha_field(fmt, p):0{width}x}" for p in line)
        runs, start = [], 0
        for x in range(1, pitch + 1):
            if x == pitch or line[x] != line[start]:
                runs.append([start, x - start, line[start]])
                start = x
        per_row.append({"label": row[0], "alpha": alphas, "runs": runs})
    out.update(counts, rows=per_row, pixels=n)
    return out


def analyse(results):
    data = load(results)
    out = {}
    for (test, case), recs in sorted(data.items(), key=lambda kv: (kv[0][0], str(kv[0][1]))):
        if test in ("rage2_alpha_dst", "rage2_alpha_tex") and "setup" in recs:
            out[f"{test.split('_')[-1]}:{case}"] = analyse_case(results, test, case, recs)
    return out


def report(a, rows=()):
    out = ["## Alpha written by the 3D engine (512 pixels a case)\n"]
    body = []
    for key, d in a.items():
        if "changed" not in d:
            body.append([key, d.get("stuck") and "STUCK " + ",".join(d["stuck"]) or "no data"] + [""] * 8)
            continue
        hexw = 8 if d["format"] == "8888" else 4
        body.append([key, f"0x{d['background']:0{hexw}x}", f"{d['background_ok']}", f"{d['changed']}",
                     f"{d['alpha_zero']}", f"{d['alpha_kept']}",
                     f"{d['alpha_86box']} / {d['model_pixels']}" if d["model_pixels"] else "-",
                     f"{d['colour_src']}", f"{d['colour_bg']}", f"{d['beyond_changed']}"])
    out.append(table(["case", "background", "bg ok", "changed", "alpha 0", "alpha kept", "86Box alpha",
                      "colour src", "colour kept", "bytes past"], body))
    for key, d in a.items():
        if "rows" not in d or not (rows == ("all",) or key in rows or key.split(":", 1)[1] in rows):
            continue
        hexw = 8 if d["format"] == "8888" else 4
        out.append(f"\n### {key} (SCALE_3D_CNTL 0x{d['scale_3d_cntl']:08x}, background 0x{d['background']:0{hexw}x}"
                   + (f", texel 0x{d['texel']:04x}" if d.get("texel") is not None else "") + ")")
        for r in d["rows"]:
            out.append(f"  {r['label']:10s} alpha {r['alpha']}")
            runs = " ".join(f"{x0}+{n}:{v:0{hexw}x}" for x0, n, v in r["runs"][:10])
            out.append(f"  {'':10s} px    {runs}{' ...' if len(r['runs']) > 10 else ''}")
    return "\n".join(out)


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("results")
    ap.add_argument("--rows", nargs="*", default=())
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args()
    a = analyse(args.results)
    if args.json:
        json.dump(a, sys.stdout, indent=1)
        print()
    else:
        print(report(a, tuple(args.rows)))


if __name__ == "__main__":
    main()
