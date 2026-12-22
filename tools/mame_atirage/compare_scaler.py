#!/usr/bin/env python3
"""MAME's front-end scaler against the cards: every case of device-tests/rage2_scaler.py runs, drawn again by the harness.

usage: compare_scaler.py RUN...     one card's results directories
  env HARNESS=harness_san  the sanitizer build
      ATR_FAST=1           MAME's fast carry mode: the error diffusion cases differ, by one step
      ATR_SWAP=1           MAME's byte order: source and surface are swapped on the way in and back

Prints the cases that differ from the card's surface, and the SCALE_VACC a second draw starts from by way of start/again.
"""
import collections, os, struct, subprocess, sys, tempfile, zlib
HERE = os.path.dirname(os.path.abspath(__file__))
TOOLS = os.path.dirname(HERE)
sys.path.insert(0, TOOLS)
from rage2_fields_report import load  # noqa: E402
SURF, ZBUF, SRC, VRAM = 0x200000, 0x280000, 0x300000, 4 << 20
EXE = os.path.join(HERE, "build", os.environ.get("HARNESS", "harness"))
SWAP = os.environ.get("ATR_SWAP") == "1"
# not modelled, see tools/rage2_scaler_report.py
ASIDE = {"edge/width_0", "format/8888_diffused"}


def swapped(data, fmt):
    n = {"8888": 4, "555": 2}.get(fmt) if SWAP else None
    return b"".join(data[i:i + n][::-1] for i in range(0, len(data), n)) if n else data


def draw(c, writes, source, card):
    n = 4 if c["dst"] == "8888" else 2
    vram = bytearray(VRAM)
    size = c["surface"] * c["rows"]
    vram[SURF:SURF + size * n] = swapped(struct.pack("<I", c["background"]) * (size * n // 4), c["dst"])
    vram[ZBUF:ZBUF + size * 2] = (b"\x80\x00" if SWAP and c["dst"] != "565" else b"\x00\x80") * size
    source = swapped(source, c["fmt"])
    vram[SRC:SRC + len(source)] = source
    with tempfile.TemporaryDirectory() as d:
        paths = [os.path.join(d, f) for f in ("stream", "out", "start")]
        for path, data in ((paths[0], writes), (paths[2], vram)):
            with open(path, "wb") as f:
                f.write(data)
        subprocess.run([EXE, paths[0], paths[1], str(card), paths[2]], check=True, capture_output=True)
        with open(paths[1], "rb") as f:
            return swapped(f.read()[SURF:SURF + size * n], c["dst"])


def main():
    for run in sys.argv[1:]:
        same = 0
        for (test, case), recs in load(run).items():
            if not str(test).startswith("rage2_scaler_") or "file surface.zlib" not in recs:
                continue
            name, c, data = f"{test[13:]}/{case}", recs["setup"]["value"], {}
            for what in ("writes", "source", "surface"):
                with open(os.path.join(run, recs[f"file {what}.zlib"]["value"]), "rb") as f:
                    data[what] = zlib.decompress(f.read())
            got = draw(c, data["writes"], data["source"], "4756" in str(recs["setup"].get("device")))
            if got == data["surface"]:
                same += 1
                continue
            fmt = "I" if c["dst"] == "8888" else "H"
            a, b = memoryview(data["surface"]).cast(fmt), memoryview(got).cast(fmt)
            off = [(x, y) for x, y in zip(a, b) if x != y]
            fields = ((16, 8), (8, 8), (0, 8)) if fmt == "I" else ((11, 5), (5, 6), (0, 5)) if c["dst"] == "565" else ((10, 5), (5, 5), (0, 5))
            worst = max(abs((x >> s & (1 << w) - 1) - (y >> s & (1 << w) - 1)) for x, y in off for s, w in fields)
            print(f"  {name}: {len(off)} pixels differ, by up to {worst}" + (" (not modelled)" if name in ASIDE else ""))
        print(f"{run}: {same} cases the same as the card")


if __name__ == "__main__":
    main()
