#!/usr/bin/env python3
"""Every pixel of a device-tests/rage2_blend16.py run against the rules for blending into 16 bpp.

    tools/rage2_blend16_report.py RUN... [--table BLEND_RUN] [-v]

  RUN...            one card's results directories
  --table BLEND_RUN take the blender's products from a rage2_blend.py run instead of product() below

The rule (draw() below): the destination's levels expanded to 8 bits by bit replication, blended with two products,
then dithered like any other pixel, with one carry a channel that every pixel adds to, drawn or not. A pixel that
isn't drawn blends with what lies at its address, past the surface's edges too, as it is at that moment. Cases that this
doesn't give exactly are listed with the first pixel that is off and with how the other readings do:

  shifted         the destination's levels shifted up, without the replicated bits
  cut reads 0     a pixel outside the scissor takes 0 as its destination
  cut doesn't add a pixel outside the scissor, or failing Z, leaves the carry alone
  old memory      the destination as it was before the case drew anything
"""
import argparse
import json
import os
import random
import struct
import sys
import zlib

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
from rage2_blend67_report import product_table  # noqa: E402
from rage2_dither_report import RAGE_PRO, _expand, m_full  # noqa: E402
from rage2_fields_report import load, table  # noqa: E402

READINGS = {"the rule": {}, "shifted": dict(expand="shift"), "cut reads 0": dict(cut="zero"),
            "cut doesn't add": dict(adds=False), "old memory": dict(old=True)}
DITHER_EN, SCALE_DITHER, DITHER_INIT = 4, 2, 8


def signed(v, bits):
    v &= (1 << bits) - 1
    return v - (1 << bits) if v >> (bits - 1) else v


def component(v):
    """The 8 bits an interpolator (9.16) shows."""
    i = v >> 16 & 0x1FF
    return 0 if i >= 0x180 else min(i, 255)


def product(x, f):
    """The blender's product of a colour and a factor, both 8 bits: f + 1 split into nibbles, each part cut to halves.
    All 65,536 entries that rage2_blend.py measured, on both cards."""
    f += 1
    return (x * (f >> 4) >> 3) + (x * (f & 15) >> 7) >> 1


def factor(code, other, a, alias):
    """A factor from its code. other: the other side's colour; alias: source codes 6 and 7 are 4 and 5 (RAGE IIC)."""
    if alias and code > 5:
        code -= 2
    return (0, 255, other, 255 - other, a, 255 - a, a | other, 255 - (a & other))[code]


def blended(t, s, d, a, cntl, iic):
    """One channel through the blender. t: the product table, t[x * 256 + f]."""
    fs, fd = factor(cntl >> 16 & 7, d, a, iic), factor(cntl >> 19 & 7, s, a, False)
    return min(255, t[s << 8 | fs] + t[d << 8 | fd])


def quantize(v, bits, green555, rank):
    """(level, the four bits left over) with the rank or carry given; rank None: no dither."""
    if rank is None:
        return v >> (8 - bits), 0
    m = m_full(v, bits, green555) + rank
    return min((1 << bits) - 1, m >> 4), m & 15


def texel(raw, fmt):
    """R, G, B, A of a texel."""
    if fmt == "4444":
        return tuple((raw >> n & 15) * 17 for n in (8, 4, 0)) + ((raw >> 12) * 17,)
    return tuple(_expand(raw >> n & 31, 5, "replicate") for n in (10, 5, 0)) + (255 * (raw >> 15),)


def draw(s, t, iic, expand="replicate", cut="memory", adds=True, old=False):
    """The noise region after a case, as 16-bit pixels."""
    first = struct.unpack(f"<{s['noise_bytes'] // 2}H", random.Random(s["noise_seed"]).randbytes(s["noise_bytes"]))
    mem, base, width = list(first), (s["surface"] - s["noise_from"]) // 2, s["width"]
    fmt565 = s["format"] == "565"
    bits, shift = (5, 6, 5) if fmt565 else (5, 5, 5), (11, 5, 0) if fmt565 else (10, 5, 0)
    up = [[_expand(n, b, expand) for n in range(1 << b)] for b in bits]
    tex = struct.unpack("<65536H", random.Random(s["texture_seed"]).randbytes(131072)) if s["texel"] else None
    fog = [s["fog_colour"] >> n & 255 for n in (16, 8, 0)]
    carry, zbuf = [0, 0, 0], {}
    for d in s["draws"]:
        cntl, sc = d["cntl"], d.get("scissor") or [0, width - 1, 0, s["height"] - 1]
        ramp = [(v & ~15, 0 if d.get("flat") else xi & ~15, yi & ~15) for v, xi, yi in s["ramp"]]      # the registers hold 24:4
        mode, foggy, z = cntl & 14, cntl >> 11 & 3 == 2, d.get("z") or 0
        for row in range(d["rows"]):
            y = d["y"] + row
            if mode == DITHER_EN | DITHER_INIT:
                carry = [0, 0, 0]
            for i in range(d["width"]):
                x = d["x"] + i
                at = base + y * width + x
                inside = sc[0] <= x <= sc[1] and sc[2] <= y <= sc[3]
                ok = inside
                if z & 1:
                    ok = ok and (d["z_start"] + i * d.get("z_x_inc", 0)) >> 12 < zbuf.get(at, 0x8000)
                if not ok and (not adds or mode != DITHER_EN):
                    continue
                if tex:
                    *rgb, a = texel(tex[(row & 255) << 8 | i & 255], s["texel"])
                else:
                    *rgb, a = [component(v + i * xi + row * yi) for v, xi, yi in ramp]
                here = 0 if cut == "zero" and not inside else (first if old else mem)[at]
                value = 0
                for k in range(3):
                    dst = fog[k] if foggy else up[k][here >> shift[k] & (1 << bits[k]) - 1]
                    rank = carry[k] if mode & DITHER_EN and not mode & SCALE_DITHER else RAGE_PRO[y & 7][x & 3] if mode else None
                    level, left = quantize(blended(t, rgb[k], dst, a, cntl, iic), bits[k], k == 1 and not fmt565, rank)
                    value |= level << shift[k]
                    if mode & DITHER_EN and not mode & SCALE_DITHER:
                        carry[k] = left
                if ok:
                    mem[at] = value
    return mem


def region(results, test, case, s):
    path = os.path.join(results, "files", f"{test}_{case}_noise.zlib")
    if not os.path.exists(path):
        return None
    with open(path, "rb") as f:
        return struct.unpack(f"<{s['noise_bytes'] // 2}H", zlib.decompress(f.read()))


def iic(results):
    with open(os.path.join(results, "results.jsonl")) as f:
        return json.loads(f.readline()).get("device", "").split()[1:2] == ["1002:4756"]


def products(blend_run=None):
    """The product as a table, t[x * 256 + f]."""
    if not blend_run:
        return [product(x, f) for x in range(256) for f in range(256)]
    t, _ = product_table(blend_run)
    if len(t) < 65536:
        sys.exit(f"{blend_run}: only {len(t)} of the product table's 65,536 entries")
    return [t[x, f] for x in range(256) for f in range(256)]


def analyse(results, t):
    """{(test, case): dict(drawn, exact, off, first, others)}; None for a case without a surface."""
    out, alias = {}, iic(results)
    for (test, case), recs in load(results).items():
        if not test.startswith("rage2_blend16_") or "setup" not in recs:
            continue
        s = recs["setup"]["value"]
        got = region(results, test, case, s)
        if got is None:
            out[test, case] = None
            continue
        before = struct.unpack(f"<{len(got)}H", random.Random(s["noise_seed"]).randbytes(s["noise_bytes"]))
        want = draw(s, t, alias)
        off = [i for i, (g, w) in enumerate(zip(got, want)) if g != w]
        r = dict(drawn=sum(g != b or w != b for g, b, w in zip(got, before, want)), off=len(off), others={})
        if off:
            at = off[0] - (s["surface"] - s["noise_from"]) // 2
            r["first"] = f"({at % s['width']}, {at // s['width']}) {got[off[0]]:#06x} for {want[off[0]]:#06x}"
            for name, how in list(READINGS.items())[1:]:
                r["others"][name] = sum(g != w for g, w in zip(got, draw(s, t, alias, **how)))
        out[test, case] = r
    return out


def report(a, verbose=False):
    out, rows = [], []
    for test in dict.fromkeys(k[0] for k in a):
        mine = {c: r for (tt, c), r in a.items() if tt == test}
        done = [r for r in mine.values() if r]
        rows.append([test[len("rage2_blend16_"):], str(len(mine)), str(sum(r["off"] == 0 for r in done)),
                     str(sum(r["drawn"] for r in done)), str(sum(r["off"] for r in done))])
    out += [table(["cases", "of", "exact", "pixels drawn", "pixels off"], rows), ""]
    stuck = [f"{t} {c}" for (t, c), r in a.items() if r is None]
    if stuck:
        out += ["No surface (engine stuck): " + ", ".join(stuck), ""]
    bad = [(f"{t[len('rage2_blend16_'):]} {c}", r) for (t, c), r in a.items() if r and (r["off"] or verbose)]
    if bad:
        names = list(READINGS)[1:]
        out += ["Pixels off, by reading:\n", table(["case", "drawn", "the rule"] + names + ["first pixel off"], [
            [n, str(r["drawn"]), str(r["off"])] + [str(r["others"].get(k, "")) for k in names] + [r.get("first", "")] for n, r in bad]), ""]
    return "\n".join(out)


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("results", nargs="+")
    ap.add_argument("--table", metavar="BLEND_RUN")
    ap.add_argument("-v", action="store_true")
    args = ap.parse_args()
    t = products(args.table)
    for path in args.results:
        print(f"# {path}\n\n{report(analyse(path, t), args.v)}")


if __name__ == "__main__":
    main()
