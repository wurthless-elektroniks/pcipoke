#!/usr/bin/env python3
"""MAME's renderer against the cards: every case of device-tests/rage2_compare.py and rage2_odds.py, drawn again by the harness.

usage: compare_recorded.py RUN...     one card's results directories
  env HARNESS=harness_san  the sanitizer build

Prints the cases whose surfaces (colour, and Z where the case has it) differ from the card's. The 2D cases go through the harness's
copy of atirage.cpp's dst_pixel(), with atirage_render.h's compare and mixes.
"""
import os, subprocess, sys, tempfile
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
import rage2_recorded  # noqa: E402
VRAM = 4 << 20
EXE = os.path.join(HERE, "build", os.environ.get("HARNESS", "harness"))
DAC_CNTL, TEX_PALETTE = 0x0C4, 0x37C
# a palette entry that changes from boot to boot on the RAGE II+DVD
ASIDE = {"scaler/cl8_no_bit11"}


def draw(case):
    vram = bytearray(VRAM)
    for at, data in case.uploads:
        vram[at:at + len(data)] = data
    s = case.setup
    writes = [(TEX_PALETTE, i << 24 | v) for i, v in enumerate(s.get("palette_colours") or (s.get("palette") if isinstance(s.get("palette"), list) else None) or ())]
    if isinstance(s.get("palette"), int):
        writes.append((DAC_CNTL, s["palette"]))
    with tempfile.TemporaryDirectory() as d:
        stream, out, start = (os.path.join(d, f) for f in ("stream", "out", "start"))
        with open(stream, "wb") as f:
            f.write(b"".join(a.to_bytes(4, "little") + v.to_bytes(4, "little") for a, v in writes + case.writes))
        with open(start, "wb") as f:
            f.write(vram)
        subprocess.run([EXE, stream, out, str(int(case.chip == "IIC")), start], check=True, capture_output=True)
        with open(out, "rb") as f:
            image = f.read()
    return [image[at:at + n] for at, n in case.places]


def main():
    for run in sys.argv[1:]:
        cases = [c for prefix in ("rage2_compare_", "rage2_odds_") for c in rage2_recorded.read(run, prefix) if c.surfaces]
        same = 0
        for c in cases:
            wrong = [sum(a != b for a, b in zip(mine, card)) for mine, card in zip(draw(c), c.surfaces)]
            same += not any(wrong)
            if any(wrong):
                print(f"  {c.name}: bytes that differ, by surface: {wrong}" + (" (an arbitrary palette entry)" if c.name in ASIDE else ""))
        print(f"{run}: {same} of {len(cases)} cases the same as the card")


if __name__ == "__main__":
    main()
