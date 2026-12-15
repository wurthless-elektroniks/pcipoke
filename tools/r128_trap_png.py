#!/usr/bin/env python3
"""Pictures of a rage128_2d_trap.py run: one PNG per r128_trap_draw case and a
contact sheet, for the notes.

    tools/r128_trap_png.py RESULTS_DIR [--out DIR]

RESULTS_DIR is a pcipoke results directory holding results.jsonl and the
cases' files/r128_trap_draw_<case>_image.bin. Each picture shows the case's
register writes, the pixels the card drew (pixels equal to the case's fill
colour), the start positions as written (sub-pixel exact: lead edge red,
trail edge green, start Y dashed) and a pixel grid. It also prints, per case,
whether the card reading below reproduces the image and the registers read
afterwards.

The card reading (run 20261215-091255; see rage128/2d-engine.md, Trapezoids):
  - each edge starts at pixel (X_SUB - 8) >> 4, i.e. floor(x - 1/2); the
    integer registers write x + 1/2. Before the first row each edge steps
    while its error is >= 0 (> 0 with DP_CNTL BRES_SIGN), adding DEC.
  - rows: going down, those whose centre (row + 1/2) lies in [y, y + h);
    going up, in [y - h, y).
  - per row: draw from lead to trail inclusive (fill left to right) or trail
    to lead (right to left), nothing if crossed; then each edge adds INC and
    steps while its error is >= 0 (> 0 with BRES_SIGN), adding DEC.
  - afterwards DST_X/TRAIL_X hold the edges, DST_Y the next row, the errors
    in DST_BRES_ERR/TRAIL_BRES_ERR.

Needs Pillow.
"""
import argparse
import json
import os
import sys

try:
    from PIL import Image, ImageDraw, ImageFont
except ImportError:
    sys.exit("needs Pillow (pip install pillow)")

W, H, S = 128, 64, 8                    # surface pixels (rage128_2d_trap.py), scale
FILL, EMPTY, GRID = (59, 110, 181), (245, 245, 245), (205, 205, 205)
LEAD, TRAIL, YCOL = (214, 39, 40), (44, 160, 44), (140, 90, 190)
TITLES = {
    "rect-int": "Integer registers: vertical edges, ERR 0",
    "rect-sub": "_SUB registers, whole-pixel positions (.0)",
    "rect-sub-half": "_SUB registers, half-pixel positions (.5): same as the integer registers",
    "rect-sub-frac": "_SUB registers, odd fractions",
    "rect-r2l": "Lead on the right, edges going left, fill right to left",
    "rect-crossed": "Lead right of trail, fill left to right: nothing drawn",
    "rect-equal": "Lead = trail: one pixel per row",
    "rect-up": "Bottom to top (DP_CNTL bit 1 clear)",
    "no-start": "Everything but LEAD_BRES_LNTH: nothing drawn",
    "steep-x1": "Lead 1 px per 4 rows (ERR -16, INC 4, DEC -16)",
    "steep-x16": "The same edge with the terms x16: identical",
    "steep-dst-bres": "The same edge with the terms in DST_BRES_*: identical",
    "shallow-x1": "Lead 3 px per row (ERR -16, INC 48, DEC -16)",
    "shallow-x16": "The same edge with the terms x16: identical",
    "both-sloped": "Lead going left, trail going right at 45 degrees",
    "diag": "Lead at 45 degrees, error 0 every row, BRES_SIGN clear",
    "diag-sign": "The same with BRES_SIGN set: a zero error no longer steps",
    "two": "A triangle as two trapezoids: the second rewrites only the trail",
}


def flat(v):
    if isinstance(v, dict) and set(v) >= {"value", "hex"}:
        return v["value"]
    if isinstance(v, dict):
        return {k: flat(x) for k, x in v.items()}
    if isinstance(v, list):
        return [flat(x) for x in v]
    return v


def load(results):
    cases = {}
    for line in open(os.path.join(results, "results.jsonl")):
        r = json.loads(line)
        if r.get("test") != "r128_trap_draw":
            continue
        c = cases.setdefault(r["case"], {"after": []})
        what, value = r["what"], flat(r["value"])
        if what == "traps":
            c["traps"], c["colour"] = value, flat(r["colour"])
        elif what.startswith("trapezoid"):
            c["after"].append(value)
        elif what == "rows":
            c["rows"] = {}
            for y, s in value.items():
                a, _, b = s.partition("-")
                c["rows"][int(y)] = (int(a), int(b or a))
    return cases


def s20(v):
    v &= 0xFFFFF
    return v - (1 << 20) if v >> 19 else v


def card(traps):
    """The card reading: ({row: (first, last)}, [registers after each trapezoid])."""
    rows, ends, st = {}, [], {}
    for tr in traps:
        c = tr["cntl"] if tr["cntl"] is not None else st["cntl"]
        st["cntl"] = c
        sign = bool(c & 0x100)
        ldir, tdir = (1 if c & 1 else -1), (1 if c & 0x40 else -1)
        down, l2r = bool(c & 2), bool(c & 0x80)

        def walk(x, e, inc, dec, d):
            e += inc
            while (e > 0 or (e == 0 and not sign)) and dec < 0:
                x, e = x + d, e + dec
            return x, e

        if tr["setup"]:
            xs = tr["x"] if tr["sub"] else tr["x"] * 16 + 8
            st["ys"] = tr["y"] if tr["sub"] else tr["y"] * 16 + 8
            st["le"], st["li"], st["ld"] = (s20(v) for v in tr["lead"])
            st["lx"], st["le"] = walk((xs - 8) >> 4, st["le"], 0, st["ld"], ldir)
        txs = tr["trail_x"] if tr["sub"] else tr["trail_x"] * 16 + 8
        st["te"], st["ti"], st["td"] = (s20(v) for v in tr["trail"])
        st["tx"], st["te"] = walk((txs - 8) >> 4, st["te"], 0, st["td"], tdir)
        if not tr["start"]:
            ends.append(None)
            continue
        h, ys = (tr["rows"] if tr["sub"] else tr["rows"] * 16), st["ys"]
        if down:
            ylist = list(range((ys - 8 + 15) >> 4, (ys + h - 8 + 15) >> 4))
        else:
            ylist = list(range(((ys - 8 + 15) >> 4) - 1, ((ys - h - 8 + 15) >> 4) - 1, -1))
        for y in ylist:
            a, b = (st["lx"], st["tx"]) if l2r else (st["tx"], st["lx"])
            if a <= b:
                rows[y] = (a, b)
            st["lx"], st["le"] = walk(st["lx"], st["le"], st["li"], st["ld"], ldir)
            st["tx"], st["te"] = walk(st["tx"], st["te"], st["ti"], st["td"], tdir)
        if ylist:
            st["ys"] = (ylist[-1] + (1 if down else -1)) * 16 + 8
        ends.append(dict(DST_X=st["lx"] & 0x3FFF, DST_Y=st["ys"] >> 4, TRAIL_X=st["tx"] & 0x3FFF,
                         DST_BRES_ERR=st["le"] & 0xFFFFF, TRAIL_BRES_ERR=st["te"] & 0xFFFFF,
                         DST_BRES_LNTH=len(ylist)))
    return rows, ends


def describe(tr):
    def sx(v):
        return f"{v / 16:g}"
    lines = []
    c = tr["cntl"]
    if c is not None:
        lines.append(f"DP_CNTL {c:#x}: lead {'right' if c & 1 else 'left'}, trail {'right' if c & 0x40 else 'left'}, "
                     f"fill {'L to R' if c & 0x80 else 'R to L'}, {'down' if c & 2 else 'up'}"
                     + (", BRES_SIGN" if c & 0x100 else ""))
    pos = []
    if tr["setup"]:
        pos.append(f"DST_X_SUB {sx(tr['x'])}, DST_Y_SUB {sx(tr['y'])}" if tr["sub"]
                   else f"DST_Y_X ({tr['x']}, {tr['y']})")
    pos.append(f"TRAIL_X_SUB {sx(tr['trail_x'])}" if tr["sub"] else f"TRAIL_X {tr['trail_x']}")
    if tr["start"]:
        pos.append(f"LEAD_BRES_LNTH_SUB {sx(tr['rows'])}" if tr["sub"] else f"LEAD_BRES_LNTH {tr['rows']}")
    lines.append(", ".join(pos))
    terms = []
    if tr["setup"]:
        reg = "DST_BRES" if tr["lead_regs"] == "dst" else "LEAD_BRES"
        terms.append(f"{reg} ERR/INC/DEC {'/'.join(str(s20(v)) for v in tr['lead'])}")
    terms.append(f"TRAIL_BRES ERR/INC/DEC {'/'.join(str(s20(v)) for v in tr['trail'])}")
    lines.append(", ".join(terms))
    return lines


def font(size, bold=False):
    names = ["DejaVuSans-Bold.ttf", "Arial Bold.ttf"] if bold else ["DejaVuSans.ttf", "Arial.ttf"]
    for n in names:
        try:
            return ImageFont.truetype(n, size)
        except OSError:
            pass
    return ImageFont.load_default(size)


def render(results, name, c, path):
    img = open(os.path.join(results, "files", f"r128_trap_draw_{name}_image.bin"), "rb").read()
    col = (c["colour"] & 0xFFFFFFFF).to_bytes(4, "little")
    drawn = {(x, y) for y in range(H) for x in range(W) if img[(y * W + x) * 4:(y * W + x) * 4 + 4] == col}
    _, ends = card(c["traps"])
    marks, ys0 = [], None
    for k, tr in enumerate(c["traps"]):
        if tr["setup"]:
            ys0 = tr["y"] / 16 if tr["sub"] else tr["y"] + 0.5
            marks.append((LEAD, tr["x"] / 16 if tr["sub"] else tr["x"] + 0.5, ys0))
        ty = ys0 if tr["setup"] else ends[k - 1]["DST_Y"] + 0.5
        marks.append((TRAIL, tr["trail_x"] / 16 if tr["sub"] else tr["trail_x"] + 0.5, ty))
    xs = [x for x, _ in drawn] + [m[1] for m in marks]
    yl = [y for _, y in drawn] + [ys0]
    x0, x1 = max(0, int(min(xs)) - 3), min(W, int(max(xs)) + 4)
    y0, y1 = max(0, int(min(yl)) - 2), min(H, int(max(yl)) + 3)

    texts = []
    for i, tr in enumerate(c["traps"]):
        pre = f"#{i + 1}: " if len(c["traps"]) > 1 else ""
        texts += [pre + t for t in describe(tr)]
    f_title, f_text, f_small = font(14, True), font(12), font(10)
    LM, LH = 36, 17
    legend_y = 12 + LH * (len(texts) + 1) + 4
    TM = legend_y + 30
    w = max(LM + (x1 - x0) * S + 12, 680)
    h = TM + (y1 - y0) * S + 12
    im = Image.new("RGB", (w, h), (255, 255, 255))
    d = ImageDraw.Draw(im)
    d.text((8, 8), f"{name}: {TITLES.get(name, '')}", font=f_title, fill=(0, 0, 0))
    for i, t in enumerate(texts):
        d.text((8, 8 + LH * (i + 1) + 2), t, font=f_text, fill=(0, 0, 0))
    lx = 8
    for label, colr in (("drawn", FILL), ("lead start", LEAD), ("trail start", TRAIL), ("start Y", YCOL)):
        d.rectangle([lx, legend_y, lx + 9, legend_y + 9], fill=colr)
        d.text((lx + 13, legend_y - 2), label, font=f_small, fill=(0, 0, 0))
        lx += 100

    def X(px):
        return LM + (px - x0) * S

    def Y(py):
        return TM + (py - y0) * S

    for y in range(y0, y1):
        for x in range(x0, x1):
            d.rectangle([X(x), Y(y), X(x) + S - 1, Y(y) + S - 1], fill=FILL if (x, y) in drawn else EMPTY)
    for x in range(x0, x1 + 1):
        d.line([X(x), Y(y0), X(x), Y(y1)], fill=GRID)
    for y in range(y0, y1 + 1):
        d.line([X(x0), Y(y), X(x1), Y(y)], fill=GRID)
    for x in range(x0, x1):
        if x % 10 == 0:
            d.text((X(x) + 1, Y(y0) - 13), str(x), font=f_small, fill=(80, 80, 80))
    for y in range(y0, y1):
        if y % 4 == 0:
            d.text((4, Y(y) - 2), str(y), font=f_small, fill=(80, 80, 80))
    if ys0 is not None:
        for xx in range(X(x0), X(x1), 7):
            d.line([xx, round(Y(ys0)), min(xx + 4, X(x1)), round(Y(ys0))], fill=YCOL, width=1)
    for colr, mx, my in sorted(marks, key=lambda m: m[0] == LEAD):    # lead on top
        px, py = round(X(mx)), round(Y(my))
        top = py - (S + 2 if colr == LEAD else 2 * S + 4)
        d.line([px, top, px, py + S // 2], fill=colr, width=2)
        d.ellipse([px - 3, py - 3, px + 3, py + 3], fill=colr)
    im.save(path)
    return im


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("results")
    ap.add_argument("--out", default=None, help="output directory (default RESULTS/trap-png)")
    a = ap.parse_args()
    out = a.out or os.path.join(a.results, "trap-png")
    os.makedirs(out, exist_ok=True)
    cases = load(a.results)
    images = []
    for name, c in cases.items():
        rows, ends = card(c["traps"])
        bad = []
        for e, got in zip(ends, c["after"]):
            if e is None:
                continue
            for k, v in e.items():
                if got[k] != v:
                    bad.append(f"{k} {got[k]} (reading {v})")
        pix = "match" if rows == c.get("rows", {}) else "DIFFER"
        print(f"{name:16} pixels {pix:6}  registers {'match' if not bad else '; '.join(bad)}")
        images.append(render(a.results, name, c, os.path.join(out, f"{name}.png")))
    colw = max(i.width for i in images)
    pairs = [images[i:i + 2] for i in range(0, len(images), 2)]
    sheet = Image.new("RGB", (2 * colw + 30, sum(max(i.height for i in p) + 10 for p in pairs) + 10),
                      (255, 255, 255))
    y = 10
    for p in pairs:
        for k, i in enumerate(p):
            sheet.paste(i, (10 + k * (colw + 10), y))
        y += max(i.height for i in p) + 10
    sheet.save(os.path.join(out, "contact-sheet.png"))
    print(f"wrote {len(images)} pictures and contact-sheet.png to {out}")


if __name__ == "__main__":
    main()
