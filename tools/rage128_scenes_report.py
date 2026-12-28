#!/usr/bin/env python3
"""The card's pictures from a device-tests/rage128_scenes.py run against MAME's.

    tools/rage128_scenes_report.py RUN... [--png DIR] [--scenes DIR]

For each picture and surface: how many pixels are the same, one level apart in some colour channel, up to eight, or more. "one side"
counts pixels that only one side drew, going by the Z buffer, where the value found most often counts as cleared. "undrawn" counts
pixels the card left as they were: the second time the surfaces start out inverted, and these still are, so being the same says nothing.
"elsewhere" is VRAM outside the surfaces 3D drew to. With --png, for each surface NAME-SURFACE-card.png, -mame.png and -diff.png: dark grey one level apart,
blue up to eight, red more, white for a pixel that only one side drew.
"""
import argparse
import collections
import json
import os
import sys
import zlib

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import rage128_capture as cap  # noqa: E402
from atirage_capture import png  # noqa: E402
from rage2_fields_report import table  # noqa: E402

CHANNELS = {3: ((10, 31), (5, 31), (0, 31)), 4: ((11, 31), (5, 63), (0, 31)), 6: ((16, 255), (8, 255), (0, 255)), 5: ((16, 255), (8, 255), (0, 255)),
            15: ((8, 15), (4, 15), (0, 15))}
ALPHA = {3: (15, 1), 6: (24, 255), 15: (12, 15)}


def values(data, s, z, rows, columns):
    """The surface as a list, without what's right of the scissor."""
    n = (2, 4, 4, 4)[s[2]] if z else cap.FORMATS[s[2]][1]
    out = []
    for y in range(rows):
        row = b"".join(data[at:at + k] for at, k in cap.line_parts(s, n, y, columns))
        out += memoryview(row).cast("H" if n == 2 else "I").tolist() if n in (2, 4) else [int.from_bytes(row[i:i + n], "little") for i in range(0, len(row), n)]
    return out


def split_z(vs, code):
    """(depth, stencil) lists."""
    if code == 1:
        return [v & 0xFFFFFF for v in vs], [v >> 24 for v in vs]
    return ([v >> 8 for v in vs] if code == 2 else vs), None


def apart(a, b, channels):
    return max(abs((a >> k & m) - (b >> k & m)) for k, m in channels)


def bands(differences):
    n = collections.Counter(0 if d == 0 else 1 if d == 1 else 8 if d <= 8 else 9 for d in differences)
    return [n[0], n[1], n[8], n[9]]


def compare(name, c, card, pictures=None, again=None):
    """card, again: VRAM as the card had it after the first and the second time."""
    swaps = cap.tile_swaps(c)
    card, again = cap.swap_tiles(card, swaps), cap.swap_tiles(again, swaps) if again else None
    mame, found = c.images[cap.AT_END], cap.surfaces(c)
    rows, one_sided = [], {}
    size = None
    for what, s, z, h, w in found:
        if z:
            a, b = (split_z(values(d, s, True, h, w), s[2])[0] for d in (card, mame))
            clear = collections.Counter(b).most_common(1)[0][0]
            one_sided[h, w] = [(x == clear) != (y == clear) for x, y in zip(a, b)]
    notes, seen = [], bytearray(len(mame))
    for what, s, z, h, w in found:
        a, b = values(card, s, z, h, w), values(mame, s, z, h, w)
        total, only, undrawn = h * w, one_sided.get((h, w)), ""
        if again:
            second, start = values(again, s, z, h, w), values(cap.inverted(c), s, z, h, w)
            undrawn = sum(x == y for x, y in zip(second, start))
            other = sum(x != y != k for x, y, k in zip(a, second, start))
            if other:
                notes.append(f"{name}: {other} pixels of {what} {s[0]:06x} came out differently over the inverted surfaces")
        n = (2, 4, 4, 4)[s[2]] if z else cap.FORMATS[s[2]][1]
        area = s[1] * n * (h + 15 & ~15 if s[3] else h)
        seen[s[0]:s[0] + area] = b"\1" * area
        parts = []
        if z:
            (za, sa), (zb, sb) = split_z(a, s[2]), split_z(b, s[2])
            parts.append(("Z", [abs(x - y) for x, y in zip(za, zb)]))
            if sa:
                parts.append(("stencil", [abs(x - y) for x, y in zip(sa, sb)]))
        else:
            parts.append(("colour", [apart(x, y, CHANNELS[s[2]]) if x != y else 0 for x, y in zip(a, b)]))
            if s[2] in ALPHA:
                parts.append(("alpha", [apart(x, y, (ALPHA[s[2]],)) if x != y else 0 for x, y in zip(a, b)]))
        for label, d in parts:
            rows.append([name, f"{label} {s[0]:06x}", str(total), *(f"{k} ({100 * k / total:.2f}%)" for k in bands(d)),
                         str(sum(only)) if only and label in ("Z", "colour") else "", str(undrawn) if label in ("Z", "colour") else "", str(max(d))])
        if pictures:
            stem, d = os.path.join(pictures, f"{name}-{what}-{s[0]:06x}"), parts[0][1]
            for side, data in (("card", card), ("mame", mame)):
                png(f"{stem}-{side}.png", [r[:3 * w] for r in cap.picture(data, s, h, z)])
            shade = {0: b"\0\0\0", 1: b"\x38\x38\x38", 8: b"\x40\x70\xff", 9: b"\xff\x30\x20"}
            cells = [b"\xff\xff\xff" if only and only[i] else shade[0 if v == 0 else 1 if v == 1 else 8 if v <= 8 else 9] for i, v in enumerate(d)]
            png(f"{stem}-diff.png", [b"".join(cells[y * w:(y + 1) * w]) for y in range(h)])
    where = [i >> 12 for i, (x, y) in enumerate(zip(card, mame)) if x != y and not seen[i]] if card != mame else []
    pages = sorted(set(where))
    notes.append(f"{name}: {len(where)} bytes differ elsewhere" + (f", in {len(pages)} pages of 4 KB from {pages[0] << 12:#x} to {pages[-1] << 12:#x}" if pages else ""))
    return rows, notes


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("run", nargs="+")
    p.add_argument("--png")
    p.add_argument("--scenes", default=os.environ.get("RAGE128_SCENES") or os.path.join(os.path.dirname(HERE), "results", "scenes"))
    a = p.parse_args()
    if a.png:
        os.makedirs(a.png, exist_ok=True)
    rows, notes = [], []
    for run in a.run:
        with open(os.path.join(run, "results.jsonl")) as f:
            found = [r for r in map(json.loads, f) if r["test"] == "r128_scenes"]
        for r in found:
            if r["what"] != "file vram.zlib":
                continue
            with open(os.path.join(run, r["value"]), "rb") as f:
                card = zlib.decompress(f.read())
            second = next((q["value"] for q in found if q["what"] == "file vram-again.zlib" and q["case"] == r["case"]), None)
            again = None
            if second:
                with open(os.path.join(run, second), "rb") as f:
                    again = zlib.decompress(f.read())
            more = compare(r["case"], cap.Capture(os.path.join(a.scenes, r["case"] + ".r128cap")), card, a.png, again)
            rows += more[0]
            notes += more[1]
    print(table(["picture", "surface", "pixels", "same", "1 apart", "2 to 8", "more", "one side", "undrawn", "largest"], rows))
    print("\n" + "\n".join(notes))


if __name__ == "__main__":
    main()
