#!/usr/bin/env python3
"""Look into a 3D capture from MAME's rage128 device: one picture (the "3D capture" switch in the machine configuration; rage128_capture.h).

    tools/rage128_capture.py info CAPTURE...           what's in it: surfaces, 3D modes, textures, 2D work, and anything a replay has to mind
    tools/rage128_capture.py draws CAPTURE             the draws one by one
    tools/rage128_capture.py image CAPTURE OUT.png [--before] [--z] [--surface HEX]
                                                       the picture as MAME drew it, or what was there before

A surface is named by its offset in VRAM; without one, the last that 3D drew to. A capture has VRAM and the registers from before and after the
picture, and everything in between that draws. It holds the program's textures, so it isn't something to publish.
"""
import argparse
import collections
import os
import struct
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
from atirage_capture import png  # noqa: E402
from rage2_fields_report import table  # noqa: E402

MAGIC, VERSIONS = 0x38323152, (1, 2)   # 2: MAME has tiles where the card does; 1: row by row
REG, CREG, VRAM, PACKET, DRAW, TEXTURE, FRAME, BLOCK = range(8)
REGS, PALETTE, MISC, IMAGE, AT_END = 0, 1, 2, 3, 16
SYSTEM = 0x02000000                     # card addresses from here on are system memory

FPU, SCALE, SETUP, SOLID = 0x71C, 0x1A00, 0x1BC4, 0x1BC8
DST_C, GMC_C, Z_OFFSET, Z_PITCH, Z_STEN, TEX_CNTL, MISC_3D = 0x1C80, 0x1C84, 0x1C90, 0x1C94, 0x1C98, 0x1C9C, 0x1CA0
PRIM_CNTL, PRIM_COMBINE, TEX_SIZE, PRIM_OFFSET, SEC_CNTL, SEC_COMBINE, SEC_OFFSET = 0x1CB0, 0x1CB4, 0x1CB8, 0x1CBC, 0x1D00, 0x1D04, 0x1D08
WINDOW, AUX_SC_CNTL, PLANE_MASK = 0x1BCC, 0x1660, 0x1D44
INVERT = bytes(range(255, -1, -1))
FN_ON = 2 << 8                          # MISC_3D_STATE_CNTL_REG SCALE_3D_FN: texture and shade

FORMATS = {2: ("8", 1), 3: ("1555", 2), 4: ("565", 2), 5: ("888", 3), 6: ("8888", 4), 15: ("4444", 2)}
TEXELS = {0: ("VQ", 0), 1: ("CI4", 8), 2: ("CI8", 8), 3: ("1555", 16), 4: ("565", 16), 5: ("888", 24), 6: ("8888", 32), 7: ("332", 8), 8: ("Y8", 8),
          9: ("RGB8", 8), 10: ("CI16", 16), 11: ("VYUY", 16), 12: ("YVYU", 16), 13: ("AI88", 16), 14: ("AYUV", 32), 15: ("4444", 16)}
PRIMS = {1: "points", 2: "lines", 3: "line strip", 4: "triangles", 5: "fan", 6: "strip", 7: "triangles (7)"}
TESTS = ("never", "<", "<=", "==", ">=", ">", "!=", "always")
FACTORS = ("0", "1", "src", "1-src", "a", "1-a", "da", "1-da", "dst", "1-dst", "saturate", "both a", "both 1-a", "13", "14", "15")
COMBINES = ("off", "copy", "copy input", "modulate", "modulate x2", "modulate x4", "add", "add signed", "blend a", "blend tex a", "blend const a",
            "premult", "blend prev", "premult inv", "add signed x2", "blend const")
FILTERS = ("nearest", "linear", "nearest, nearest level", "linear, nearest level", "nearest, 2 levels", "trilinear", "6", "7")
PACKETS = {0x10: "NOP", 0x11: "PAINT", 0x12: "BITBLT", 0x13: "SMALL_TEXT", 0x14: "HOSTDATA_BLT", 0x15: "POLYLINE", 0x16: "SCALING",
           0x17: "TRANS_SCALING", 0x18: "POLYSCANLINES", 0x19: "NEXT_CHAR", 0x1A: "PAINT_MULTI", 0x1B: "BITBLT_MULTI", 0x1C: "TRANS_BITBLT",
           0x1D: "PLY_NEXTSCAN", 0x1E: "SET_SCISSORS", 0x1F: "SET_MODE_24BPP", 0x2C: "LOAD_PALETTE", 0x2D: "PURGE"}


class Capture:
    """records: (kind, value, ...) in the order of rage128_capture.h: REG (offset, mask, data), CREG (offset, data), VRAM (offset, mask, data),
    PACKET (header, payload), DRAW (from a vertex buffer, payload), TEXTURE (address, data), FRAME (number, us). blocks: {number: words}.
    Tiles are row by row in the images and VRAM records, whatever the version of the file."""

    def __init__(self, path):
        with open(path, "rb") as f:
            data = f.read()
        if len(data) < 32 or len(data) & 3:
            raise ValueError(f"{path}: cut short ({len(data)} bytes)")
        magic, version, self.device, self.vram_size, whole, self.draw_count = struct.unpack_from("<6I", data)
        if magic != MAGIC or version not in VERSIONS:
            raise ValueError(f"{path}: not a Rage 128 capture this tool knows (magic {magic:#x}, version {version})")
        self.whole, self.records, self.blocks, self.images = bool(whole), [], {}, {}
        w = memoryview(data).cast("I") if sys.byteorder == "little" else struct.unpack(f"<{len(data) // 4}I", data)
        at, end = 8, len(w)

        def words(n):
            nonlocal at
            if at + n > end:
                raise ValueError(f"{path}: ends inside a record")
            at += n
            return w[at - n:at]

        while at < end:
            head, = words(1)
            kind, value = head >> 28, head & 0xFFFFFFF
            if kind in (REG, VRAM):
                self.records.append((kind, value, *words(2)))
            elif kind in (CREG, FRAME):
                self.records.append((kind, value, *words(1)))
            elif kind in (PACKET, DRAW, TEXTURE):
                first, = words(1)
                self.records.append((kind, first, list(words(value))))
            elif kind == BLOCK:
                n, = words(1)
                body = words(n)
                if value & 15 == IMAGE:
                    self.images[value & AT_END] = bytes(body)
                else:
                    self.blocks[value] = list(body)
            else:
                raise ValueError(f"{path}: unknown record {head:#x}")
        for n in (0, AT_END):
            if n not in self.images or len(self.images[n]) != self.vram_size or any(n + b not in self.blocks for b in (REGS, PALETTE, MISC)):
                raise ValueError(f"{path}: the state {'after' if n else 'before'} the picture is missing")
        if version == 2:
            self.untile()

    def untile(self):
        """Put tiles row by row, as in version 1. Left alone if that can't be done: tile_swaps() then says why again."""
        try:
            swaps = tile_swaps(self)
        except ValueError:
            return
        self.images = {n: swap_tiles(image, swaps) for n, image in self.images.items()}
        self.records = [(VRAM, swaps.get(r[1] >> 10, r[1] >> 10) << 10 | r[1] & 1023, *r[2:]) if r[0] == VRAM else r for r in self.records]

    def states(self):
        """(record number, record, registers) for each draw; the registers are the same dict every time."""
        regs = {4 * i: v for i, v in enumerate(self.blocks[REGS])}
        for i, r in enumerate(self.records):
            if r[0] == REG:
                regs[r[1]] = regs.get(r[1], 0) & ~r[2] | r[3] & r[2]
            elif r[0] == CREG:
                regs[r[1]] = r[2]
            elif r[0] == PACKET and r[1] >> 8 & 0x7F == 0x2C:
                regs[MISC_3D] = 0x100
            elif r[0] == DRAW:
                yield i, r, regs


# ------------------------------------------------------------ what a draw does

def colour_surface(regs):
    """(offset, pitch in pixels, format code, tiled)."""
    v = regs[DST_C]
    return (v & 0x1FFFFF) << 5, (v >> 21 & 0x3FF) * 8, regs[GMC_C] >> 8 & 15, v >> 31


def z_surface(regs):
    """(offset, pitch in pixels, width code, tiled), or None if neither tested nor written."""
    if not regs[TEX_CNTL] & 3:
        return None
    return regs[Z_OFFSET] & 0x3FFFFFF, (regs[Z_PITCH] & 0x3FF) * 8, regs[Z_STEN] >> 1 & 3, regs[Z_PITCH] >> 16 & 1


def surfaces(c):
    """[(name, surface, is Z, rows, columns)] that 3D drew to, colour first."""
    out = {}
    for _, _, regs in c.states():
        corner = regs[0x1C8C]
        for z in (False, True):
            s = z_surface(regs) if z else colour_surface(regs)
            if s:
                rows, columns = out.get((z, s), (0, 0))
                out[z, s] = max(rows, min((corner >> 16 & 0x3FFF) + 1, 2048)), max(columns, min((corner & 0x3FFF) + 1, s[1]))
    return [("Z" if z else "colour", s, z, *size) for (z, s), size in sorted(out.items())]


def line_parts(surface, size, y, columns):
    """[(address, bytes)] of a line's first columns pixels of size bytes, as MAME has it in VRAM."""
    offset, pitch, _, tiled = surface
    row, n = pitch * size, columns * size
    if not tiled:
        return [(offset + y * row, n)]
    return [(offset + tile_offset(xb, y, row), min(64, n - xb)) for xb in range(0, n, 64)]


def inverted(c):
    """VRAM from before the picture with every pixel inverted that 3D could draw to."""
    out = bytearray(c.images[0])
    for _, s, z, rows, columns in surfaces(c):
        for y in range(rows):
            for at, n in line_parts(s, (2, 4, 4, 4)[s[2]] if z else FORMATS[s[2]][1], y, columns):
                out[at:at + n] = bytes(out[at:at + n]).translate(INVERT)
    return bytes(out)


def tile_swaps(c):
    """{1 KB tile in MAME's VRAM: where the card has it}, for the tiled surfaces 3D uses. The card swaps the tiles of every
    other row, by how pitch and base are aligned; measured with the 2D engine (device-tests/rage128_2d_tile.py)."""
    found = set()
    for _, s, z, rows, columns in surfaces(c):
        if s[3]:
            found.add((s[0], s[1] * ((2, 4, 4, 4)[s[2]] if z else FORMATS[s[2]][1]), rows))
    for _, _, regs in c.states():
        for unit, fmt, _, height, offsets, _ in textures(regs):
            if any(o >> 30 for o in offsets):
                if len(offsets) > 1:
                    raise ValueError("a tiled texture with mipmaps")
                pitch = regs[TEX_SIZE] >> 16 * unit & 15
                found.add((offsets[0] & 0x3FFFFFF, (TEXELS[fmt][1] << pitch) >> 3, height))
    out = {}
    for base, pitch, rows in found:
        if pitch % 64:
            raise ValueError(f"a tiled surface with a pitch of {pitch} bytes")
        across, first = pitch // 64, base // 1024
        k = 0 if base % 1024 else min((n & -n).bit_length() - 1 if n else 64 for n in (across, first))
        for row in range((rows + 15) // 16):
            for tile in range(first + row * across, first + (row + 1) * across + (base % 1024 > 0)):
                to = tile ^ (0 if k == 0 or not row & 1 else 1 if k < 3 else 5)
                if out.setdefault(tile, to) != to:
                    raise ValueError("tiled surfaces that overlap")
    out = {a: b for a, b in out.items() if a != b}
    if set(out) != set(out.values()):
        raise ValueError("tiles swapped with others outside their surface")
    return out


def swap_tiles(image, swaps):
    """MAME's VRAM to the card's or back; the swaps go both ways."""
    out = bytearray(image)
    for a, b in swaps.items():
        out[b * 1024:b * 1024 + 1024] = image[a * 1024:a * 1024 + 1024]
    return bytes(out)


def textures(regs):
    """[(unit, format code, width, height, [offsets the filter can reach], control)] of the units switched on."""
    out = []
    for unit, bit, cntl, first in ((0, 4, PRIM_CNTL, PRIM_OFFSET), (1, 5, SEC_CNTL, SEC_OFFSET)):
        if not regs[TEX_CNTL] >> bit & 1:
            continue
        c, size = regs[cntl], regs[TEX_SIZE] >> 16 * unit & 0xFFFF
        top = min(max((size >> 4 & 15) - (size >> 12), 0), 10)
        mips = not c >> 7 & 1 and (c >> 1 & 7) >= 2
        out.append((unit, c >> 16 & 15, 1 << (size & 15), 1 << (size >> 8 & 15), [regs[first + 4 * s] for s in range(0 if mips else top, top + 1)][::-1], c))
    return out


def mode(regs):
    """The 3D state in words, without surfaces and textures."""
    t, m, s, z, f = regs[TEX_CNTL], regs[MISC_3D], regs[SCALE], regs[Z_STEN], regs[FPU]
    out = [("solid", "flat", "Gouraud", "Gouraud")[f >> 5 & 3]]
    for unit, fmt, _, _, _, c in textures(regs):
        comb = regs[SEC_COMBINE if unit else PRIM_COMBINE]
        flt = FILTERS[c >> 1 & 7] if not c >> 7 & 1 else "linear" if c >> 1 & 1 else "nearest"
        mag = "linear" if c >> 4 & 1 else "nearest"
        out.append(f"{'2nd ' if unit else ''}{TEXELS[fmt][0]} {flt if flt == mag else f'{flt}/{mag}'}, {COMBINES[comb & 15]}, "
                   f"a {COMBINES[comb >> 14 & 15]}{', affine' if not unit and c >> 14 & 1 else ''}")
    if t >> 11 & 1:
        out.append("specular")
    if t >> 7 & 1:
        out.append("table fog" if (m | s) >> 14 & 1 else "vertex fog")
    if t >> 10 & 1:
        out.append(f"alpha {TESTS[m >> 24 & 7]} {m & 255}")
    if t >> 13 & 1:
        out.append("alpha mask")
    if t >> 12 & 1:
        out.append("chroma key")
    if m >> 30:
        out.append(f"colour key {m >> 30}")
    if t >> 9 & 1:
        out.append(f"blend {FACTORS[m >> 16 & 15]}, {FACTORS[m >> 20 & 15]}" + (f" fn {m >> 12 & 3}" if m >> 12 & 3 else ""))
    if t >> 8 & 1:
        out.append("dither, " + ("table" if s >> 1 & 1 else "diffusion"))
    if t & 1:
        out.append(f"Z {TESTS[z >> 4 & 7]}")
    if t & 2:
        out.append("Z write")
    if t >> 3 & 1:
        out.append("stencil")
    if t >> 14 & 0x7F:
        out.append(f"light {t >> 14 & 0x7F:#x}")
    if regs[GMC_C] >> 4 & 15 == 9:
        out.append("stipple")
    return "; ".join(out)


SIZES = (1, 3, 1, 1, 3, 1, 1, 2, 2, 1)  # dwords of each vertex format bit


def vertices(payload):
    """[(x, y)] of a DRAW's vertices."""
    n = 3 + sum(k for i, k in enumerate(SIZES) if payload[0] >> i & 1)
    raw = struct.pack(f"<{len(payload)}I", *payload)
    return [struct.unpack_from("<2f", raw, 8 + 4 * n * i) for i in range(payload[1] >> 16)]


def triangles(prim, vs):
    n = len(vs)
    if prim in (4, 7):
        return [vs[i:i + 3] for i in range(0, n - 2, 3)]
    if prim == 5:
        return [[vs[0], vs[i], vs[i + 1]] for i in range(1, n - 1)]
    if prim == 6:
        return [vs[i:i + 3] for i in range(n - 2)]
    return []


def area(t):
    (ax, ay), (bx, by), (cx, cy) = t
    a = abs((bx - ax) * (cy - ay) - (cx - ax) * (by - ay)) / 2
    return a if a == a and a < 1e9 else 0


# ------------------------------------------------------------ commands

def surface_name(s, z=False):
    offset, pitch, code, tiled = s
    fmt = ("Z16", "Z24 S8", "Z32", "Z?")[code] if z else FORMATS.get(code, (f"format {code}", 0))[0]
    return f"{offset:06x} {fmt} pitch {pitch}{' tiled' if tiled else ''}"


def info(path):
    c = Capture(path)
    print(f"\n{path}\n  device {c.device:08x}, {c.vram_size >> 20} MB, " + ("one whole picture" if c.whole else "NOT a whole picture: switched off, or too long"))
    colours, zs, modes, texs, mind = collections.Counter(), collections.Counter(), {}, {}, collections.Counter()
    total = 0
    for _, r, regs in c.states():
        total += 1
        prim, vs = r[2][1] & 15, vertices(r[2])
        tris = triangles(prim, vs)
        s, z = colour_surface(regs), z_surface(regs)
        colours[s] += 1
        if z:
            zs[z] += 1
        m = modes.setdefault(mode(regs), [0, 0, 0.0])
        m[0] += 1
        m[1] += len(tris)
        m[2] += sum(map(area, tris))
        for unit, fmt, w, h, offsets, cntl in textures(regs):
            t = texs.setdefault((fmt, w, h, tuple(o & 0x3FFFFFF for o in offsets)), 0)
            texs[fmt, w, h, tuple(o & 0x3FFFFFF for o in offsets)] = t + 1
            mind["textures in system memory"] += any(o & 0x3FFFFFF >= SYSTEM for o in offsets)
            mind["tiled textures"] += any(o >> 30 for o in offsets)
        mind["draws from a vertex buffer"] += r[1] & 1
        mind["points or lines"] += prim in (1, 2, 3)
        mind["tiled colour or Z buffer"] += bool(s[3] or z and z[3])
        mind["auxiliary scissors"] += bool(regs[AUX_SC_CNTL] & 0x15)
        mind["window offset"] += bool(regs[WINDOW])
        mind["vertices left of or above 0"] += any(x < 0 or y < 0 for x, y in vs)
        mind["plane mask"] += regs[PLANE_MASK] != 0xFFFFFFFF
    packets = collections.Counter(PACKETS.get(r[1] >> 8 & 0x7F, f"{r[1] >> 8 & 0xFF:#x}") for r in c.records if r[0] == PACKET)
    written = sum(bin(r[2]).count("1") // 8 for r in c.records if r[0] == VRAM)
    print(f"  {total} draws, {sum(m[1] for m in modes.values())} triangles, {sum(r[0] == FRAME for r in c.records)} vertical blanks, "
          f"{written} bytes written to VRAM by the CPU")
    print("  draws to: " + "; ".join(f"{surface_name(s)} ({n})" for s, n in colours.most_common()))
    print("  Z:        " + ("; ".join(f"{surface_name(s, True)} ({n})" for s, n in zs.most_common()) or "none"))
    kinds = collections.Counter((TEXELS[f][0], w, h, len(o)) for f, w, h, o in texs)
    print(f"  {len(texs)} textures: " + ("; ".join(f"{n} of {w}x{h} {f}{f' with {k} levels' if k > 1 else ''}" for (f, w, h, k), n in kinds.most_common()) or "none"))
    print("  2D packets: " + (", ".join(f"{n} {k}" for k, n in packets.most_common()) or "none"))
    print("  to mind:  " + (", ".join(f"{k} ({n})" for k, n in mind.items() if n) or "nothing") + "\n")
    print(table(["draws", "triangles", "area, px", "mode"], [[str(n), str(t), f"{a:.0f}", m] for m, (n, t, a) in sorted(modes.items(), key=lambda kv: -kv[1][2])]))


def draws(path):
    c, rows = Capture(path), []
    for k, (i, r, regs) in enumerate(c.states()):
        prim, vs = r[2][1] & 15, vertices(r[2])
        xs, ys = [v[0] for v in vs] or [0], [v[1] for v in vs] or [0]
        rows.append([str(k), str(i), PRIMS.get(prim, str(prim)), str(len(vs)), f"{r[2][0]:03x}", f"{min(xs):.0f},{min(ys):.0f} to {max(xs):.0f},{max(ys):.0f}",
                     " ".join(f"{t[4][0] & 0x3FFFFFF:06x}" for t in textures(regs)), mode(regs)])
    print(table(["draw", "record", "kind", "vertices", "format", "box", "texture", "mode"], rows))


def tile_offset(xb, y, pitch):
    """MAME's layout. The card's swaps the tiles of some rows (yosemite-slop, rage128/pci-and-apertures.md)."""
    return 16 * pitch * (y // 16) + 1024 * (xb // 64) + 64 * (y % 16) + xb % 64


def picture(data, surface, height, z=False):
    """Rows of RGB bytes from VRAM."""
    offset, pitch, code, tiled = surface
    size = (2, 4, 4, 4)[code] if z else FORMATS[code][1]
    row, out = pitch * size, []
    for y in range(height):
        if tiled:
            starts = [offset + tile_offset(xb, y, row) for xb in range(0, row, 64)]
            line = b"".join(data[at:at + 64] for at in starts)[:row]
        else:
            line = data[offset + y * row:offset + (y + 1) * row]
        rgb = bytearray()
        for i in range(0, len(line) - size + 1, size):
            v = int.from_bytes(line[i:i + size], "little")
            if z:
                g = v >> 8 if code == 0 else v >> 16 & 255 if code == 1 else v >> 24
                rgb += bytes((g, g, g))
            elif code == 3:
                rgb += bytes(((v >> k & 31) * 255 // 31 for k in (10, 5, 0)))
            elif code == 4:
                rgb += bytes(((v >> 11) * 255 // 31, (v >> 5 & 63) * 255 // 63, (v & 31) * 255 // 31))
            elif code == 15:
                rgb += bytes(((v >> k & 15) * 17 for k in (8, 4, 0)))
            elif size == 1:
                rgb += bytes((v, v, v))
            else:
                rgb += bytes((v >> 16 & 255, v >> 8 & 255, v & 255))
        out.append(bytes(rgb))
    return out


def image(path, out, before, z, offset):
    c, found, bottom = Capture(path), {}, {}
    for _, r, regs in c.states():
        s = z_surface(regs) if z else colour_surface(regs)
        if s:
            found[s[0]] = last = s
            bottom[s[0]] = max(bottom.get(s[0], 0), min(regs[0x1C8C] >> 16 & 0x3FFF, 2047) + 1)
    if not found:
        sys.exit(f"{path}: no {'Z' if z else 'colour'} surface")
    if offset is not None and offset not in found:
        sys.exit(f"{path}: 3D doesn't draw to {offset:06x}, only to {', '.join(f'{o:06x}' for o in found)}")
    s = last if offset is None else found[offset]
    png(out, picture(c.images[0 if before else AT_END], s, min(bottom[s[0]], 1200), z))
    print(f"{out}: {surface_name(s, z)}, {'before' if before else 'after'} the picture")


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest="command", required=True)
    sub.add_parser("info").add_argument("capture", nargs="+")
    sub.add_parser("draws").add_argument("capture")
    q = sub.add_parser("image")
    q.add_argument("capture")
    q.add_argument("out")
    q.add_argument("--before", action="store_true")
    q.add_argument("--z", action="store_true")
    q.add_argument("--surface", type=lambda v: int(v, 16))
    a = p.parse_args()
    try:
        if a.command == "info":
            for path in a.capture:
                info(path)
        elif a.command == "draws":
            draws(a.capture)
        else:
            image(a.capture, a.out, a.before, a.z, a.surface)
    except ValueError as e:
        sys.exit(str(e))


if __name__ == "__main__":
    main()
