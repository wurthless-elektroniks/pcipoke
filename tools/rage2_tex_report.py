#!/usr/bin/env python3
"""Tables from a device-tests/rage2_tex.py run.

    tools/rage2_tex_report.py RESULTS_DIR [--rows CASE ...] [--json]

Every pixel of the ARGB8888 surface is decoded back to what it read (the texels encode their own
coordinates; see the suite's docstring).

  palette  per case: pixels showing the palette entry of their texel (16v + u), pixels showing another
           entry (most common ones listed), and other colours
  addr     per case: pixels whose texel (u, v) equals the model u = (S >> (26 - size)) & (width - 1),
           v = (T >> (26 - size)) & (height - 1), size = log2 of the larger side, with S = START (bits
           25:5 kept) + k XINC_START + k (k - 1) / 2 X_INC2 + row Y_INC (and T alike), every increment
           without its low 5 bits (run 20261216-143152), against variants: the increments in full
           (86Box), START with all its bits, and the quadratic as k (k + 1) / 2
  mip      per case: the levels drawn (pixels per level), 86Box's level (the largest of the four S/T
           steps against one level-0 texel: floor of log2, the next level from 106/256 of the way), a
           9/8 rule (level L from 1.125 x 2^(L-1) texels), and whether each pixel's (u, v) is its
           level's texel at S/T
  dac      rage2_tex_dac: per case, pixels whose colour is their texel's entry (16v + u) in each candidate
           table: the entries loaded (8 bits; or kept to 6 bits, as a 6-bit DAC stores them, widened by a
           shift or by repeating the top bits) and the screen palette read before the case (likewise)
  macpal   rage2_tex_macpal: as dac, plus where the palette loaded through TEX_PALETTE went: how many
           DAC palette entries after the load equal the loaded entries (8 bits, or their top 6 bits, as a
           read with the DAC in 6-bit mode returns them) or are as before
  cl8      rage2_tex_cl8: per case, the palette entries drawn (pixels per entry); for the marked cases the
           TEX_k_OFF each entry names (16k + 3); for the gradient cases, pixels showing their texel's entry
  filter   rage2_tex_filter (part 2): red reads the U weight, green the V weight, blue their product.
           Per case: the bilinear models that explain each channel (offset 0 or half a texel, 4 to 8
           fraction bits (2 to 8), lerp with products cut to half units, (a(256 - f) + b f + 128) >> 8 [86Box], ...), red and
           green along row 0 / column 0 as runs, where filtering stops (mag_to_min), and where the alpha
           mask kills (the 0x00FF00FF background shows)
  mipblend rage2_tex_mipblend: along row 0, the step (level-0 texels), red (255: an even level, 0: odd)
           and green (4 x level, widened), at every change
  st       rage2_tex_st (6d): pixels whose texel (point) or colour (bilinear, by the measured 3-bit rule)
           matches an S/T walk in which the low 5 bits are dropped from: every increment (6c), the span's
           only (XINC_START, X_INC2), the rows' only (Y_INC, Y_INC2, XY_INC2), none (86Box), or the start
           too when the second trapezoid picks the accumulators up, or the accumulators every row
  lod      rage2_tex_lod: per case the levels along row 0 (and down column 0 for ramp_1_rows); for the
           ramps, where each level starts and the step there as the step into the pixel and out of it,
           in level-0 texels and divided by 2^(L-1); for the pairs, the level each combination of the
           steps (largest, longer of the X and Y vectors, sum) would give by the 9/8 rule
"""
import argparse
import json
import math
import os
import re
import struct
import sys
import zlib
from collections import Counter

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
from rage2_fields_report import table  # noqa: E402
from rage2_dither_report import load  # noqa: E402

PAL = [(i << 16) | ((255 - i) << 8) | (i ^ 0x5A) for i in range(256)]
PAL_INDEX = {c: i for i, c in enumerate(PAL)}


def s32(v):
    v &= 0xFFFFFFFF
    return v - (1 << 32) if v & 0x80000000 else v


def surface(results, test, case):
    path = os.path.join(results, "files", re.sub(r"[^A-Za-z0-9._-]", "_", f"{test}_{case}_surface.zlib"))
    if not os.path.exists(path):
        return None
    data = zlib.decompress(open(path, "rb").read())
    return struct.unpack(f"<{len(data) // 4}I", data)


def coord(st, axis, k, row, start_mask=0x03FFFFE0, quad_plus=False, inc_mask=~31):
    a = axis
    start = st[f"{a}_START"] & start_mask
    xinc, x2 = s32(st[f"{a}_XINC_START"]) & inc_mask, s32(st[f"{a}_X_INC2"]) & inc_mask
    yinc = s32(st[f"{a}_Y_INC"]) & inc_mask
    tri = k * (k + 1) // 2 if quad_plus else k * (k - 1) // 2
    return start + k * xinc + tri * x2 + row * yinc


def palette(results, case, s):
    px = surface(results, "rage2_tex_palette", case)
    if px is None:
        return None
    pitch, rows = s["pitch"], s["rows"]
    own = other = colours = 0
    others, odd = Counter(), Counter()
    for y in range(rows):
        for x in range(pitch):
            c = px[y * pitch + x] & 0xFFFFFF
            idx = 16 * (y // 4) + x // 4
            if c == PAL[idx]:
                own += 1
            elif c in PAL_INDEX:
                other += 1
                others[PAL_INDEX[c] - idx] += 1
            else:
                colours += 1
                odd[c] += 1
    return {"own": own, "other_entry": other, "entry_offsets": others.most_common(4), "other_colour": colours,
            "colours": [f"{c:06x}:{n}" for c, n in odd.most_common(4)], "of": pitch * rows}


def _widen6(v, how):
    v &= 0x3F
    return v << 2 if how == "shift" else (v << 2) | (v >> 4)


def dac(results, case, s, before, test="rage2_tex_dac"):
    px = surface(results, test, case)
    if px is None:
        return None
    cands = {"loaded, 8 bits": PAL}
    for how in ("shift", "repeat"):
        cands[f"loaded, 6 bits ({how})"] = [(_widen6(c >> 16, how) << 16) | (_widen6(c >> 8, how) << 8) | _widen6(c, how)
                                             for c in PAL]
    if before:
        scr = before["palette"]
        cands["screen palette as read"] = [(scr[3 * i] << 16) | (scr[3 * i + 1] << 8) | scr[3 * i + 2] for i in range(256)]
        for how in ("shift", "repeat"):
            cands[f"screen palette, 6 bits ({how})"] = [(_widen6(scr[3 * i], how) << 16) | (_widen6(scr[3 * i + 1], how) << 8)
                                                        | _widen6(scr[3 * i + 2], how) for i in range(256)]
    hits, colours = Counter(), Counter()
    for y in range(s["rows"]):
        for x in range(s["pitch"]):
            c = px[y * s["pitch"] + x] & 0xFFFFFF
            idx = 16 * (y // 4) + x // 4
            colours[c] += 1
            for name, tab in cands.items():
                hits[name] += c == tab[idx]
    return {"of": s["pitch"] * s["rows"], "hits": {k: hits[k] for k in cands}, "distinct": len(colours),
            "commonest": [f"{c:06x}:{n}" for c, n in colours.most_common(3)],
            "dac_cntl_before": before["DAC_CNTL"] if before else None}


def cl8(results, case, s):
    px = surface(results, "rage2_tex_cl8", case)
    if px is None:
        return None
    entries, own = Counter(), 0
    for y in range(s["rows"]):
        for x in range(s["pitch"]):
            c = px[y * s["pitch"] + x] & 0xFFFFFF
            i = PAL_INDEX.get(c)
            entries[i if i is not None else f"{c:06x}"] += 1
            own += i == ((16 * (y // 4) + x // 4) & 0xFF)
    named = {e: (f"TEX_{(e - 3) // 16}_OFF" if isinstance(e, int) and e % 16 == 3 and e < 176 else "-")
             for e in entries}
    return {"of": s["pitch"] * s["rows"], "entries": [[str(e), n, named[e]] for e, n in entries.most_common(6)],
            "distinct": len(entries), "own": own}


def addr(results, case, s):
    px = surface(results, "rage2_tex_addr", case)
    if px is None:
        return None
    tsp = s["tex_size_pitch"]
    w, size, h = 1 << (tsp & 15), (tsp >> 4) & 15, 1 << ((tsp >> 8) & 15)
    shift = 26 - size
    st = s["st"]
    models = {"model": {}, "increments in full (86Box)": dict(inc_mask=-1),
              "START all bits": dict(start_mask=0xFFFFFFFF), "k(k+1)/2": dict(quad_plus=True)}
    hits = Counter()
    rows_out = []
    for y in range(s["rows"]):
        line = []
        for x in range(s["pitch"]):
            p = px[y * s["pitch"] + x]
            u, v = ((p >> 16) & 255) >> 3, ((p >> 8) & 255) >> 3
            for name, kw in models.items():
                mu = (coord(st, "S", x, y, **kw) >> shift) & (w - 1)
                mv = (coord(st, "T", x, y, **kw) >> shift) & (h - 1)
                hits[name] += (u, v) == (mu, mv)
            mu = (coord(st, "S", x, y) >> shift) & (w - 1)
            mv = (coord(st, "T", x, y) >> shift) & (h - 1)
            line.append((u - mu, v - mv))
        rows_out.append(line)
    return {"of": s["pitch"] * s["rows"], "hits": dict(hits), "rows": rows_out}


def lod_86box(st, x, size_log2=6, max_lod=6):
    dsdx = s32(st["S_XINC_START"]) + x * s32(st["S_X_INC2"])
    dtdx = s32(st["T_XINC_START"]) + x * s32(st["T_X_INC2"])
    rho = max(abs(dsdx), abs(dtdx), abs(s32(st["S_Y_INC"])), abs(s32(st["T_Y_INC"])))
    scale = 1 << (26 - size_log2)
    if rho <= scale:
        return 0
    lod = 0
    while lod < max_lod and rho >= scale * 2:
        scale *= 2
        lod += 1
    frac = 0
    if lod < max_lod and rho > scale:
        frac = min(255, ((rho - scale) * 255 + scale // 2) // scale)
    return lod + (1 if frac >= 106 and lod < max_lod else 0)


LERPS = {
    "halves": lambda a, b, f: (a * (256 - f) >> 7) + (b * f >> 7) + 1 >> 1,       # rage2_light.py; V is filtered before U
    "(a(256-f)+bf+128)>>8": lambda a, b, f: (a * (256 - f) + b * f + 128) >> 8,
    "(a(256-f)+bf)>>8": lambda a, b, f: (a * (256 - f) + b * f) >> 8,
    "(a(255-f)+bf)/255": lambda a, b, f: (a * (255 - f) + b * f + 127) // 255,
}


def _bil_models():
    for half in (0, 1):
        for bits in (8, 7, 6, 5, 4, 3, 2):
            for lname, fn in LERPS.items():
                yield f"{'half-texel offset, ' if half else ''}{bits} bits, {lname}", half, bits, fn


def _axis(coord_v, half, bits, shift=21):
    c = coord_v - ((1 << (shift - 1)) if half else 0)
    u = (c >> shift) & 31
    f = ((c >> (shift - bits)) & ((1 << bits) - 1)) << (8 - bits)
    return u, f


def filt(results, case, s):
    px = surface(results, "rage2_tex_filter", case)
    if px is None:
        return None
    st, pitch, rows = s["st"], s["pitch"], s["rows"]
    bg = s.get("background", 0)
    chans = []
    for y in range(rows):
        for x in range(pitch):
            p = px[y * pitch + x]
            chans.append((x, y, coord(st, "S", x, y), coord(st, "T", x, y), (p >> 16) & 255, (p >> 8) & 255, p & 255, p == bg and bg))
    out = {"of": len(chans)}
    sample = [c for c in chans if c[1] % 4 == 0] if rows >= 64 else chans
    out["fit_of"] = len(sample)
    if not bg:
        fits = {}
        for name, half, bits, fn in _bil_models():
            r = g = b = 0
            for x, y, S, T, R, G, B, _ in sample:
                u, fu = _axis(S, half, bits)
                v, fv = _axis(T, half, bits)
                cr = lambda uu: 255 * (uu & 1)                                   # noqa: E731
                r += R == fn(cr(u), cr((u + 1) & 31), fu)
                g += G == fn(cr(v), cr((v + 1) & 31), fv)
                cb = lambda uu, vv: 255 * (uu & vv & 1)                           # noqa: E731
                b += B == fn(fn(cb(u, v), cb(u, (v + 1) & 31), fv), fn(cb((u + 1) & 31, v), cb((u + 1) & 31, (v + 1) & 31), fv), fu)
            fits[name] = (r, g, b)
        best = sorted(fits.items(), key=lambda kv: -sum(kv[1]))[:5]
        out["best_models"] = [[n, list(v)] for n, v in best]
        point = sum(R == 255 * (((S >> 21) & 1)) and G == 255 * ((T >> 21) & 1) for x, y, S, T, R, G, B, _ in chans)
        out["point_sampled"] = point
    row0 = [c for c in chans if c[1] == 0]
    col0 = [c for c in chans if c[0] == 0]

    def runs(vals):
        r, prev, n = [], None, 0
        for v in vals:
            if v == prev:
                n += 1
            else:
                if prev is not None:
                    r.append(f"{prev}x{n}")
                prev, n = v, 1
        r.append(f"{prev}x{n}")
        return " ".join(r)
    out["row0_red"] = runs([("k" if c[7] else c[4]) for c in row0])
    out["col0_green"] = runs([("k" if c[7] else c[5]) for c in col0])
    if bg:
        out["killed"] = sum(1 for c in chans if c[7])
    if case == "mag_to_min":
        x2, xinc = s32(st["S_X_INC2"]) & ~31, s32(st["S_XINC_START"]) & ~31
        filtered = [c[4] not in (0, 255) for c in row0]
        last = max((i for i, f in enumerate(filtered) if f), default=None)
        out["filtering"] = "".join("f" if f else "." for f in filtered)
        if last is not None:
            out["last_filtered"] = {"pixel": last, "step_out": (xinc + last * x2) / (1 << 21),
                                    "next_step_out": (xinc + (last + 1) * x2) / (1 << 21)}
    return out


def mipblend(results, case, s):
    px = surface(results, "rage2_tex_mipblend", case)
    if px is None:
        return None
    st = s["st"]
    xinc, x2 = s32(st["S_XINC_START"]) & ~31, s32(st["S_X_INC2"]) & ~31
    changes, prev = [], None
    for x in range(s["pitch"]):
        p = px[x]
        cur = ((p >> 16) & 255, (p >> 8) & 255)
        if cur != prev:
            changes.append([x, round((xinc + x * x2) / (1 << 20), 4), cur[0], cur[1]])
            prev = cur
    return {"changes": changes}


ST_VARIANTS = {
    "first-order masked at every step": dict(first="step"),
    "first-order masked once a row (fits run 20261216-152459)": dict(first="row"),
    "first-order masked at load only": dict(first="load"),
    "first-order masked once a row, toward zero": dict(first="row0"),
    "every increment (6c)": dict(mx=True, my=True),
    "span only": dict(mx=True),
    "rows only": dict(my=True),
    "none (86Box)": {},
    "span, start at trapezoid 2": dict(mx=True, reload=True),
    "every, start at trapezoid 2": dict(mx=True, my=True, reload=True),
    "every, accumulator each row": dict(mx=True, my=True, ms=True),
}


def st_walk(st, axis, rows, second_at=None, mx=False, my=False, ms=False, reload=False, first=False):
    """Per row: (S at the row's first pixel, the X increment and X_INC2 as the span uses them).
    first: XINC_START and Y_INC (accumulated in full, second-order terms included) are used without
    their low 5 bits; the second-order terms themselves in full."""
    m = lambda v, on: (v & ~31) if on else v                                      # noqa: E731
    if first:
        a = axis
        S = st[f"{a}_START"] & 0x03FFFFE0
        xi, yi = s32(st[f"{a}_XINC_START"]), s32(st[f"{a}_Y_INC"])
        if first == "load":
            xi, yi = xi & ~31, yi & ~31
        x2, y2, xy2 = s32(st[f"{a}_X_INC2"]), s32(st[f"{a}_Y_INC2"]), s32(st[f"{a}_XY_INC2"])
        out = []
        for r in range(rows):
            out.append((S, xi, x2))
            S += yi if first == "load" else mask(yi, first == "row0")
            yi += y2
            xi += xy2
        return out
    a = axis
    S = st[f"{a}_START"] & 0x03FFFFE0
    xi, yi = s32(st[f"{a}_XINC_START"]), s32(st[f"{a}_Y_INC"])
    x2, y2, xy2 = s32(st[f"{a}_X_INC2"]), s32(st[f"{a}_Y_INC2"]), s32(st[f"{a}_XY_INC2"])
    out = []
    for r in range(rows):
        if reload and second_at is not None and r == second_at:
            S &= ~31
        out.append((S, m(xi, mx), m(x2, mx)))
        S += m(yi, my)
        yi += m(y2, my)
        xi += m(xy2, my)
        if ms:
            S &= ~31
    return out


def mask(v, toward_zero=False):
    """v without its low 5 bits: rounded down, or (toward_zero) the magnitude's dropped."""
    return -((-v) & ~31) if toward_zero and v < 0 else v & ~31


def span_values(S, xi, x2, n, each_step=False):
    """S at 0..n-1 steps along the span; each_step: every step adds its increment without the low 5 bits."""
    out = []
    for k in range(n):
        out.append(S)
        S += (xi & ~31) if each_step else xi
        xi += x2
    return out


def st_texels(s, variant):
    """(u, v) per pixel, row by row, for a point-sampled rage2_tex_st case drawn by the named walk."""
    st, pitch = s["st"], s["pitch"]
    rows = s["rows"] + s.get("second_rows", 0)
    second_at = s["rows"] if s.get("second_rows") else None
    kw = ST_VARIANTS[variant]
    ws, wt = st_walk(st, "S", rows, second_at, **kw), st_walk(st, "T", rows, second_at, **kw)
    mode = kw.get("first")
    out = []
    for y in range(rows):
        (S0, sx, sx2), (T0, tx, tx2) = ws[y], wt[y]
        if mode in ("row", "row0"):
            sx, tx = mask(sx, mode == "row0"), mask(tx, mode == "row0")
        Ss, Ts = span_values(S0, sx, sx2, pitch, mode == "step"), span_values(T0, tx, tx2, pitch, mode == "step")
        for x in range(pitch):
            k = pitch - 1 - x if s.get("rtl") else x
            out.append((Ss[k], Ts[k]))
    return out


def st_pixels(s, variant):
    """A surface as the 1555 u/v texture would draw it under the named walk (point sampling)."""
    px = []
    for S, T in st_texels(s, variant):
        u, v = (S >> 21) & 31, (T >> 21) & 31
        px.append((((u << 3) | (u >> 2)) << 16) | (((v << 3) | (v >> 2)) << 8))
    return px


def st_case(results, case, s):
    px = surface(results, "rage2_tex_st", case)
    if px is None:
        return None
    st, pitch = s["st"], s["pitch"]
    rows = s["rows"] + s.get("second_rows", 0)
    second_at = s["rows"] if s.get("second_rows") else None
    bil = pitch == 256
    fn = LERPS["halves"]
    hits = {}
    for name, kw in ST_VARIANTS.items():
        ws, wt = st_walk(st, "S", rows, second_at, **kw), st_walk(st, "T", rows, second_at, **kw)
        mode = kw.get("first")
        n = 0
        for y in range(rows):
            (S0, sx, sx2), (T0, tx, tx2) = ws[y], wt[y]
            if mode in ("row", "row0"):
                sx, tx = mask(sx, mode == "row0"), mask(tx, mode == "row0")
            Ss, Ts = span_values(S0, sx, sx2, pitch, mode == "step"), span_values(T0, tx, tx2, pitch, mode == "step")
            for x in range(pitch):
                k = pitch - 1 - x if s.get("rtl") else x                       # steps from the leading edge
                S, T = Ss[k], Ts[k]
                p = px[y * pitch + x]
                if bil:
                    u, fu = _axis(S, 1, 3)
                    v, fv = _axis(T, 1, 3)
                    c = lambda q: 255 * (q & 1)                                   # noqa: E731
                    cb = lambda q, w: 255 * (q & w & 1)                           # noqa: E731
                    pred = (fn(c(u), c((u + 1) & 31), fu) << 16) | (fn(c(v), c((v + 1) & 31), fv) << 8) | fn(
                        fn(cb(u, v), cb(u, (v + 1) & 31), fv), fn(cb((u + 1) & 31, v), cb((u + 1) & 31, (v + 1) & 31), fv), fu)
                    n += (p & 0xFFFFFF) == pred
                else:
                    n += (((p >> 16) & 255) >> 3, ((p >> 8) & 255) >> 3) == ((S >> 21) & 31, (T >> 21) & 31)
        hits[name] = n
    return {"of": rows * pitch, "hits": hits}


def lod_9_8(rho, scale=1 << 20, max_lod=6):
    """Level L from 1.125 x 2^(L-1) level-0 texels (rho and scale in S/T units)."""
    if 8 * rho < 9 * scale:
        return 0
    lv = 1
    while lv < max_lod and 8 * rho >= 9 * scale * (1 << lv):
        lv += 1
    return lv


def decode_level(p):
    val = ((((p >> 16) & 255) >> 3) << 10) | ((((p >> 8) & 255) >> 3) << 5) | ((p & 255) >> 3)
    return val & 63, (val >> 6) & 63, val >> 12


def lod(results, case, s):
    px = surface(results, "rage2_tex_lod", case)
    if px is None:
        return None
    st, pitch, rows = s["st"], s["pitch"], s["rows"]
    t64 = 1 << 20
    row0 = [decode_level(px[x])[2] for x in range(pitch)]
    col0 = [decode_level(px[y * pitch])[2] for y in range(rows)]
    out = {"row0": "".join(str(v) for v in row0), "col0": "".join(str(v) for v in col0),
           "levels": dict(sorted(Counter(decode_level(p)[2] for p in px[:pitch * rows]).items()))}
    trans = []
    if case.startswith(("ramp", "steep")) and not case.endswith("rows"):
        a = "S" if s32(st["S_XINC_START"]) else "T"
        xinc, x2 = s32(st[f"{a}_XINC_START"]) & ~31, s32(st[f"{a}_X_INC2"]) & ~31
        for k in range(1, pitch):
            if row0[k] != row0[k - 1]:
                lv = row0[k]
                into, out_ = (xinc + (k - 1) * x2) / t64, (xinc + k * x2) / t64
                prev_into, prev_out = (xinc + (k - 2) * x2) / t64, (xinc + (k - 1) * x2) / t64
                trans.append({"pixel": k, "level": lv, "into": [prev_into, into], "out": [prev_out, out_],
                              "into_norm": [prev_into / (1 << (lv - 1)), into / (1 << (lv - 1))],
                              "out_norm": [prev_out / (1 << (lv - 1)), out_ / (1 << (lv - 1))]})
    if case.endswith("rows"):
        yinc, y2 = s32(st["T_Y_INC"]) & ~31, s32(st["T_Y_INC2"]) & ~31
        for r in range(1, rows):
            if col0[r] != col0[r - 1]:
                lv = col0[r]
                trans.append({"row": r, "level": lv, "y_inc_at_row": [(yinc + (r - 1) * y2) / t64, (yinc + r * y2) / t64]})
    out["transitions"] = trans
    if not case.startswith(("ramp", "steep")):
        dsdx, dtdx = abs(s32(st["S_XINC_START"]) & ~31), abs(s32(st["T_XINC_START"]) & ~31)
        dsdy, dtdy = abs(s32(st["S_Y_INC"]) & ~31), abs(s32(st["T_Y_INC"]) & ~31)
        out["predict"] = {"largest": lod_9_8(max(dsdx, dtdx, dsdy, dtdy)),
                          "longer vector": lod_9_8(max(math.hypot(dsdx, dtdx), math.hypot(dsdy, dtdy))),
                          "sum": lod_9_8(dsdx + dtdx + dsdy + dtdy)}
    return out


def mip(results, case, s):
    px = surface(results, "rage2_tex_mip", case)
    if px is None:
        return None
    st = s["st"]
    levels, agree, agree98, texel_ok, cols = Counter(), 0, 0, 0, []
    for y in range(s["rows"]):
        for x in range(s["pitch"]):
            p = px[y * s["pitch"] + x]
            val = ((((p >> 16) & 255) >> 3) << 10) | ((((p >> 8) & 255) >> 3) << 5) | ((p & 255) >> 3)
            u, v, lv = val & 63, (val >> 6) & 63, val >> 12
            levels[lv] += 1
            agree += lv == lod_86box(st, x)
            dsdx = abs(s32(st["S_XINC_START"]) & ~31) + x * (s32(st["S_X_INC2"]) & ~31)
            agree98 += lv == lod_9_8(max(dsdx, abs(s32(st["T_XINC_START"]) & ~31), abs(s32(st["S_Y_INC"]) & ~31),
                                         abs(s32(st["T_Y_INC"]) & ~31)))
            shift = 26 - (6 - lv)
            n = 64 >> lv
            texel_ok += (u, v) == ((coord(st, "S", x, y) >> shift) & (n - 1), (coord(st, "T", x, y) >> shift) & (n - 1))
            if y == 0:
                cols.append(lv)
    return {"of": s["pitch"] * s["rows"], "levels": dict(sorted(levels.items())), "86box_level": agree,
            "rule_9_8": agree98,
            "texel_at_level": texel_ok, "row0_levels": "".join(str(c) if c < 10 else "?" for c in cols),
            "86box_row0": "".join(str(lod_86box(st, x)) for x in range(s["pitch"]))}


def analyse(results):
    data = load(results)
    out = {"palette": {}, "addr": {}, "mip": {}, "lod": {}, "dac": {}, "cl8": {}, "macpal": {}, "filter": {},
           "mipblend": {}, "st": {}}
    for (test, case), recs in sorted(data.items(), key=lambda kv: str(kv[0])):
        if "setup" not in recs:
            continue
        s = recs["setup"]["value"]
        fn = {"rage2_tex_palette": palette, "rage2_tex_addr": addr, "rage2_tex_mip": mip, "rage2_tex_lod": lod,
              "rage2_tex_cl8": cl8, "rage2_tex_filter": filt, "rage2_tex_mipblend": mipblend,
              "rage2_tex_st": st_case}.get(test)
        if test == "rage2_tex_macpal":
            before = recs.get("DAC before", {}).get("value")
            r = dac(results, case, s, before, test)
            after = recs.get("palette after load", {}).get("value")
            if r is not None and after and before:
                scr = before["palette"]
                r["after_load"] = {"= loaded (8 bits)": sum(after[3 * i:3 * i + 3] == [(PAL[i] >> sh) & 255 for sh in (16, 8, 0)]
                                                         for i in range(256)),
                                   "= loaded, top 6 bits (a 6-bit read)": sum(after[3 * i:3 * i + 3] == [((PAL[i] >> sh) & 255) >> 2
                                                                              for sh in (16, 8, 0)] for i in range(256)),
                                   "as before": sum(after[3 * i:3 * i + 3] == scr[3 * i:3 * i + 3] for i in range(256))}
                r["config_stat0"] = before.get("CONFIG_STAT0")
            if r is not None and "loaded" in recs:
                r["draw_bits"] = recs["loaded"].get("draw_bits")
            out["macpal"][case] = r if r is not None else {"missing": True}
            continue
        if test == "rage2_tex_dac":
            before = recs.get("DAC before", {}).get("value")
            r = dac(results, case, s, before)
            if r is not None and "loaded" in recs:
                r["dac_cntl_during_load"] = recs["loaded"].get("dac_cntl_during_load")
            out["dac"][case] = r if r is not None else {"missing": True}
            continue
        if fn is None:
            continue
        r = fn(results, case, s)
        if r is not None and test == "rage2_tex_palette" and "TEX_PALETTE read back" in recs:
            r["read_back"] = recs["TEX_PALETTE read back"]["value"]
        out[test.split("_")[-1]][case] = r if r is not None else {"missing": True}
    return out


def report(a, rows=()):
    out = ["## Palette (CL8, entry i = (i, 255 - i, i ^ 0x5A))\n"]
    out.append(table(["case", "own entry", "another entry (offset:pixels)", "not a palette colour (colour:pixels)"],
                     [[c, f"{d['own']} / {d['of']}", f"{d['other_entry']} " + " ".join(f"{o}:{n}" for o, n in d["entry_offsets"]),
                       f"{d['other_colour']} " + " ".join(d["colours"])] for c, d in a["palette"].items() if "own" in d]))
    for c, d in a["palette"].items():
        if "read_back" in d:
            out.append(f"{c}: TEX_PALETTE reads back 0x{d['read_back']:08x}")
    out.append("\n## Addressing (point sampling, mip maps off): pixels whose texel is the model's\n")
    names = ["model", "increments in full (86Box)", "START all bits", "k(k+1)/2"]
    out.append(table(["case"] + names, [[c] + [f"{d['hits'].get(n, 0)} / {d['of']}" for n in names]
                                        for c, d in a["addr"].items() if "hits" in d]))
    for c, d in a["addr"].items():
        if "rows" in d and (rows == ("all",) or c in rows):
            out.append(f"\n### {c}: card minus model (u, v) per pixel, rows 0-3 ('.' equal, 'u'/'v'/'b' which differs)")
            for y, line in enumerate(d["rows"][:4]):
                out.append(f"  row {y}: " + "".join("." if e == (0, 0) else ("u" if e[1] == 0 else ("v" if e[0] == 0 else "b"))
                                                     for e in line))
    out.append("\n## Mip level (point sampling, 64 x 64 chain)\n")
    out.append(table(["case", "levels drawn (level:pixels)", "= 86Box's level", "= 9/8 rule", "texel right at its level"],
                     [[c, " ".join(f"{k}:{n}" for k, n in d["levels"].items()), f"{d['86box_level']} / {d['of']}",
                       f"{d['rule_9_8']} / {d['of']}", f"{d['texel_at_level']} / {d['of']}"]
                      for c, d in a["mip"].items() if "levels" in d]))
    for c, d in a["mip"].items():
        if "row0_levels" in d and (rows == ("all",) or c in rows or d["86box_level"] != d["of"]):
            out.append(f"  {c:16s} row 0 card  {d['row0_levels']}")
            out.append(f"  {'':16s} row 0 86Box {d['86box_row0']}")
    if a["dac"]:
        out.append("\n## Palette through the DAC ports (rage2_tex_dac): pixels showing their texel's entry\n")
        names = sorted({n for d in a["dac"].values() for n in d.get("hits", {})})
        out.append(table(["case", "DAC_CNTL before / during load", "distinct", "commonest"] + names,
                         [[c, (f"{d['dac_cntl_before']:08x}" if d.get("dac_cntl_before") is not None else "-") + " / "
                           + (f"{d['dac_cntl_during_load']:08x}" if d.get("dac_cntl_during_load") is not None else "-"),
                           str(d["distinct"]), " ".join(d["commonest"])] + [f"{d['hits'].get(n, 0)} / {d['of']}" for n in names]
                          for c, d in a["dac"].items() if "hits" in d]))
    if a["st"]:
        out.append("\n## S/T low bits (rage2_tex_st): pixels explained by each walk\n")
        names = list(ST_VARIANTS)
        for i, n in enumerate(names):
            out.append(f"  ({i + 1}) {n}")
        out.append(table(["case"] + [f"({i + 1})" for i in range(len(names))],
                         [[c] + [f"{d['hits'][n]} / {d['of']}" for n in names] for c, d in a["st"].items() if "hits" in d]))
    if a["filter"]:
        out.append("\n## Filtering (rage2_tex_filter): red = U weight, green = V weight, blue = their product\n")
        for c, d in a["filter"].items():
            if "of" not in d:
                out.append(f"{c}: no data")
                continue
            out.append(f"### {c}")
            if "best_models" in d:
                out.append(f"  point sampled (red, green = the nearest texel's): {d['point_sampled']} / {d['of']}")
                for name, (r, g, b) in d["best_models"]:
                    out.append(f"  red {r:6d}  green {g:6d}  blue {b:6d}  of {d['fit_of']} (every 4th row)  {name}")
            if "killed" in d:
                out.append(f"  killed (background kept): {d['killed']} / {d['of']}")
            out.append(f"  row 0 red:      {d['row0_red'][:600]}")
            out.append(f"  column 0 green: {d['col0_green'][:400]}")
            if "filtering" in d:
                out.append(f"  filtered pixels along row 0: {d['filtering']}")
                if "last_filtered" in d:
                    lf = d["last_filtered"]
                    out.append(f"  last filtered pixel {lf['pixel']}: step out {lf['step_out']:.4f}, next {lf['next_step_out']:.4f} texels")
    if a["mipblend"]:
        out.append("\n## Between mip levels (rage2_tex_mipblend): pixel, step (level-0 texels), red, green at each change\n")
        for c, d in a["mipblend"].items():
            if "changes" in d:
                out.append(f"{c}: " + " | ".join(f"{x} {st} r{r} g{g}" for x, st, r, g in d["changes"][:40]))
    if a["macpal"]:
        out.append("\n## The Mac driver's palette sequence (rage2_tex_macpal): pixels showing their texel's entry\n")
        names = sorted({n for d in a["macpal"].values() for n in d.get("hits", {})})
        out.append(table(["case", "draw DAC_CNTL |", "distinct", "commonest"] + names,
                         [[c, f"{d.get('draw_bits', 0):#x}", str(d["distinct"]), " ".join(d["commonest"])]
                          + [f"{d['hits'].get(n, 0)} / {d['of']}" for n in names]
                          for c, d in a["macpal"].items() if "hits" in d]))
        out.append("\nDAC palette right after the load (256 entries):")
        for c, d in a["macpal"].items():
            if "after_load" in d:
                out.append(f"  {c:26s} " + ", ".join(f"{k} {v}" for k, v in d["after_load"].items()))
    if a["cl8"]:
        out.append("\n## CL8 texels (rage2_tex_cl8; palette loaded through the DAC, entry i = (i, 255 - i, i ^ 0x5A))\n")
        out.append(table(["case", "distinct", "entries drawn (entry:pixels:register it marks)", "texel's own entry"],
                         [[c, str(d["distinct"]), " ".join(f"{e}:{n}:{r}" for e, n, r in d["entries"]), f"{d['own']} / {d['of']}"]
                          for c, d in a["cl8"].items() if "entries" in d]))
    if a["lod"]:
        out.append("\n## Level thresholds (rage2_tex_lod)\n")
        for c, d in a["lod"].items():
            if "row0" not in d:
                out.append(f"{c}: no data")
                continue
            out.append(f"{c}: levels {' '.join(f'{k}:{n}' for k, n in d['levels'].items())}")
            out.append(f"  row 0     {d['row0']}")
            if c.endswith("rows"):
                out.append(f"  column 0  {d['col0']}")
            for tr in d["transitions"]:
                if "pixel" in tr:
                    out.append(f"  level {tr['level']} from pixel {tr['pixel']}: step into the pixel "
                               f"{tr['into'][0]:.4f} -> {tr['into'][1]:.4f} (/2^(L-1): {tr['into_norm'][0]:.4f} -> "
                               f"{tr['into_norm'][1]:.4f}); out of it {tr['out'][0]:.4f} -> {tr['out'][1]:.4f} "
                               f"({tr['out_norm'][0]:.4f} -> {tr['out_norm'][1]:.4f})")
                else:
                    out.append(f"  level {tr['level']} from row {tr['row']}: T_Y_INC {tr['y_inc_at_row'][0]:.4f} -> "
                               f"{tr['y_inc_at_row'][1]:.4f}")
            if "predict" in d:
                out.append("  9/8 rule with the steps combined as: " + ", ".join(f"{k} -> {v}" for k, v in d["predict"].items()))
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
