#!/usr/bin/env python3
"""Tables from a device-tests/rage2_dither.py run.

    tools/rage2_dither_report.py RESULTS_DIR [--json]

  ordered   per format and channel: the rank (0..15) that best explains each 4 x 8 cell over v = 0..255,
            how many of the 256 values it explains, and the whole table's fit against the Rage Pro's
            table with the Rage Pro arithmetic (5-bit q = min(31, (M(v) + rank) >> 4), M = 2v - (v >> 4) +
            (v >> 7), ARGB1555 green less 1 where v bit 3 is set and bit 6 clear; 6-bit green q = min(63,
            (4v - (v >> 4) + (v >> 6) + rank) >> 4), 86Box's RGB565 rule)
  diffuse   per case, row and channel: each pixel's level minus the truncated level, as '.', '+', '-'
            (or the digit); the repeat case's three draws side by side
  blend     per case: how many background pixels the blend left unchanged, and at which levels the rest
            changed
  models    channel values explained by: diffusion as the ordered rule with the rank replaced by a
            per-channel carry of M's low 4 bits, 0 at each span's lead, run in the fill direction (the card
            never restarts it: these spans, multiples of 16 pixels wide, can't tell; see
            rage2_dither_carry.py); blending
            as the destination expanded by bit replication (or a plain shift, for comparison), then
            quantized by the case's dither mode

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
from rage2_fields_report import plain, table  # noqa: E402

RAGE_PRO = [[15, 7, 13, 5], [3, 11, 1, 9], [12, 4, 14, 6], [0, 8, 2, 10],
            [13, 5, 15, 7], [1, 9, 3, 11], [14, 6, 12, 4], [2, 10, 0, 8]]


def load(results):
    out = {}
    with open(os.path.join(results, "results.jsonl")) as f:
        for line in f:
            r = json.loads(line)
            out.setdefault((r["test"], r.get("case")), {})[r["what"]] = {k: plain(v) for k, v in r.items()}
    return out


def pixels(results, test, case, name):
    path = os.path.join(results, "files", f"{test}_{case}_{name}.zlib")
    if not os.path.exists(path):
        return None
    data = zlib.decompress(open(path, "rb").read())
    return struct.unpack(f"<{len(data) // 2}H", data)


def channels(p, fmt):
    if fmt == "555":
        return ((p >> 10) & 31, (p >> 5) & 31, p & 31)
    return (p >> 11, (p >> 5) & 63, p & 31)


def m5(v):
    return 2 * v - (v >> 4) + (v >> 7)


def q_model(v, rank, bits, green555=False):
    if bits == 6:
        return min(63, (4 * v - (v >> 4) + (v >> 6) + rank) >> 4)
    m = m5(v) - (((v >> 3) & ~(v >> 6) & 1) if green555 else 0)
    return min(31, (m + rank) >> 4)


def m_full(v, bits, green555=False):
    """The value the quantizer divides by 16: M(v) for 5 bits (with the ARGB1555 green adjustment), the
    6-bit form for RGB565 green."""
    if bits == 6:
        return 4 * v - (v >> 4) + (v >> 6)
    return m5(v) - (((v >> 3) & ~(v >> 6) & 1) if green555 else 0)


def diffuse_span(vals, bits, green555=False):
    """Levels for the 8-bit values vals, in drawing order from the span's lead: carry the low 4 bits."""
    acc, out, top = 0, [], (1 << bits) - 1
    for v in vals:
        s = m_full(v, bits, green555) + acc
        out.append(min(top, s >> 4))
        acc = s & 15
    return out


def _bits(fmt, ch):
    return 6 if (fmt == "565" and ch == 1) else 5


def diffuse_model(results, data):
    hit = tot = 0
    misses = []
    for (test, case), recs in data.items():
        if test != "rage2_dither_diffuse" or "setup" not in recs:
            continue
        s = recs["setup"]["value"]
        fmt, pitch = s["format"], s["pitch"]
        for n in ["surface"] + (["second", "third"] if case == "repeat_44" else []):
            px = pixels(results, test, case, n)
            if px is None:
                continue
            for sp in s["spans"]:
                xs = list(range(sp["x0"], sp["x1"]))
                order = xs[::-1] if sp.get("rtl") else xs
                x_inc = sp.get("x_inc", [0, 0, 0])
                for y in range(sp["y"], sp["y"] + sp["rows"]):
                    if (y + 1) * pitch > len(px):
                        continue
                    for ch in range(3):
                        vals = [((sp["rgb"][ch] << 16) + i * x_inc[ch]) >> 16 for i in range(len(order))]
                        pred = diffuse_span(vals, _bits(fmt, ch), fmt == "555" and ch == 1)
                        for i, x in enumerate(order):
                            got = channels(px[y * pitch + x], fmt)[ch]
                            tot += 1
                            if got == pred[i]:
                                hit += 1
                            elif len(misses) < 8:
                                misses.append([case, n, y, x, "RGB"[ch], got, pred[i]])
    return {"explained": hit, "of": tot, "misses": misses}


def _expand(level, bits, how):
    if how == "replicate":
        return (level << (8 - bits)) | (level >> (2 * bits - 8))
    return level << (8 - bits)


def blend_model(results, data):
    out = {}
    for how in ("replicate", "shift"):
        hit = tot = 0
        for (test, case), recs in data.items():
            if test != "rage2_dither_blend" or "setup" not in recs:
                continue
            s = recs["setup"]["value"]
            fmt, mode, pitch = s["format"], s["mode"], s["pitch"]
            bg, bl = (pixels(results, test, case, n) for n in ("background", "blended"))
            if bg is None or bl is None:
                continue
            width = 4 * s["levels"]
            for y in range(s["rows"]):
                for ch in range(3):
                    bits, g = _bits(fmt, ch), fmt == "555" and ch == 1
                    vals = [_expand(channels(bg[y * pitch + x], fmt)[ch], bits, how) for x in range(width)]
                    if mode == "ordered":
                        pred = [q_model(v, RAGE_PRO[y % 8][x % 4], bits, g) for x, v in enumerate(vals)]
                    elif mode == "diffuse":
                        pred = diffuse_span(vals, bits, g)
                    else:
                        pred = [v >> (8 - bits) for v in vals]
                    for x in range(width):
                        tot += 1
                        hit += channels(bl[y * pitch + x], fmt)[ch] == pred[x]
        out[how] = {"explained": hit, "of": tot}
    return out


def ordered(results, data):
    out = {}
    for fmt in ("555", "565"):
        px = pixels(results, "rage2_dither_ordered", fmt, "surface")
        if px is None:
            continue
        res = {}
        for ch, name in enumerate(("red", "green", "blue")):
            bits = 6 if (fmt == "565" and ch == 1) else 5
            g555 = fmt == "555" and ch == 1
            cells, rp_ok = [], 0
            for cy in range(8):
                row = []
                for cx in range(4):
                    qs = [channels(px[(8 * (v // 64) + cy) * 256 + 4 * (v % 64) + cx], fmt)[ch] for v in range(256)]
                    best = max(range(16), key=lambda r: sum(q_model(v, r, bits, g555) == q for v, q in enumerate(qs)))
                    hits = sum(q_model(v, best, bits, g555) == q for v, q in enumerate(qs))
                    rp_ok += sum(q_model(v, RAGE_PRO[cy][cx], bits, g555) == q for v, q in enumerate(qs))
                    row.append([best, hits])
                cells.append(row)
            res[name] = {"cells": cells, "rage_pro_fit": rp_ok / (256 * 32),
                         "table_is_rage_pro": all(cells[y][x][0] == RAGE_PRO[y][x] for y in range(8) for x in range(4))}
        out[fmt] = res
    return out


def diffuse(results, data):
    out = {}
    for (test, case), recs in sorted(data.items(), key=lambda kv: str(kv[0])):
        if test != "rage2_dither_diffuse" or "setup" not in recs:
            continue
        s = recs["setup"]["value"]
        fmt, pitch = s["format"], s["pitch"]
        names = ["surface"] + (["second", "third"] if case == "repeat_44" else [])
        draws = {n: pixels(results, test, case, n) for n in names}
        rows = {}
        for sp in s["spans"]:
            for y in range(sp["y"], sp["y"] + sp["rows"]):
                for n, px in draws.items():
                    if px is None or (y + 1) * pitch > len(px):
                        continue
                    strings = []
                    for ch in range(3):
                        bits = 6 if (fmt == "565" and ch == 1) else 5
                        chars = []
                        for x in range(sp["x0"], sp["x1"]):
                            v = (sp["rgb"][ch] << 16) + (x - sp["x0"]) * sp.get("x_inc", [0, 0, 0])[ch]
                            trunc = (v >> 16) >> (8 - bits)
                            d = channels(px[y * pitch + x], fmt)[ch] - trunc
                            chars.append({0: ".", 1: "+", -1: "-"}.get(d, str(d)[-1]))
                        strings.append("".join(chars))
                    rows[f"{n} y{y} x{sp['x0']}"] = strings
        out[case] = {"dither_init": s.get("dither_init"), "format": fmt, "rows": rows}
    return out


def blend(results, data):
    out = {}
    for (test, case), recs in sorted(data.items(), key=lambda kv: str(kv[0])):
        if test != "rage2_dither_blend" or "setup" not in recs:
            continue
        s = recs["setup"]["value"]
        bg, bl = (pixels(results, test, case, n) for n in ("background", "blended"))
        if bg is None or bl is None:
            continue
        pitch, rows = s["pitch"], s["rows"]
        changed_levels = {}
        same = 0
        for y in range(rows):
            for x in range(4 * s["levels"]):
                a, b = bg[y * pitch + x], bl[y * pitch + x]
                if a == b:
                    same += 1
                else:
                    ca, cb = channels(a, s["format"]), channels(b, s["format"])
                    changed_levels.setdefault(x // 4, []).append([cb[i] - ca[i] for i in range(3)])
        total = rows * 4 * s["levels"]
        out[case] = {"unchanged": same, "of": total,
                     "changed_levels": {L: len(v) for L, v in sorted(changed_levels.items())},
                     "changes_seen": sorted({tuple(d) for v in changed_levels.values() for d in v})[:12]}
    return out


def analyse(results):
    data = load(results)
    return {"ordered": ordered(results, data), "diffuse": diffuse(results, data), "blend": blend(results, data),
            "models": {"diffuse": diffuse_model(results, data), "blend": blend_model(results, data)}}


def report(a):
    out = []
    for fmt, res in a["ordered"].items():
        out.append(f"## Ordered, {fmt}: best rank per cell (values of 256 it explains)\n")
        for name, r in res.items():
            out.append(f"{name}: Rage Pro table + arithmetic explains {100 * r['rage_pro_fit']:.2f}% "
                       f"(the best ranks {'are' if r['table_is_rage_pro'] else 'are NOT'} the Rage Pro table)")
            out.append(table(["Y mod 8"] + [f"X {x}" for x in range(4)],
                             [[str(y)] + [f"{c[0]:2d} ({c[1]})" for c in r["cells"][y]] for y in range(8)]))
            out.append("")
    if a["diffuse"]:
        out.append("## Error diffusion: level minus truncation per pixel ('.' 0, '+' 1, '-' -1), R / G / B\n")
        for case, d in a["diffuse"].items():
            out.append(f"### {case} ({d['format']}, DITHER_INIT {'set' if d['dither_init'] else 'clear'})")
            for key, (r, g, b) in d["rows"].items():
                out.append(f"  {key:16s} R {r}")
                out.append(f"  {'':16s} G {g}")
                out.append(f"  {'':16s} B {b}")
            out.append("")
    if a["blend"]:
        out.append("## Blending over an equal destination\n")
        out.append(table(["case", "unchanged", "levels changed (pixels)", "changes seen (dR, dG, dB)"],
                         [[c, f"{d['unchanged']} / {d['of']}",
                           " ".join(f"{L}:{n}" for L, n in d["changed_levels"].items()) or "-",
                           " ".join(str(tuple(x)) for x in d["changes_seen"])] for c, d in a["blend"].items()]))
    m = a["models"]
    out.append("\n## Models (channel values explained)\n")
    rows = [["diffusion: carry of M's low 4 bits from each span's lead",
             f"{m['diffuse']['explained']} / {m['diffuse']['of']}"]]
    for how, r in m["blend"].items():
        rows.append([f"blend: destination expanded by {how}, then dithered", f"{r['explained']} / {r['of']}"])
    out.append(table(["model", "explained"], rows))
    for miss in m["diffuse"]["misses"]:
        out.append(f"  diffusion miss: {miss[0]} {miss[1]} y{miss[2]} x{miss[3]} {miss[4]}: got {miss[5]}, "
                   f"model {miss[6]}")
    return "\n".join(out)


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("results")
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args()
    a = analyse(args.results)
    if args.json:
        json.dump(a, sys.stdout, indent=1, default=str)
        print()
    else:
        print(report(a))


if __name__ == "__main__":
    main()
