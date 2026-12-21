#!/usr/bin/env python3
"""Crossed trapezoid rows with the scissor left of 0 and past the pitch: a device-tests/rage2_crossed.py run against
tools/rage2_render.c.

    tools/rage2_crossed_report.py RUN... [--rows CASE]

RUN... are one card's results directories. Each case is drawn again from its register writes over the same background,
and every pixel of the 48 rows (and of the Z buffer, where written) compared. "Drawn outside its rows": pixels changed
from the background in rows other than the three the trapezoid covers, which is where a pixel at negative X or past the
pitch lands; for the card and for the renderer. --rows CASE: the first differing pixels of a case, with what each was.
"""
import argparse
import os
import struct
import sys
import zlib

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
from rage2_fields_report import load, table  # noqa: E402
from rage2_render import Renderer, upload  # noqa: E402

SURF, ZBUF = 0x200000, 0x280000


def analyse(run, renderer):
    out = {}
    for (test, case), recs in sorted(load(run).items(), key=str):
        if not str(test).startswith("rage2_crossed") or "setup" not in recs:
            continue
        s = recs["setup"]["value"]
        if "file surface.zlib" not in recs:
            out[case] = dict(setup=s, stuck=True)
            continue
        files = {}
        for name in ("writes", "surface", "z"):
            if f"file {name}.zlib" in recs:
                with open(os.path.join(run, recs[f"file {name}.zlib"]["value"]), "rb") as f:
                    files[name] = zlib.decompress(f.read())
        n, pitch, rows = (4 if s["format"] == "8888" else 2), s["pitch"], s["rows"]
        stream = upload(SURF, struct.pack("<I", s["background"]) * (pitch * rows * n // 4))
        if s["z"]:
            stream += upload(ZBUF, struct.pack("<I", s["z_background"]) * (pitch * rows // 2))
        image = renderer.draw(stream=stream + files["writes"], card="IIC" if "1002:4756" in str(recs["setup"].get("device")) else "II+DVD")
        code = "I" if n == 4 else "H"
        back = s["background"] & (0xFFFFFFFF if n == 4 else 0xFFFF)
        r = dict(setup=s, stuck=False, surfaces={})
        for name, at, size, c, bg in (("colour", SURF, n, code, back), ("Z", ZBUF, 2, "H", (s["z_background"] or 0) & 0xFFFF)):
            if name == "Z" and not s["z"]:
                continue
            card = memoryview(files["surface" if name == "colour" else "z"]).cast(c)
            ours = memoryview(image[at:at + pitch * rows * size]).cast(c)
            own = lambda y: s["y0"] <= y < s["y0"] + s["drawn"]          # noqa: E731
            outside = [sum(1 for i, v in enumerate(px) if v != bg and not own(i // pitch)) for px in (card, ours)]
            diff = [(i % pitch, i // pitch, a, b) for i, (a, b) in enumerate(zip(card, ours)) if a != b]
            r["surfaces"][name] = dict(of=len(card), diff=diff, outside=outside)
        out[case] = r
    return out


def report(results, rows_of=None):
    lines = []
    for case, r in results.items():
        if r["stuck"]:
            lines.append([case, "stuck", "", "", ""])
            continue
        g = r["setup"]
        what = f"lead {g['lead']}, trail {g['trail']}, {'→' if g['fill_right'] else '←'}, scissor {g['scissor'][0]}..{g['scissor'][1]}"
        for name, sf in r["surfaces"].items():
            right = sf["of"] - len(sf["diff"])
            lines.append([case if name == "colour" else "", what if name == "colour" else "", name,
                          "exact" if not sf["diff"] else f"{right} / {sf['of']}", f"{sf['outside'][0]} / {sf['outside'][1]}"])
    out = [table(["case", "geometry", "", "pixels right", "drawn outside its rows: card / renderer"], lines)]
    done = [r for r in results.values() if not r["stuck"]]
    out.append(f"\nexact: {sum(all(not sf['diff'] for sf in r['surfaces'].values()) for r in done)} of {len(done)}")
    if rows_of and rows_of in results:
        for name, sf in results[rows_of]["surfaces"].items():
            out.append(f"\n{rows_of}, {name}: x, y, card, renderer")
            out += [f"  {x:4d} {y:3d}  {a:#010x} {b:#010x}" for x, y, a, b in sf["diff"][:40]]
    return "\n".join(out)


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("runs", nargs="+")
    ap.add_argument("--rows")
    o = ap.parse_args()
    with Renderer() as renderer:
        for run in o.runs:
            print(f"## {run}\n")
            print(report(analyse(run, renderer), o.rows) + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
