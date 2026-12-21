#!/usr/bin/env python3
"""Check the error diffusion rule against the macrun triangles a card drew (device-tests/rage2_macrun.py).

usage: tools/macrun_diffusion.py RUN... [--group G]... [--rules] [--blend BLEND_RUN] [--data DIR]

  RUN...       results directories of rage2_macrun.py runs, whole runs or one card's directory
  --group G    macrun groups (default geom, its opaque cases, and snap)
  --rules      for the first run, also try the rules that don't hold: the carry restarting with every
               triangle, trapezoid or span, and pixels cut by the scissor or failing Z not counted
  --blend BLEND_RUN
               the transparent cases (geom's *_alpha, ONE / INVSRCALPHA) instead of the opaque ones, with the
               product table from a rage2_blend.py run. Triangles that reach far past the screen blend with VRAM
               this tool doesn't know, so the offscreen cases can't come out exact

Draws each case's untextured opaque triangles from the stream's own register values (edges, colours, Z;
macrun_diffusion.c, compiled with $CC or cc) with one carry per channel that is never restarted and that every
pixel of every span adds to, drawn or not, and counts the pixels that come out exactly as on the card. Per case,
the share per run; "exact" is every pixel and nothing drawn on one side only. A run that isn't exact usually
follows the rule up to a point and is off by a constant from there on: the slips described in
device-tests/rage2_dither_carry.py, at different places in every run.
"""
import argparse
import gzip
import json
import os
import shutil
import struct
import subprocess
import sys
import tempfile
import zlib

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, HERE)
from rage2_fields_report import plain, table  # noqa: E402

WIDTH, HEIGHT = 640, 480
RULES = (("never restarted, every pixel counts", 0, 3), ("scissored pixels don't count", 0, 1),
         ("Z-failed pixels don't count", 0, 2), ("neither counts", 0, 0), ("restarted per triangle", 1, 3),
         ("restarted per trapezoid", 2, 3), ("restarted per span", 3, 3))


def surfaces(run, groups):
    """{(group, case): (offset, 640 x 480 x 2 bytes)}: each case's drawn-to 16 bpp surface."""
    recs, files = {}, {}
    want = tuple(f'"macrun_{g}"' for g in groups)
    with open(os.path.join(run, "results.jsonl")) as f:
        for line in f:
            if not any(w in line for w in want):
                continue
            r = json.loads(line)
            key, what = (r["test"][len("macrun_"):], r["case"]), r["what"].split()
            if what[0] == "surface":
                recs.setdefault(key, {})[int(what[1], 16)] = plain(r["value"])
            elif what[0] == "file":
                files[key + (int(what[1].split("_")[0], 16),)] = r["value"]
    out = {}
    for key, by_offset in recs.items():
        # the back buffer the triangles go to, 0x101000 in every stream these groups hold
        rec = by_offset.get(0x101000)
        if not rec or not rec["bbox"] or rec["bytes_per_pixel"] != 2:
            continue
        x0, y0, x1, y1 = rec["bbox"]
        with open(os.path.join(run, files[key + (0x101000,)]), "rb") as f:
            crop = zlib.decompress(f.read())
        data, n = bytearray(WIDTH * HEIGHT * 2), (x1 - x0 + 1) * 2
        for i, y in enumerate(range(y0, y1 + 1)):
            at = (y * WIDTH + x0) * 2
            data[at:at + n] = crop[i * n:(i + 1) * n]
        out[key] = (0x101000, bytes(data))
    return out


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("runs", nargs="+")
    ap.add_argument("--group", action="append")
    ap.add_argument("--rules", action="store_true")
    ap.add_argument("--blend", metavar="BLEND_RUN")
    ap.add_argument("--data", default=os.environ.get("MACRUN_DATA") or os.path.join(ROOT, "device-tests", "data", "macrun_iic"))
    o = ap.parse_args()
    groups = o.group or ["geom", "snap"]
    tmp = tempfile.mkdtemp()
    try:
        exe = os.path.join(tmp, "macrun_diffusion")
        subprocess.run([os.environ.get("CC", "cc"), "-O2", "-o", exe, os.path.join(HERE, "macrun_diffusion.c")], check=True)
        stream, surface = os.path.join(tmp, "stream"), os.path.join(tmp, "surface")
        cards = [surfaces(r, groups) for r in o.runs]
        products = []
        if o.blend:
            from rage2_blend67_report import product_table
            t, _ = product_table(o.blend)
            products = [os.path.join(tmp, "products")]
            with open(products[0], "wb") as f:
                f.write(bytes(t[x, y] for x in range(256) for y in range(256)))

        def draw(case, card, restart, killed):
            with open(surface, "wb") as f:
                f.write(card[1])
            r = subprocess.run([exe, stream, surface, hex(card[0]), str(restart), str(killed)] + products,
                               check=True, capture_output=True, text=True)
            return [int(v) for v in r.stdout.split()]

        rows, exact, anywhere, cases = [], [0] * len(cards), 0, 0
        ran, rules = [0] * len(cards), [[0, 0, 0] for _ in RULES]
        for group in groups:
            with gzip.open(os.path.join(o.data, group + ".jsonl.gz"), "rt") as f:
                streams = [json.loads(line) for line in f]
            for c in streams:
                case = c["id"].split("/", 2)[-1]
                if case.endswith("_alpha") != bool(o.blend) or not any((group, case) in s for s in cards):
                    continue
                with open(stream, "wb") as f:
                    f.write(bytes.fromhex(c["ops"]))
                cells, hits = [], 0
                for i, s in enumerate(cards):
                    if (group, case) not in s:
                        cells.append("-")
                        continue
                    traps, other, coverage, equal, total = draw(case, s[(group, case)], 0, 3)
                    if other or not traps:      # textured, or no triangles: not this tool's
                        cells = None
                        break
                    ok = coverage == 0 and equal == total
                    ran[i] += 1
                    exact[i] += ok
                    hits += ok
                    cells.append("exact" if ok else f"{100 * equal / total:.1f}%" + (f" ({coverage} off)" if coverage else ""))
                    if o.rules and i == 0:
                        for r, (_, restart, killed) in zip(rules, RULES):
                            _, _, coverage, equal, n = draw(case, s[(group, case)], restart, killed)
                            r[0] += coverage == 0 and equal == n
                            r[1] += equal
                            r[2] += n
                if cells is None:
                    continue
                cases += 1
                anywhere += hits > 0
                rows.append([f"{group}/{case}", str(total)] + cells)
        names = [os.path.basename(os.path.abspath(r)) for r in o.runs]
        print(table(["case", "pixels"] + names, rows))
        print(f"\nexact: {', '.join(f'{e} of {n}' for e, n in zip(exact, ran))}; in at least one run {anywhere} of {cases}")
        if o.rules:
            print(f"\n{names[0]}, by rule:\n")
            print(table(["the carry is", "cases exact", "pixels equal"],
                        [[name, f"{r[0]} of {ran[0]}", f"{100 * r[1] / r[2]:.2f}%"] for (name, _, _), r in zip(RULES, rules)]))
    finally:
        shutil.rmtree(tmp)
    return 0


if __name__ == "__main__":
    sys.exit(main())
