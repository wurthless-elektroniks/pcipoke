#!/usr/bin/env python3
"""How a texel meets the shaded colour: a device-tests/rage2_light.py run against the rules both cards follow.

    tools/rage2_light_report.py RUN...

RUN... are one card's results directories. For each case, the pixels that the rules give exactly (run 20261221-111621: all
of them). With T(x, f) the blender's product (product() in rage2_blend16_report.py), c the texel's colour, i the shaded one,
ta and ia their alphas, and a the texel's alpha if TEX_MAP_AEN is set, else ia, TEX_LIGHT_FCN gives

  0 replace    c                        alpha for the blender a
  1 modulate   T(c, i)                  a
  2 decal      T(c, ta) + T(i, 255 - ta) with TEX_MAP_AEN, T(c, ia) without       ia
  3            T(c, a)                  a

The bilinear filter comes first: along V, then along U, each step ((p (8 - f) >> 2) + (q f >> 2) + 1) >> 1 with f in eighths.
It filters the colours only; the alpha is the nearest texel's. Where the rules miss, other candidates are tried on every
channel value (colour) or pixel (alpha) of the case.
"""
import argparse
import importlib.util
import os
import struct
import sys
import zlib

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
from rage2_blend16_report import blended, component, iic, products  # noqa: E402
from rage2_fields_report import load, table  # noqa: E402


def suite():
    """The test file, for the maps it draws (they aren't in the results)."""
    path = os.path.join(os.path.dirname(HERE), "device-tests", "rage2_light.py")
    sys.path.insert(0, os.path.join(os.path.dirname(HERE), "client"))
    spec = importlib.util.spec_from_file_location("pcipoke_dt_rage2_light", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def light(t, fcn, map_aen, c, i, ta, ia):
    """(colour, alpha for the blender) of TEX_LIGHT_FCN fcn. t: the products, t[x * 256 + f]."""
    a = ta if map_aen else ia
    if fcn == 0:
        return c, a
    if fcn == 1:
        return [t[x << 8 | y] for x, y in zip(c, i)], a
    if fcn == 3:
        return [t[x << 8 | a] for x in c], a
    if map_aen:
        return [min(255, t[x << 8 | ta] + t[y << 8 | 255 - ta]) for x, y in zip(c, i)], ia
    return [t[x << 8 | ia] for x in c], ia


def lerp(p, q, f):
    """One step of the bilinear filter, f in eighths."""
    return (p * (8 - f) >> 2) + (q * f >> 2) + 1 >> 1


def colour_rules(t):
    """name: rule(c, i, a) for one channel."""
    p = lambda x, f: t[x << 8 | f]          # noqa: E731
    return {
        "c": lambda c, i, a: c,
        "i": lambda c, i, a: i,
        "T(c, i)": lambda c, i, a: p(c, i),
        "T(i, c)": lambda c, i, a: p(i, c),
        "c (i + 1) >> 8": lambda c, i, a: c * (i + 1) >> 8,
        "i (c + 1) >> 8": lambda c, i, a: i * (c + 1) >> 8,
        "c i >> 8": lambda c, i, a: c * i >> 8,
        "c i / 255": lambda c, i, a: c * i // 255,
        "c i / 255, rounded": lambda c, i, a: (c * i + 127) // 255,
        "min(255, 2 T(c, i))": lambda c, i, a: min(255, 2 * p(c, i)),
        "min(255, c + i)": lambda c, i, a: min(255, c + i),
        "T(c, a) + T(i, 255 - a)": lambda c, i, a: min(255, p(c, a) + p(i, 255 - a)),
        "(c a + i (255 - a)) / 255": lambda c, i, a: (c * a + i * (255 - a)) // 255,
        "(c a + i (256 - a) + 128) >> 8": lambda c, i, a: min(255, (c * a + i * (256 - a) + 128) >> 8),
        "(i (256 - a) + c a) >> 8": lambda c, i, a: min(255, (c * a + i * (256 - a)) >> 8),
        "i + ((c - i) a >> 8)": lambda c, i, a: i + ((c - i) * a >> 8),
        "i + ((c - i) (a + 1) >> 8)": lambda c, i, a: i + ((c - i) * (a + 1) >> 8),
        "a's top bit: c or i": lambda c, i, a: c if a & 128 else i,
        "a not 0: c or i": lambda c, i, a: c if a else i,
    }


def alpha_rules(t):
    p = lambda x, f: t[x << 8 | f]          # noqa: E731
    return {"the texel's": lambda c, i: c, "the iterator's": lambda c, i: i, "T(texel, iterator)": lambda c, i: p(c, i),
            "T(iterator, texel)": lambda c, i: p(i, c), "255": lambda c, i: 255, "0": lambda c, i: 0}


def expand(raw, fmt, how="replicate"):
    if fmt == "8888":
        return raw >> 16 & 255, raw >> 8 & 255, raw & 255, raw >> 24
    if fmt == "4444":
        m = 17 if how == "replicate" else 16
        return tuple((raw >> n & 15) * m for n in (8, 4, 0, 12))
    up = lambda v, b: v << 8 - b | (v >> 2 * b - 8 if how == "replicate" else 0)    # noqa: E731
    if fmt == "565":
        return up(raw >> 11, 5), up(raw >> 5 & 63, 6), up(raw & 31, 5), 255
    return up(raw >> 10 & 31, 5), up(raw >> 5 & 31, 5), up(raw & 31, 5), 255 * (raw >> 15)


def iterated(s, x, y):
    return [component((v & ~15) + x * (xi & ~15) + y * (yi & ~15)) for v, xi, yi in s["iterators"]]      # the registers hold 24:4


def cases(results):
    for (test, case), recs in load(results).items():
        if test.startswith("rage2_light_") and "setup" in recs:
            path = os.path.join(results, "files", f"{test}_{case}_surface.zlib")
            px = None
            if os.path.exists(path):
                with open(path, "rb") as f:
                    px = struct.unpack("<65536I", zlib.decompress(f.read()))
            s = recs["setup"]["value"]
            s["texel"] = tuple(s["texel"]) if isinstance(s["texel"], list) else s["texel"]
            yield test[len("rage2_light_"):], case, s, px


def bilinear(maps, s, x, y):
    """The filtered colour and the nearest texel's alpha at a pixel."""
    u, v = (s["st_start"] + n * s["st_inc"] for n in (x, y))
    near = maps[(v >> 18 & 255) << 8 | u >> 18 & 255][3]
    u, v = u - (1 << 17), v - (1 << 17)                 # half a texel back
    fu, fv, u, v = u >> 15 & 7, v >> 15 & 7, u >> 18, v >> 18
    a, b, c, d = (maps[(v + j & 255) << 8 | u + i & 255] for j in (0, 1) for i in (0, 1))
    return [lerp(lerp(a[k], c[k], fv), lerp(b[k], d[k], fv), fu) for k in range(3)], near


def analyse(results, t):
    """{(group, case): dict(exact=pixels the rules give, of=pixels, others={candidate: share})}; None without a surface."""
    dt, alias, out = suite(), iic(results), {}
    colours, alphas = colour_rules(t), alpha_rules(t)
    for group, case, s, px in cases(results):
        if px is None:
            out[group, case] = None
            continue
        cntl = s["scale_3d_cntl"]
        fcn, map_aen, mode = cntl >> 22 & 3, cntl >> 30 & 1, cntl >> 11 & 3
        maps, exact, smp = [expand(r, s["format"]) for r in dt.texels(s["texel"], s["format"])], 0, []
        for n, o in enumerate(px):
            x, y = n & 255, n >> 8
            c, ta = bilinear(maps, s, x, y) if cntl & 1 << 25 else (maps[n][:3], maps[n][3])
            *i, ia = iterated(s, x, y)
            got, a = light(t, fcn, map_aen, c, i, ta, ia)
            if mode:
                got = [blended(t, v, s["fog_colour"] >> 16 - 8 * k & 255 if mode == 2 else 0, a, cntl, alias) for k, v in enumerate(got)]
            drawn = [o >> 16 - 8 * k & 255 for k in range(3)]
            exact += list(got) == drawn
            smp.append((c, i, ta, ia, drawn))
        r = out[group, case] = dict(exact=exact, of=len(px), others={})
        if exact < len(px) and mode != 2:
            if mode:
                r["others"] = {f"alpha {name}": sum(d[1] == t[255 << 8 | rule(ta, ia)] for _, _, ta, ia, d in smp) / len(px)
                               for name, rule in alphas.items()}
            else:
                r["others"] = {name: sum(rule(c[k], i[k], ta) == d[k] for c, i, ta, _, d in smp for k in range(3)) / 3 / len(px)
                               for name, rule in colours.items()}
    return out


def report(a):
    rows = []
    for (group, case), r in a.items():
        if r is None:
            rows.append([group, case, "engine stuck", ""])
            continue
        best = sorted(r["others"], key=lambda k: -r["others"][k])[:3]
        rows.append([group, case, "all" if r["exact"] == r["of"] else f"{r['exact']} of {r['of']}",
                     "; ".join(f"{k} {100 * r['others'][k]:.1f}%" for k in best)])
    return table(["group", "case", "pixels exact", "other candidates"], rows) + "\n"


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("results", nargs="+")
    t = products()
    for path in ap.parse_args().results:
        print(f"# {path}\n\n{report(analyse(path, t))}")


if __name__ == "__main__":
    main()
