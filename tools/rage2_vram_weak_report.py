#!/usr/bin/env python3
"""A device-tests/rage2_vram_weak.py run: one suspect VRAM word (0x305150 on the rig's RAGE II+DVD), against a control.

    tools/rage2_vram_weak_report.py RUN...

RUN... are one card's results directories. For each test, the reads (or copies, or drawn pixels) that came back
other than written, at the suspect word and at the control 256 KB higher. Texture cases are also drawn with
tools/rage2_render.c: "rule" says whether the pixels most draws agree on are the renderer's, and the odd ones are
listed with the bits that differ from the majority.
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

SURF, WIDTH, ROWS, BACKGROUND = 0x200000, 256, 32, 0x00405060


def wrong(counts, value):
    return sum(n for v, n in counts.items() if int(v, 16) != value)


def bits(a, b):
    return ",".join(str(k) for k in range(32) if (a ^ b) >> k & 1)


def report(run, renderer):
    data, out = load(run), []
    rows = []
    for (test, case), recs in sorted(data.items(), key=str):
        if test == "rage2_vram_weak_word" and "word" in recs:
            v = recs["word"]["value"]
            seen = sorted({k for part in ("singles", "blocks", "late") for k in v[part]} - {f"{v['value']:#010x}"})
            rows.append([case, f"{v['address']:#x}", f"{v['value']:#010x}",
                         f"{wrong(v['singles'], v['value'])} / {sum(v['singles'].values())}",
                         f"{wrong(v['blocks'], v['value'])} / {sum(v['blocks'].values())}",
                         f"{wrong(v['late'], v['value'])} / {sum(v['late'].values())}",
                         " ".join(f"{s} (bits {bits(int(s, 16), v['value'])})" for s in seen) or "",
                         " ".join(f"{a}:{n}" for a, n in v["other_words_wrong"].items())])
    if rows:
        out += ["## The CPU alone (aperture reads)\n",
                table(["case", "word", "written", "single reads wrong", "block reads wrong", "after 2 s", "read instead",
                       "other words wrong"], rows), ""]
    rows = []
    for (test, case), recs in sorted(data.items(), key=str):
        if test != "rage2_vram_weak_sweep":
            continue
        for what, rec in recs.items():
            if what.startswith("pass"):
                v = rec["value"]
                rows.append([case, what, f"{v['value']:#010x}", v["wrong"],
                             " ".join(f"{k}:{n}" for k, n in sorted(v["bits"].items())),
                             " ".join(f"{a:#x}={x:#010x}" for a, x in v["listed"][:6])])
    if rows:
        out += ["## All 4 MB, filled by the engine, read by the CPU\n",
                table(["pattern", "", "value", "dwords wrong", "bits wrong (bit:dwords)", "first"], rows), ""]
    rows = []
    for (test, case), recs in sorted(data.items(), key=str):
        if test == "rage2_vram_weak_copy" and "copies" in recs:
            v = recs["copies"]["value"]
            rows.append([case, f"{v['address']:#x}", f"{v['wrong']} / {v['copies']}",
                         " ".join(f"{a}:{n}" for a, n in v["words"].items()),
                         " ".join(f"copy {i}: {a:#x} {x:#010x} (bits {bits(x, y)})" for i, a, x, y in v["listed"][:4])])
    if rows:
        out += ["## Engine copies (32 bpp blit)\n",
                table(["case", "word", "copies wrong", "words wrong (address:copies)", "first"], rows), ""]
    rows = []
    for (test, case), recs in sorted(data.items(), key=str):
        if test != "rage2_vram_weak_texture" or "draws" not in recs:
            continue
        v, files = recs["draws"]["value"], {}
        for name in ("writes", "map", "majority"):
            with open(os.path.join(run, recs[f"file {name}.zlib"]["value"]), "rb") as f:
                files[name] = zlib.decompress(f.read())
        stream = upload(v["base"], files["map"]) + upload(SURF, struct.pack("<I", BACKGROUND) * (WIDTH * ROWS)) + files["writes"]
        image = renderer.draw(stream=stream)
        ours = struct.unpack(f"<{WIDTH * ROWS}I", image[SURF:SURF + WIDTH * ROWS * 4])
        majority = struct.unpack(f"<{WIDTH * ROWS}I", files["majority"])
        rule = sum(a == b for a, b in zip(majority, ours))
        rows.append([case, f"{v['address']:#x}", f"{sum(v['odd_per_draw'])} in {v['draws']} draws",
                     "exact" if rule == len(ours) else f"{rule} / {len(ours)}",
                     " ".join(f"draw {i} ({x},{y}) bits {bits(a, b)}" for i, x, y, a, b in v["listed"][:4])])
    if rows:
        out += ["## Texture fetches (16 x 16 ARGB8888, the word as texel (4, 1); 8,192 pixels a draw)\n",
                table(["case", "word", "pixels unlike the other draws", "majority = rule", "first"], rows), ""]
    return "\n".join(out)


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("runs", nargs="+")
    o = ap.parse_args()
    with Renderer() as renderer:
        for run in o.runs:
            print(f"# {run}\n")
            print(report(run, renderer))
    return 0


if __name__ == "__main__":
    sys.exit(main())
