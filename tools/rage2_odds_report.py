#!/usr/bin/env python3
"""The answers of a device-tests/rage2_odds.py run.

    tools/rage2_odds_report.py RUN...

RUN... are one card's results directories. Shaded draws and lines are drawn again by rage2_render.c, once by each reading of the
open question, the scaler's by rage2_scaler_report.py's model; the tables count the pixels that come out as on the card. The YUV
cases are drawn by the rules fitted to run 20261222-095820: filter first, then convert.
"""
import argparse
import os
import struct
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import rage2_recorded as rec  # noqa: E402
import rage2_scaler_report as sc  # noqa: E402
from rage2_fields_report import load, table  # noqa: E402
from rage2_render import Renderer  # noqa: E402

MIXES = {7: lambda s, d: s, 5: lambda s, d: s ^ d, 3: lambda s, d: d, 0xA: lambda s, d: ~d | s, 1: lambda s, d: 0}


def words(data, dst="8888"):
    return struct.unpack(f"<{len(data) // 4}I" if dst == "8888" else f"<{len(data) // 2}H", data)


def share(a, b):
    right = sum(x == y for x, y in zip(a, b))
    return "all" if right == len(a) else f"{len(a) - right} wrong of {len(a)}"


def steps(values, first):
    """A list as runs: "0x100-0x17f: 255, 0x180-0x1ff: 0"."""
    out, start = [], 0
    for i in range(1, len(values) + 1):
        if i == len(values) or values[i] != values[start]:
            out.append((first + start, first + i - 1, values[start]))
            start = i
    text = ", ".join(f"{a:#x}-{b:#x}: {v}" if a != b else f"{a:#x}: {v}" for a, b, v in out[:8])
    return text + (f", ... ({len(out)} runs)" if len(out) > 8 else "")


# ---------------------------------------------------------------- by group

def ranges(case, renderer):
    pitch, name = case.setup["pitch"], case.name.split("/")[1]
    px, z = words(case.surfaces[0]), words(case.surfaces[1], "z")
    rows = [px[y * pitch:(y + 1) * pitch] for y in range(case.setup["rows"])]
    if name[0] == "z":
        first, by = (0x100, "Z's integer / 0x100") if name == "z" else (0x17F80, "Z's integer")
        return f"{by}: {steps([hex(z[y * pitch]) for y in range(case.setup['rows'])], first)}"
    flat = all(len(set(r)) == 1 for r in rows)
    parts = [f"{c} {steps([r[0] >> s & 255 for r in rows], 0x100)}" for c, s in (("red", 16), ("green", 8), ("blue", 0))]
    same = len({p.split(" ", 1)[1] for p in parts}) == 1
    return (parts[0].replace("red", name if name == "alpha" else "every channel", 1) if same else "; ".join(parts)) + ("" if flat else " (rows not even)")


def mixes(case, renderer):
    s = case.setup
    base, under, card = words(case.redraw(renderer, writes=case.changed(r2D4=0x00070007))[0], s["dst"]), words(case.under(), s["dst"]), words(case.surfaces[0], s["dst"])
    full = 0xFFFFFFFF if s["dst"] == "8888" else 0xFFFF
    applied = [MIXES[s["mix"]](a, b) & full for a, b in zip(base, under)]
    return f"applied: {share(card, applied)}; ignored: {share(card, base)}"


def without_last(case, renderer):
    """The dropped last pixel's place in the picture with it drawn."""
    writes = [(o, v | 0x20 if o == 0x130 else v) for o, v in case.writes]
    full = list(words(case.redraw(renderer, writes=writes)[0], case.setup["dst"]))
    kept, under = words(case.redraw(renderer)[0], case.setup["dst"]), words(case.under(), case.setup["dst"])
    # where the other picture left the background, the pixel is the one left out
    return [u if k == u else f for f, k, u in zip(full, kept, under)]


def lines(case, renderer):
    dst, got = case.setup["dst"], case.redraw(renderer)
    out = [share(words(case.surfaces[0], dst), words(got[0], dst)) + " by the rules known"]
    if case.setup["z"] if "z" in case.setup else 0:
        out.append("Z " + share(words(case.surfaces[1], "z"), words(got[1], "z")))
    if not case.setup.get("last", True):
        out = ["the last pixel adds nothing to the carry: " + share(words(case.surfaces[0], dst), words(got[0], dst)),
               "it does: " + share(words(case.surfaces[0], dst), without_last(case, renderer))]
    return "; ".join(out)


def component(v):
    v = v >> 16 & 511
    return 0 if v >= 0x180 else min(v, 255)


def clamped_z(v):
    v = v >> 12 & 0x1FFFF
    return 0 if v >= 0x18000 else min(v, 0xFFFF)


def scaled(case, c):
    """The scaler's picture by the model: {(x, y): value}."""
    regs = dict(case.writes)
    s = dict(src=(c["width"], c["height"]), pitch=c["width"], fmt="8888", dst="8888", inc=(c["inc"],) * 2, start=(0, 0),
             out=(c["width"], c["height"]), at=(0, 0), cntl=regs[0x1FC], background=0)
    return s, dict(case.uploads)[regs[0x1C0]]


def scaler(case, renderer):
    c, name = case.setup, case.name.split("/")[1]
    w, h = c["width"], c["height"]
    card, z = words(case.surfaces[0]), words(case.surfaces[1], "z")
    s, source = scaled(case, c)
    if c.get("yuv"):
        return yuv(case, source)
    if name.startswith("cl8"):
        palette = c["palette_colours"]
        if name == "cl8_no_bit11":
            seen = sorted({v & 0xFFFFFF for v in card})
            where = [f"entry {palette.index(v):#x}" if v in palette else f"{v:#08x}" for v in seen[:4]]
            return f"{len(seen)} colours: " + ", ".join(where)
        expanded = struct.pack(f"<{len(source)}I", *(palette[i] for i in source))
        want = sc.pixels(s, sc.Source(s, expanded), sc.BEST)
        return "as its palette colours: " + share([card[y * w + x] & 0xFFFFFF for x, y in want], list(want.values()))
    regs = dict(case.writes)
    dirs = c.get("dirs", 3)
    if dirs != 3:
        return backwards(case, struct.unpack(f"<{w * h}I", source), dirs)
    if name.startswith("alpha"):
        px, under, best = struct.unpack(f"<{w * h}I", source), words(case.under()), []
        for text, dx, dy in (("counts", 1, 1), ("doesn't count", 0, 0)):
            want = []
            for y in range(h):
                for x in range(w):
                    a = component(regs[0x3F8] + dx * x * regs[0x3F0] + dy * y * regs[0x3F4])
                    i = y * w + x
                    want.append(sum(min(255, sc.product(px[i] >> k & 255, a) + sc.product(under[i] >> k & 255, 255 - a)) << k for k in (0, 8, 16)))
            best.append(f"the increment {text}: {share([v & 0xFFFFFF for v in card], want)}")
        return "; ".join(best)
    if not any(z):
        return "Z isn't written"
    flat, steps_ = [clamped_z(regs[0x3EC])] * (w * h), []
    for y in range(h):
        steps_ += [clamped_z(regs[0x3EC] + x * regs[0x3E4] + y * regs[0x3E8]) for x in range(w)]
    return f"Z is written; its increment counts: {share(z, steps_)}; doesn't count: {share(z, flat)}"


def backwards(case, px, dirs):
    """Drawn left or up: is the increment added or taken away? The first pixel drawn has the first source pixel and the start."""
    regs, w, h = dict(case.writes), case.setup["width"], case.setup["height"]
    under, out = words(case.under()), []
    for text, sign in (("added at every step", 1), ("taken away", -1), ("doesn't count", 0)):
        colours, z = [0] * (w * h), [0] * (w * h)
        for j in range(h):
            for i in range(w):
                at = (j if dirs & 2 else h - 1 - j) * w + (i if dirs & 1 else w - 1 - i)
                a = component(regs[0x3F8] + sign * (i * regs[0x3F0] + j * regs[0x3F4]))
                z[at] = clamped_z(regs[0x3EC] + sign * (i * regs[0x3E4] + j * regs[0x3E8]))
                s, d = px[j * w + i], under[at]
                colours[at] = sum(min(255, sc.product(s >> k & 255, a) + sc.product(d >> k & 255, 255 - a)) << k for k in (0, 8, 16))
        got, want = (words(case.surfaces[1], "z"), z) if regs[0x14C] & 0x100 else ([v & 0xFFFFFF for v in words(case.surfaces[0])], colours)
        out.append(f"{text}: {share(got, want)}")
    return "the increment, " + "; ".join(out)


def bilinear(get, at, down, filtered):
    """A byte plane at a position with 16 fraction bits, by the scaler's filter."""
    u, v, fu, fv = at >> 16, down >> 16, at >> 12 & 15, down >> 12 & 15
    if not filtered:
        return get(u, v)

    def mix(p, q, f):
        return (p * (16 - f) >> 3) + (q * f >> 3) + 1 >> 1
    return mix(mix(get(u, v), get(u, v + 1), fv), mix(get(u + 1, v), get(u + 1, v + 1), fv), fu)


def rgb(y, u, v):
    """YUV as the scaler converts it."""
    y, u, v = 9 * (min(max(y, 16), 235) - 16) >> 3, min(max(u, 16), 240) - 128, min(max(v, 16), 240) - 128
    r, g, b = y + (25 * v >> 3), y - (25 * u >> 6) - (13 * v >> 4), y + 2 * u
    return sum(min(max(c, 0), 255) << s for c, s in ((r, 16), (g, 8), (b, 0)))


def chroma_walk(regs, w):
    """For each pixel of a row (the pair of chroma, the next one, the fraction). The two pairs are a shift register: whenever
    BLUE_START + x BLUE_X_INC reaches a new pair, the second moves up and the pair after the luma's own is loaded behind it. The
    fraction is BLUE's. Whole pairs in BLUE_START are shifts at the first pixels, one each, and a carry in one of them is lost. Two
    pairs in one step load the luma's own pair into the first; three and more the one before it."""
    now, following, rest, out = 0, 1, regs[0x3E0], []
    pending, rest = rest >> 16, rest & 0xFFFF
    for x in range(w):
        if x:
            rest += regs[0x3D8]
        whole, luma = rest >> 16, regs[0x3C8] + x * regs[0x1F0] >> 17
        if pending or whole:
            now, following = luma if whole == 2 else luma - 1 if whole > 2 else following, luma + 1
        pending, rest = max(pending - 1, 0), rest & 0xFFFF
        out.append((now, following, rest >> 12))
    return out


def yuv_source(case, source, chroma="own", rows="own"):
    """[(Y, U, V) a pixel], filtered but not converted. Bytes U, Y0, V, Y1; format 12 draws the first row all the time. chroma: "own", see
    chroma_walk(), "blue", straight from BLUE_START and BLUE_X_INC, or "luma", half the luma's position. rows: or the one row drawn."""
    c, regs = case.setup, dict(case.writes)
    w, h, cntl = c["width"], c["height"], regs[0x1FC]
    filtered = not cntl >> 8 & 1
    if rows == "own" and regs[0x2D0] >> 28 == 12:
        rows = 0

    def plane(size, byte):
        return lambda u, v: source[min(max(v, 0), h - 1) * w * 2 + min(max(u, 0), w * 2 // size - 1) * size + byte]
    luma, planes, pairs, out = plane(2, 1), (plane(4, 0), plane(4, 2)), chroma_walk(regs, w), []
    for y in range(regs[0x118] & 0x7FFF):
        down = regs[0x1F8] + y * regs[0x1F4] if rows == "own" else rows << 16
        for x in range(w):
            across = regs[0x3C8] + x * regs[0x1F0]
            if chroma == "own":
                now, following, f = pairs[x]
                u, v = (bilinear(lambda i, j, p=p: p((now, following)[i], j), f << 12, down, filtered) for p in planes)
            else:
                at = regs[0x3E0] + x * regs[0x3D8] if chroma == "blue" else across // 2
                u, v = (bilinear(p, at, down, filtered) for p in planes)
            out.append((bilinear(luma, across, down, filtered), u, v))
    return out


def yuv_picture(case, source, chroma="own", rows="own"):
    """The same converted. SCALE_3D_CNTL bit 10: signed chroma."""
    flip = 128 if dict(case.writes)[0x1FC] >> 10 & 1 else 0
    return [rgb(y, u ^ flip, v ^ flip) for y, u, v in yuv_source(case, source, chroma, rows)]


def yuv_texels(case, source):
    """For each pixel the 2 x 2 source pixels it's filtered from, [row][column] of ((Y, U, V), the mask's bit), and (across, down) of the closest.
    The right column has the chroma's second pair. The row below is the same row while the weight down is 0. The bit is the lowest of the
    pair's second luma, but bit 4 of it for an odd pixel in the row below. The closest is the right one only if luma and chroma are both at half
    or more."""
    c, regs = case.setup, dict(case.writes)
    w, h, filtered, out = c["width"], c["height"], not regs[0x1FC] >> 8 & 1, []
    pairs = chroma_walk(regs, w)

    def byte(pair, v, k):
        return source[min(v, h - 1) * w * 2 + min(pair, w // 2 - 1) * 4 + k]
    for y in range(regs[0x118] & 0x7FFF):
        down = regs[0x1F8] + y * regs[0x1F4]
        for x in range(w):
            across, (now, following, f) = regs[0x3C8] + x * regs[0x1F0], pairs[x]
            four = []
            for j in (0, 1):
                v = (down >> 16) + (j if down >> 12 & 15 else 0)
                row = []
                for i, pair in enumerate((now, following)):
                    u = min((across >> 16) + i, w - 1)
                    bit = byte(u >> 1, v, 3) >> (4 if u & 1 and v > down >> 16 else 0) & 1
                    row.append(((byte(u >> 1, v, 1 + 2 * (u & 1)), byte(pair, v, 0), byte(pair, v, 2)), bit))
                four.append(row)
            out.append((four, (across >> 15 & f >> 3 & 1, down >> 15 & 1) if filtered else (0, 0)))
    return out


def yuv(case, source):
    c, regs, name = case.setup, dict(case.writes), case.name.split("/")[1]
    base = yuv_picture(case, source)
    got, under = [v & 0xFFFFFF for v in words(case.surfaces[0])][:len(base)], [v & 0xFFFFFF for v in words(case.under())]
    if name.startswith(("compare", "mask", "map_alpha")):
        filtered, texels = not regs[0x1FC] >> 8 & 1, yuv_texels(case, source)
        if name.startswith("compare"):
            # the source is compared as it is: U, Y, V as red, green, blue
            key, mask, _ = c["compare"]
            any_of_four = filtered and not regs[0x1FC] >> 9 & 1

            def equal(texel):
                y, u, v = texel[0]
                return ((u << 16 | y << 8 | v) ^ key) & mask == 0
            left = [any(equal(q) for row in four for q in row) if any_of_four else equal(four[j][i]) for four, (i, j) in texels]
            base = [d if gone else s for gone, s, d in zip(left, base, under)]
        elif name.startswith("mask"):
            base = [s if four[j][i][1] else d for (four, (i, j)), s, d in zip(texels, base, under)]
        else:
            # the next pixel's, in the row below unless the weight down is 0
            alpha = [255 * four[1 if filtered else 0][1][1] for four, _ in texels]
            base = [sum(min(255, sc.product(s >> k & 255, a) + sc.product(d >> k & 255, 255 - a)) << k for k in (0, 8, 16))
                    for a, s, d in zip(alpha, base, under)]
        return f"by the rules: {share(got, base)}; {sum(a == b for a, b in zip(got, under))} left"
    out = "by the rules: " + share(got, base)
    if "wrong" in out:
        others = {"the chroma straight from BLUE": ("blue", "own"), "the chroma at half the luma's position": ("luma", "own")}
        if c["fmt"] == 12:
            others["the first row at SCALE_VACC"] = ("own", regs[0x1F8] >> 16)
        out += "".join(f"; with {k}: {share(got, yuv_picture(case, source, *v))}" for k, v in others.items())
    return out


def palette(rec_):
    """How many of the entries written through TEX_PALETTE reached the DAC."""
    v = rec_["palette"]["value"]
    want = [(i * 37 & 255, i * 91 & 255, i * 53 & 255) for i in range(256)]
    out = []
    for how, text in (("same_bits", "read with the same DAC_CNTL bits"), ("eight_bit", "read in 8-bit mode")):
        got = [tuple(v[how][3 * i:3 * i + 3]) for i in range(256)]
        exact, six = sum(a == b for a, b in zip(got, want)), sum(a == tuple(x >> 2 for x in b) for a, b in zip(got, want))
        old = sum(a in ((0x55,) * 3, (0x15,) * 3) for a in got)
        out.append(f"{text}: {exact} as written, {six} as their top 6 bits, {old} untouched")
    return "; ".join(out)


GROUPS = {"range": ranges, "mix": mixes, "line": lines, "scaler": scaler, "yuv": scaler}


def report(run):
    out, group, rows = [], None, []

    def flush():
        if rows:
            out.extend([f"## {group}\n", table(["case", "result"], rows), ""])
            rows.clear()
    with Renderer() as renderer:
        for case in rec.read(run, "rage2_odds_"):
            test, name = case.name.split("/")
            if test != group:
                flush()
                group = test
            rows.append([name, "engine stuck" if case.surfaces is None else GROUPS[test](case, renderer)])
    flush()
    group = "palette"
    rows += [[case, palette(r)] for (test, case), r in load(run).items() if test == "rage2_odds_palette" and "palette" in r]
    flush()
    return "\n".join(out)


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("runs", nargs="+")
    for run in ap.parse_args().runs:
        print(f"# {run}\n")
        print(report(run) + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
