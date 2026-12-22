#!/usr/bin/env python3
"""What colour compare compares, from a device-tests/rage2_compare.py run.

    tools/rage2_compare_report.py RUN... [--all]

RUN... are one card's results directories. Each case is drawn again without the compare or mask (rage2_render.c; the scaler's by
rage2_scaler_report.py), so every pixel is either as drawn or left as it was. Which ones were left is then set against
READINGS: a value (the texel, the destination, the pixel about to be written, each in its own bits or widened to 8 a channel)
that is, or isn't, equal to the key under the mask; and for filtered cases, which of the texels. The table has the readings
that explain every pixel; where there's none, the best one and how much of the surface it gets. The last column but one draws the
case with rage2_render.c's own compare: "same" if that gives the card's surfaces. --all lists every reading that fits, not the first
three.
"""
import argparse
import os
import struct
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import rage2_recorded as rec  # noqa: E402
import rage2_scaler_report as sc  # noqa: E402
from rage2_fields_report import table  # noqa: E402
from rage2_render import Renderer  # noqa: E402

SIZE_CODE = {"8888": "I", "cl8": "B"}
MASK, MAP_AEN = 1 << 28, 1 << 30


def words(data, fmt):
    code = SIZE_CODE.get(fmt, "H")
    n = struct.calcsize(code)
    return struct.unpack(f"<{len(data) // n}{code}", data[:len(data) // n * n])


def spelled(v, fmt, palette):
    """{name: value} of a pixel in its own bits and widened to ARGB8888."""
    if fmt == "8888":
        return {"": v}
    if fmt == "cl8":
        return {"index": v, "palette colour": 0xFF000000 | palette[v]}
    out = {"own bits": v}
    for name, repeat in (("top bits repeated", True), ("zeros below", False)):
        r, g, b, a, _ = sc.decode(v, fmt, repeat)
        out[name] = a << 24 | r << 16 | g << 8 | b
    return out


def texels(c, data):
    """For each pixel of the surface the texels it can come from: (at its position, [the four of the filter]), None outside the draw.
    The scaler's four start at its position, the 3D engine's half a texel before."""
    size, n = c["size"], c["map"]
    px, out = words(data, c["fmt"]), []
    scale = c.get("scale")
    # as the suite writes it: the 3D engine drops the low 5 bits of a step
    step, start = (int((c.get("step") or 0.25) * (1 << 21)) & ~31) / (1 << 21), 0.125
    axis = []
    for i in range(size):
        p = start + i * step
        base = p if scale else p - 0.5
        axis.append((int(p // 1), int(base // 1), int((p + 0.5) // 1)))

    def at(u, v):
        if scale:
            u, v = min(max(u, 0), n - 1), min(max(v, 0), n - 1)
        return px[v % n * n + u % n]
    for y in range(size):
        for x in range(size):
            if scale and (x >= size - 4 or y >= size - 4) or c.get("lines") and y % 4:
                out.append(None)
                continue
            (u, bu, ru), (v, bv, rv) = axis[x], axis[y]
            out.append((at(u, v), [at(bu + i, bv + j) for j in (0, 1) for i in (0, 1)], at(ru, rv)))
    return out


def scaled(case):
    """The scaler's picture without the compare."""
    c, regs = case.setup, dict(case.writes)
    s = dict(src=(c["map"], c["map"]), pitch=c["map"], fmt=c["fmt"], dst=c["dst"], inc=(0x4000, 0x4000), start=(0x2000, 0x2000),
             out=(c["size"] - 4,) * 2, at=(0, 0), cntl=regs[0x1FC] & ~MASK, background=0)
    source = next(d for at, d in case.uploads if at == regs[0x1C0])
    out = list(words(case.under(), c["dst"]))
    for (x, y), v in sc.pixels(s, sc.Source(s, source), sc.BEST).items():
        out[y * c["size"] + x] = v
    return out


def readings(c, case, base, under):
    """{name: [is it equal?, a pixel each; None outside the draw]}."""
    mask, key, out = c.get("mask"), c["key"], {}
    mask = 0xFFFFFFFF if mask is None else mask
    fmt, dst = c["dst"] if "op" in c else c["fmt"], c["dst"]
    palette = c.get("palette")
    drawn = [True] * len(under)
    if c["cmp"] == 0 and c["cntl"] & MASK:              # the alpha mask: "equal" is a clear lowest alpha bit
        def equal(values, fmt):
            return {"": [None if v is None else not sc.decode(v, fmt)[4] for v in values]}
    else:
        def equal(values, fmt):
            seen, res = {}, {}
            for v in set(values) - {None}:
                seen[v] = {}
                for name, w in spelled(v, fmt, palette).items():
                    seen[v][name] = (w ^ key) & mask == 0
                    if mask >> 24 and "own" not in name and name != "index":
                        seen[v][name + ", alpha 0"] = ((w & 0xFFFFFF) ^ key) & mask == 0
                        seen[v][name + ", alpha 255"] = ((w | 0xFF000000) ^ key) & mask == 0
            for name in next(iter(seen.values())):
                res[name] = [None if v is None else seen[v][name] for v in values]
            return res

    def add(what, values, fmt):
        for name, res in equal(values, fmt).items():
            out[what + (f" ({name.strip(', ')})" if name else "")] = res
    if "op" in c:
        if c["op"] == "copy":
            add("the source", list(words(case.uploads[1][1], fmt))[:len(under)], fmt)
    elif c["cntl"] >> 6 & 3 != 3:
        t = texels(c, case.uploads[1][1])
        drawn = [v is not None for v in t]
        add("the texel", [v and v[0] for v in t], fmt)
        filtering = c["cntl"] >> 25 & 1 if not c.get("scale") else not c["cntl"] >> 8 & 1
        if c.get("scale"):
            add("the source pixel closest", [v and v[2] for v in t], fmt)
        if filtering:
            four = [equal([v and v[1][k] for v in t], fmt) for k in range(4)]
            for name in four[0]:
                rows = list(zip(*(f[name] for f in four)))
                tail = f" ({name})" if name else ""
                out["any of the four texels" + tail] = [None if r[0] is None else any(r) for r in rows]
                out["all four texels" + tail] = [None if r[0] is None else all(r) for r in rows]
    out = {k: [m if d else None for m, d in zip(v, drawn)] for k, v in out.items()}
    for what, values in (("the destination", under), ("the pixel to be written", base)):
        for name, res in equal([v if d else None for v, d in zip(values, drawn)], dst).items() if c["cmp"] else ():
            out[what + (f" ({name.strip(', ')})" if name else "")] = res
    return out, drawn


def plain(case):
    """The case's writes without the compare, the mix, or the alpha mask where that is what's asked."""
    cntl = dict(case.writes).get(0x1FC, 0)
    return case.changed(r308=0, r2D4=0x00070007, r1FC=cntl & ~MASK if case.setup["cmp"] == 0 else cntl)


def judge(case, renderer):
    """(readings that fit, best other reading with its share, dropped, drawn, pixels that are neither)."""
    c = case.setup
    under = words(case.under(), c["dst"])
    base = scaled(case) if c.get("scale") else words(case.redraw(renderer, c.get("palette"), plain(case))[0], c["dst"])
    if "mix" in c:
        base = [a ^ b for a, b in zip(base, under)]
    card = words(case.surfaces[0], c["dst"])
    colour = 0xFFFFFFFF if c["dst"] == "8888" else 0xFFFF
    # the scaler model leaves the alpha byte out
    if c.get("scale"):
        base = [b if u == b else b & 0xFFFFFF for b, u in zip(base, under)]
    dropped = [None if b == u else True if k == u else False if k & colour == b & colour else -1 for b, u, k in zip(base, under, card)]
    names, drawn = readings(c, case, base, under)
    dropped = [d if inside else None for d, inside in zip(dropped, drawn)]
    odd = sum(d == -1 for d in dropped)
    known = [i for i, d in enumerate(dropped) if d is not None and d != -1]
    count = sum(dropped[i] for i in known)
    if count in (0, len(known)):
        fits, best = ["never" if not count else "always"], None
    else:
        fits, best = [], None
        for name, equal in names.items():
            right = sum(equal[i] == dropped[i] for i in known)
            for share, text in ((right, "equal"), (len(known) - right, "not equal")):
                if share == len(known):
                    fits.append(f"{name} {'masked' if not c['cmp'] else text}")
                elif best is None or share > best[1]:
                    best = f"{name} {'masked' if not c['cmp'] else text}", share
        best = best and (best[0], best[1] / len(known))
    note = ""
    if len(case.surfaces) > 1 and c.get("z"):
        z = struct.unpack(f"<{len(case.surfaces[1]) // 2}H", case.surfaces[1])
        note = "Z written where dropped" if all(z[i] for i in known if dropped[i]) else "no Z where dropped"
    return fits, best, count, len(known) - count, odd, note


def report(run, everything=False):
    cases, rows, group = rec.read(run, "rage2_compare_"), [], None
    out = []
    with Renderer() as renderer:
        for case in cases:
            test, name = case.name.split("/")
            if test != group:
                if rows:
                    out += [table(HEADS, [r + [""] * (7 - len(r)) for r in rows]), ""]
                out.append(f"## {test}\n")
                rows, group = [], test
            if case.surfaces is None:
                rows.append([name, "engine stuck", "", "", ""])
                continue
            fits, best, dropped, drawn, odd, note = judge(case, renderer)
            again = "" if case.setup.get("scale") else "same" if case.redraw(renderer, case.setup.get("palette")) == case.surfaces else "DIFFERS"
            text = "; ".join(fits if everything else fits[:3]) if fits else f"none fits; best {best[0]}, {100 * best[1]:.1f}%" if best else "?"
            rows.append([name, text, str(dropped), str(drawn), str(odd or ""), again, note])
    return "\n".join(out + [table(HEADS, [r + [""] * (7 - len(r)) for r in rows])]) if rows else "no rage2_compare results"


HEADS = ["case", "drops the pixel when", "dropped", "drawn", "neither", "rage2_render", ""]


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("runs", nargs="+")
    ap.add_argument("--all", action="store_true")
    o = ap.parse_args()
    for run in o.runs:
        print(f"# {run}\n")
        print(report(run, o.all) + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
