#!/usr/bin/env python3
"""TEX_BLEND_FCN 1 and 3 on real textures: a device-tests/rage2_trilinear.py run against tools/rage2_render.c.

    tools/rage2_trilinear_report.py RUN... [--bands]

RUN... are one card's results directories. Each case is drawn again from the register writes and maps it saved (and the
noise past the maps, for cases that have it), and compared pixel for pixel. "Outside": pixels that read a texel past their
level's texels, where a map's short side has run out; only a case with the noise past its maps knows what they read.
--bands: for cases that aren't exact, the share right in each band (steps from 0.55 to 100 texels a pixel) or, for ramps,
in each sixteenth of the width.

The rules (run 20261221-150805, both cards; written up in yosemite-slop atirage/rage2dvd-hardware.md, "Texturing: filtering
and blending between levels"): magnified, TEX_BLEND_FCN 2 and 3 write nothing without BILINEAR_TEX_EN; FCN 1 point samples
both levels, and takes alpha and mask from level L + 1 while its weight is above 0; FCN 3 filters level L and its weight
(0 while magnified) is the alpha everything but a decal's own weighting gets, the blender's under the mask included; the mask
reads the lowest bit of the texel's alpha; past a short side the 4-bit exponents go through a decoder right only for 0 to
10 (rage2_render.c, shifts()).
"""
import argparse
import os
import random
import struct
import sys
import zlib

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
from rage2_fields_report import load, table  # noqa: E402
from rage2_render import Renderer, upload, write  # noqa: E402

SURF, TEX, WIDTH = 0x200000, 0x300000, 256
PALETTE = [i << 16 | (255 - i) << 8 | i ^ 0x5A for i in range(256)]         # as the suite loads it


def stream(s, files):
    n = 4 if s["dst"] == "8888" else 2
    out = b""
    if s.get("fill"):
        seed, size = s["fill"]
        out += upload(TEX, random.Random(seed).randbytes(size))
    out += upload(TEX, files["maps"]) + upload(SURF, struct.pack("<I", s["background"]) * (WIDTH * s["rows"] * n // 4))
    if s["format"] == "cl8":
        out += b"".join(write(0x37C, i << 24 | rgb) for i, rgb in enumerate(PALETTE))
    return out + files["writes"]


def analyse(run):
    out = {}
    with Renderer() as renderer:
        for (test, case), recs in load(run).items():
            if not str(test).startswith("rage2_trilinear") or "setup" not in recs:
                continue
            s = recs["setup"]["value"]
            if "file surface.zlib" not in recs:
                out[test, case] = dict(setup=s, stuck=True)
                continue
            files = {}
            for name in ("writes", "maps", "surface"):
                with open(os.path.join(run, recs[f"file {name}.zlib"]["value"]), "rb") as f:
                    files[name] = zlib.decompress(f.read())
            card = memoryview(files["surface"]).cast("I" if s["dst"] == "8888" else "H")
            kind = "IIC" if "1002:4756" in str(recs["setup"].get("device")) else "II+DVD"
            image = renderer.draw(stream=stream(s, files), card=kind)
            ours = memoryview(image[SURF:SURF + len(files["surface"])]).cast(card.format)
            right = [a == b for a, b in zip(card, ours)]
            out[test, case] = dict(setup=s, stuck=False, of=len(card), right=sum(right), map=right, outside=renderer.outside,
                                   known=bool(s.get("fill")))
    return out


def shares(r):
    rows = r["setup"]["rows"]
    if r["setup"]["ramp"] is None:
        size = WIDTH * r["setup"]["band"]
        parts = [r["map"][i:i + size] for i in range(0, WIDTH * rows, size)]
    else:
        parts = [[r["map"][y * WIDTH + x] for y in range(rows) for x in range(i, i + 16)] for i in range(0, WIDTH, 16)]
    return " ".join(f"{100 * sum(p) // len(p)}" for p in parts)


def report(results, bands=False):
    rows = []
    for (test, case), r in results.items():
        name = f"{test[len('rage2_trilinear_'):]}/{case}"
        if r["stuck"]:
            rows.append([name, "stuck", "", ""])
            continue
        outside = f"{r['outside']}{'' if r['known'] or not r['outside'] else ' (unknown memory)'}" if r["outside"] else ""
        rows.append([name, f"{r['right']} / {r['of']}", "exact" if r["right"] == r["of"] else f"{100 * r['right'] / r['of']:.1f}%",
                     outside])
    done = [r for r in results.values() if not r["stuck"]]
    out = [table(["case", "pixels right", "", "outside"], rows), "",
           f"exact: {sum(r['right'] == r['of'] for r in done)} of {len(done)}"]
    if bands:
        out += ["", "% right in each band or sixteenth:"]
        out += [f"  {test[len('rage2_trilinear_'):]}/{case}: {shares(r)}" for (test, case), r in results.items()
                if not r["stuck"] and r["right"] < r["of"]]
    return "\n".join(out)


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("runs", nargs="+")
    ap.add_argument("--bands", action="store_true")
    o = ap.parse_args()
    for run in o.runs:
        print(f"## {run}\n")
        print(report(analyse(run), o.bands) + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
