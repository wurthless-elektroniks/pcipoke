#!/usr/bin/env python3
"""The cards' pictures of a device-tests/rage2_scenes.py run against MAME's.

    tools/rage2_scenes_report.py RUN... [--png DIR]
    tools/rage2_scenes_report.py --find RUN...              what rage2_scenes_find found out about draws the engine gets stuck on
    tools/rage2_scenes_report.py --scenes FILE.scene...     no card: rage2_render.c against MAME, to check a scene file

RUN... are one card's results directories. For every scene and surface: the pixels that differ from MAME's, the largest difference of a
colour channel, and the first few places. With --png, NAME-card.png, NAME-mame.png and NAME-diff.png (differences in white).
"""
import argparse
import base64
import gzip
import json
import os
import struct
import sys
import zlib

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import rage2_recorded as rec  # noqa: E402
from atirage_capture import png  # noqa: E402
from rage2_fields_report import load, table  # noqa: E402
from rage2_render import Renderer, upload, write  # noqa: E402

CHANNELS = {"1555": ((10, 5), (5, 5), (0, 5)), "565": ((11, 5), (5, 6), (0, 5)), "8888": ((16, 8), (8, 8), (0, 8)), "Z": ((0, 16),)}


def values(data, n):
    return struct.unpack(f"<{len(data) // n}{'I' if n == 4 else 'H'}", data)


def rgb(data, s):
    out = bytearray()
    for v in values(data, s["bytes"]):
        out += bytes((v >> at & (1 << bits) - 1) * 255 // ((1 << bits) - 1) for at, bits in CHANNELS[s["format"]])
    row = 3 * s["pitch"]
    return [bytes(out[i:i + row]) for i in range(0, len(out), row)]


def compare(name, surfaces, got, mame, pictures=None):
    """Table rows, one a surface."""
    rows, at = [], 0
    for s, a in zip(surfaces, got):
        b = mame[at:at + s["length"]]
        at += s["length"]
        pairs = [(i, x, y) for i, (x, y) in enumerate(zip(values(a, s["bytes"]), values(b, s["bytes"]))) if x != y]
        worst = max((abs((x >> p & (1 << w) - 1) - (y >> p & (1 << w) - 1)) for _, x, y in pairs for p, w in CHANNELS[s["format"]]), default=0)
        first = ", ".join(f"{i % s['pitch']},{i // s['pitch']}: {x:x} for {y:x}" for i, x, y in pairs[:3])
        rows.append([name, s["what"], f"{len(pairs)} of {len(a) // s['bytes']}", str(worst or ""), first])
        if pictures and s["what"] == "colour":
            os.makedirs(pictures, exist_ok=True)
            png(f"{pictures}/{name}-card.png", rgb(a, s))
            png(f"{pictures}/{name}-mame.png", rgb(b, s))
            off = {i for i, _, _ in pairs}
            png(f"{pictures}/{name}-diff.png", [b"".join(b"\xff" * 3 if y * s["pitch"] + x in off else b"\0" * 3 for x in range(s["pitch"]))
                                                for y in range(s["rows"])])
    return rows


def find(run):
    for (test, case), recs in load(run).items():
        if test != "rage2_scenes_find":
            continue
        differ = recs.get("pixels that differ from MAME", {}).get("value")
        free, steps = recs.get("free"), recs.get("steps")
        if free:
            got = free["value"]
            print(f"## {case}: " + ("went through" if got is None else "only slow" if got["only_slow"] else "stuck") + f"; pixels that differ from MAME: {differ}\n")
            if got:
                print("  registers: " + " ".join(f"{k}={v:x}" for k, v in got["registers"].items()))
                print("  changed in the next 2 s: " + (" ".join(f"{k}={v:x}" for k, v in got["changed_in_2_s"].items()) or "nothing") + "\n")
        elif steps:
            print(f"## {case}: {steps['value']['stuck']} of {steps['value']['kicks']} draws stuck; pixels that differ from MAME: {differ}\n")
            stuck = [r for k, r in sorted(recs.items()) if k.startswith("stuck ")]
            for r in stuck:
                got, state = r["value"], r["state"]
                print(f"  draw {r['kick']} (write {r['write']}){', only slow' if got['only_slow'] else ''}")
                print("    set:       " + " ".join(f"{k}={v:x}" for k, v in sorted(state.items())))
                print("    registers: " + " ".join(f"{k}={v:x}" for k, v in got["registers"].items()))
                print("    changed in the next 2 s: " + (" ".join(f"{k}={v:x}" for k, v in got["changed_in_2_s"].items()) or "nothing"))
                print("    again: " + ", ".join(f"{k} {v}" for k, v in r["tried"].items()) + "\n")


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("runs", nargs="+")
    ap.add_argument("--png")
    ap.add_argument("--scenes", action="store_true")
    ap.add_argument("--find", action="store_true")
    o = ap.parse_args()
    unpack = lambda text: zlib.decompress(base64.b64decode(text))  # noqa: E731
    heads = ["scene", "surface", "pixels that differ from MAME", "by up to", "the first: card for MAME"]
    if o.scenes:
        rows = []
        with Renderer() as renderer:
            for path in o.runs:
                with gzip.open(path, "rt") as f:
                    s = json.load(f)
                stream = b"".join(upload(at, unpack(data)) for at, data in s["uploads"])
                stream += b"".join(write(*w) for w in s["registers"]) + unpack(s["writes"])
                image = renderer.draw(stream=stream, card=s["chip"])
                rows += compare(os.path.basename(path)[:-6], s["surfaces"], [image[p["offset"]:p["offset"] + p["length"]] for p in s["surfaces"]],
                                b"".join(unpack(p["mame"]) for p in s["surfaces"]), o.png)
        print(table(heads[:-1] + ["the first: rage2_render.c for MAME"], rows))
        return 0
    for run in o.runs:
        if o.find:
            print(f"# {run}\n")
            find(run)
            continue
        rows = []
        for c in rec.read(run, "rage2_scenes"):
            name = c.name.strip("/")
            if c.surfaces is None:
                rows.append([name, "engine stuck", "", "", ""])
                continue
            with open(os.path.join(run, c.recs["file mame.zlib"]["value"]), "rb") as f:
                rows += compare(name, c.setup["surfaces"], c.surfaces, zlib.decompress(f.read()), o.png)
        print(f"# {run}\n\n{table(heads, rows)}\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
