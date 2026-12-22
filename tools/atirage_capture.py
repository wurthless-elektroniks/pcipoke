#!/usr/bin/env python3
"""Look into a 3D capture from MAME's atirage device (the "3D capture" switch in the machine configuration; atirage_capture.h).

    tools/atirage_capture.py check CAPTURE...          play each back and compare with the state MAME ended in
    tools/atirage_capture.py info CAPTURE              what it draws: frames, operations, surfaces, textures, 3D modes
    tools/atirage_capture.py draws CAPTURE [--frame F]            the operations one by one
    tools/atirage_capture.py image CAPTURE OUT.png [--frame F | --record N] [--surface HEX]
                                                       a surface as it is at the end of a frame, or before a record
    tools/atirage_capture.py pixel CAPTURE X Y [--frame F] [--surface HEX]
                                                       every operation that changed a pixel
    tools/atirage_capture.py scene CAPTURE OUT.scene [--scene N]
                                                       one picture, for device-tests/rage2_scenes.py: from the first operation after a
                                                       VRAM copy to the next copy. N counts from 0; default the last

The playing is done by MAME's own code (tools/mame_atirage/player.cpp; ./tools/mame_atirage/build.sh builds it, with a MAME tree that has
the capture). A surface is named by its offset in VRAM; without one, the one 3D draws to. Records count from 0, frames are
vertical blanks since the start: frame F is what is drawn before the F-th.
"""
import argparse
import base64
import collections
import gzip
import json
import os
import struct
import subprocess
import sys
import tempfile
import zlib

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
from rage2_fields_report import table  # noqa: E402
PLAYER = os.environ.get("PLAYER") or os.path.join(HERE, "mame_atirage", "build", "player")
FORMATS = {2: ("CL8", 1), 3: ("1555", 2), 4: ("565", 2), 6: ("8888", 4), 7: ("332", 1), 11: ("YUV", 2), 12: ("YUV", 2), 15: ("4444", 2)}
IN_3D = ("trap", "line")
LIGHT = ("replace", "modulate", "decal", "modulate alpha")
FACTORS = ("0", "1", "col", "1-col", "a", "1-a", "a|col", "1-a&col")


def play(capture, *options):
    r = subprocess.run([PLAYER, "play", capture, *options], capture_output=True, text=True)
    if r.returncode not in (0, 3):
        sys.exit(r.stderr or f"{PLAYER} failed ({r.returncode})")
    return r


def operations(capture):
    """[{column: value}]: the registers by hexadecimal name, record, frame, op, length."""
    with tempfile.TemporaryDirectory() as d:
        path = os.path.join(d, "draws")
        play(capture, "--draws", path)
        with open(path) as f:
            names = f.readline().rstrip("\n").split("\t")
            out = []
            for line in f:
                cells = line.rstrip("\n").split("\t")
                row = {n: int(v, 16) for n, v in zip(names[3:], cells[3:])}
                row.update(record=int(cells[0]), frame=int(cells[1]), op=cells[2])
                # a draw belongs to the frame that ends with the next vertical blank
                row["frame"] += row["op"] != "vblank"
                out.append(row)
    return out


def surface(value, code):
    """(offset, pitch in pixels, format code) from an _OFF_PITCH register."""
    return (value & 0xFFFFF) * 8, (value >> 22) * 8, code


def signed(v, bits):
    v &= (1 << bits) - 1
    return v - (1 << bits) if v >> (bits - 1) else v


def texture(d):
    """(offset of level 0, width, height, format) or None."""
    if d["1fc"] >> 6 & 3 != 2 or d["op"] not in IN_3D:
        return None
    size = d["370"]
    top = size >> 4 & 15
    offset = d.get(f"{0x1C0 + 4 * top:x}", 0)
    return offset & 0x7FFFFF, 1 << (size & 15), 1 << (size >> 8 & 15), FORMATS.get(d["2d0"] >> 28, ("?", 0))[0]


def mode(d):
    """The 3D state in words."""
    c, out = d["1fc"], []
    fcn = c >> 6 & 3
    if fcn == 2:
        out.append("textured " + LIGHT[c >> 22 & 3])
        out.append("bilinear" if c >> 25 & 1 else "nearest")
        if c >> 26 & 3:
            out.append(f"blend fcn {c >> 26 & 3}")
        if not c >> 24 & 1:
            out.append("mip maps")
        if c >> 30 & 1:
            out.append("texture alpha")
        if c >> 28 & 1:
            out.append("alpha mask")
        if d["308"] & 7:
            out.append(f"colour compare {d['308']:x}")
    else:
        out.append({0: "off", 1: "scaler", 3: "shaded"}[fcn])
    if c >> 11 & 3 == 1:
        out.append(f"blend {FACTORS[c >> 16 & 7]}, {FACTORS[c >> 19 & 7]}")
    elif c >> 11 & 3 == 2:
        out.append("fog")
    if c >> 2 & 1:
        out.append("ordered dither" if c >> 1 & 1 else "diffusion")
    z = d["14c"]
    if z & 1:
        out.append("Z " + ("never", "<", "<=", "==", ">=", ">", "!=", "always")[z >> 4 & 7])
    if z >> 8 & 1:
        out.append("Z write")
    if d["2d4"] >> 16 & 31 != 7:
        out.append(f"mix {d['2d4'] >> 16 & 31}")
    return ", ".join(out)


def described(d):
    s = surface(d["100"], d["2d0"] & 15)
    where = f"{signed(d['104'], 13)},{signed(d['108'], 15)}"
    if d["op"] == "trap":
        size = f"{d['length'] & 0x7FFF} rows"
    elif d["op"] in ("line", "2d-line"):
        size = f"{d['length'] & 0x7FFF} px"
    else:
        size = f"{d['length'] >> 16}x{d['length'] & 0x7FFF}"
    t = texture(d)
    return [str(d["record"]), str(d["frame"]), d["op"], f"{s[0]:x} {FORMATS.get(s[2], ('?', 0))[0]}", where, size,
            f"{t[0]:x} {t[1]}x{t[2]} {t[3]}" if t else "", mode(d) if d["op"] in IN_3D + ("scale",) else ""]


HEADS = ["record", "frame", "op", "surface", "x,y", "size", "texture", "state"]


def pick(ops, frame, chosen):
    """The surface asked for, or 3D's in that frame: (offset, pitch, code)."""
    mine = [d for d in ops if d["op"] in IN_3D and frame in (None, d["frame"])] or [d for d in ops if d["op"] in IN_3D] \
        or [d for d in ops if d["op"] == "vblank"]
    if chosen is None:
        return collections.Counter(surface(d["100"], d["2d0"] & 15) for d in mine).most_common(1)[0][0]
    for d in ops:
        s = surface(d["100"], d["2d0"] & 15)
        if s[0] == chosen:
            return s
    sys.exit(f"nothing draws to {chosen:x}; surfaces: " + ", ".join(sorted({f"{surface(d['100'], 0)[0]:x}" for d in ops})))


def pixels(vram, s, width, height):
    """RGB rows of a surface in MAME's byte order: 1555 and 8888 are big-endian."""
    offset, pitch, code = s
    n, rows = FORMATS[code][1], []
    for y in range(height):
        at = offset + y * pitch * n
        line = vram[at:at + width * n].ljust(width * n, b"\0")
        if code == 6:
            row = b"".join(line[i + 1:i + 4] for i in range(0, len(line), 4))
        elif n == 2:
            values = struct.unpack((">" if code == 3 else "<") + f"{width}H", line)
            g = 5 if code == 3 else 6
            row = bytes(c for v in values for c in ((v >> 5 + g & 31) * 255 // 31, (v >> 5 & (1 << g) - 1) * 255 // ((1 << g) - 1), (v & 31) * 255 // 31))
        else:
            row = bytes(c for v in line for c in (v, v, v))
        rows.append(row)
    return rows


def png(path, rows):
    def chunk(kind, data):
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))
    with open(path, "wb") as f:
        f.write(b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", len(rows[0]) // 3, len(rows), 8, 2, 0, 0, 0))
                + chunk(b"IDAT", zlib.compress(b"".join(b"\0" + r for r in rows))) + chunk(b"IEND", b""))


def height_of(ops, s):
    """How far down the scissor lets draws into the surface go."""
    return max([d["2b0"] + 1 for d in ops if surface(d["100"], 0)[0] == s[0] and d["op"] != "vblank" and d["2b0"] < 2048] or [480])


def frame_end(ops, frame):
    ends = {d["frame"]: d["record"] for d in ops if d["op"] == "vblank"}
    if frame not in ends:
        sys.exit(f"frames 1 to {max(ends, default=0)}")
    return ends[frame]


def scenes(ops):
    """The operations of every whole picture: a program draws one and copies it to the screen."""
    out, current = [], []
    for d in ops:
        if d["op"] == "vblank":
            continue
        current.append(d)
        if d["op"] == "copy":
            out.append(current)
            current = []
    return out[1:]


# what drawing depends on and a plain write sets; the rest of block 0 starts something, is packed from these, or isn't drawing's.
# SCALE_3D_CNTL comes last: while its SCALE_3D_FCN is 0, as between two pictures, the interpolators' registers ignore writes
STATE = ([0x100] + list(range(0x124, 0x134, 4)) + [0x138, 0x13C, 0x140, 0x148, 0x14C, 0x180, 0x184, 0x188, 0x190, 0x194,
         0x19C, 0x1A0, 0x1A8, 0x1AC, 0x1B4] + list(range(0x1C0, 0x1EC, 4)) + [0x240, 0x280, 0x284, 0x288]
         + list(range(0x2C0, 0x2DC, 4)) + [0x300, 0x304, 0x308] + list(range(0x340, 0x374, 4)) + list(range(0x3C0, 0x3FC, 4)) + [0x1FC])
# written as pairs, {packed register: (its high half, its low half)}
PAIRS = {0x10C: (0x104, 0x108), 0x2A8: (0x2A4, 0x2A0), 0x2B4: (0x2B0, 0x2AC)}
OFF_PITCH = (0x100, 0x148, 0x180)
CARD = 4 << 20


def writes_of(capture, first, last):
    """[(kind, offset, mask, value)] of the records first to last - 1."""
    with open(capture, "rb") as f:
        f.seek(16)
        for _ in range(5):                              # the blocks of the first state
            _, length, _ = struct.unpack("<III", f.read(12))
            f.seek(length, 1)
        f.seek(12 * (first - 5), 1)
        data = f.read(12 * (last - first))
    return [(k >> 28, k & 0xFFFFFFF, m, v) for k, m, v in struct.iter_unpack("<III", data)]


def swapped(data, n):
    return b"".join(data[i:i + n][::-1] for i in range(0, len(data), n)) if n > 1 else data


def convert(capture, ops, number):
    """A scene for the cards: uploads, registers and writes, with everything it uses moved together (the machine may have more VRAM than
    the cards) and the surfaces in the card's byte order. MAME keeps ARGB1555 and ARGB8888 surfaces, and Z with them, big-endian, but not
    the textures."""
    mine = scenes(ops)[number]
    first, last = mine[0]["record"], mine[-1]["record"]
    drawn = [d for d in mine if d["op"] in IN_3D]
    rows = max(d["2b0"] for d in drawn) + 1
    with tempfile.TemporaryDirectory() as d:
        vram_at, regs_at, picture = (os.path.join(d, n) for n in ("vram", "regs", "picture"))
        play(capture, "--until", str(first), "--out", vram_at, "--regs", regs_at)
        play(capture, "--until", str(last), "--clean", str(first), "--out", picture)
        with open(vram_at, "rb") as f:
            vram = f.read()
        with open(picture, "rb") as f:
            after = f.read()
        with open(regs_at, "rb") as f:
            regs = struct.unpack("<512I", f.read())

    # {offset: (bytes, bytes of a swapped unit, what)}
    regions, surfaces = {}, {}
    for d in drawn:
        offset, pitch, code = surface(d["100"], d["2d0"] & 15)
        n = FORMATS[code][1]
        surfaces[offset] = dict(what="colour", pitch=pitch, format=FORMATS[code][0], bytes=n, rows=rows)
        regions[offset] = pitch * n * rows, n if code != 4 else 1
        if d["14c"] & 0x101:
            z, zpitch, _ = surface(d["148"], 0)
            surfaces[z] = dict(what="Z", pitch=zpitch, format="Z", bytes=2, rows=rows)
            regions[z] = zpitch * 2 * rows, 2 if code != 4 else 1
        t = texture(d)
        if t:
            top, texel = d["370"] >> 4 & 15, {"8888": 4, "CL8": 1}.get(t[3], 2)
            for level in range(1 if d["1fc"] >> 24 & 1 else top + 1):
                at = d[f"{0x1C0 + 4 * (top - level):x}"] & 0x7FFFFF
                size = max(t[1] >> level, 1) * max(t[2] >> level, 1) * texel
                regions[at] = max(size, regions.get(at, (0, 1))[0]), regions.get(at, (0, 1))[1]
    places, next_free = {}, 0
    for offset in sorted(regions):
        next_free = (next_free + 0xFFF & ~0xFFF) + (offset & 0xFFF)     # the same place in its page
        places[offset] = next_free
        next_free += regions[offset][0]
    if next_free > CARD:
        sys.exit(f"the scene needs {next_free:x} bytes of VRAM")

    def moved(reg, v):
        if reg in OFF_PITCH:
            at = (v & 0xFFFFF) * 8
            return v & ~0xFFFFF | places[at] // 8 if at in places else v
        if 0x1C0 <= reg < 0x1EC and v & 0x7FFFFF in places:
            return places[v & 0x7FFFFF]
        return v
    out, dropped = [], collections.Counter()
    for kind, reg, mask, v in writes_of(capture, first, last):
        if kind == 2:
            if any(o <= reg < o + n for o, (n, _) in regions.items()):
                sys.exit("the CPU writes to a surface or texture in this scene; that isn't handled")
        elif kind == 0 and reg >= 0x100:
            if mask != 0xFFFFFFFF or 0x200 <= reg < 0x240:
                sys.exit(f"a write to {reg:x} that isn't handled (mask {mask:x})")
            out.append((reg, moved(reg, v)))
        elif kind == 0:
            dropped[f"{reg:x}"] += 1
    pick_ = lambda image, o: base64.b64encode(zlib.compress(swapped(image[o:o + regions[o][0]], regions[o][1]), 9)).decode()  # noqa: E731
    return dict(capture=os.path.basename(capture), scene=number % len(scenes(ops)), records=[first, last], chip="IIC", draws=len(drawn),
                uploads=[[places[o], pick_(vram, o)] for o in sorted(regions)], registers=[[0x1FC, 0xC0]] + [[r, regs[a >> 2] << 16 | regs[b >> 2]] for r, (a, b) in PAIRS.items()]
                + [[r, moved(r, regs[r >> 2])] for r in STATE],
                writes=base64.b64encode(zlib.compress(struct.pack(f"<{2 * len(out)}I", *(x for w in out for x in w)), 9)).decode(),
                surfaces=[dict(s, offset=places[o], length=regions[o][0], mame=pick_(after, o)) for o, s in sorted(surfaces.items())],
                dropped=dict(dropped))


def info(capture, ops):
    r = play(capture)
    print(r.stdout.rstrip(), "\n" + ("plays back exactly" if not r.returncode else "DOESN'T PLAY BACK EXACTLY"), "\n")
    frames = collections.defaultdict(collections.Counter)
    for d in ops:
        frames[d["frame"]][d["op"]] += 1
    kinds = [k for k in ("trap", "line", "scale", "fill", "copy", "host", "mono", "rect", "2d-line") if any(f[k] for f in frames.values())]
    busy = [f for f in sorted(frames) if any(frames[f][k] for k in kinds)]
    print(table(["frame"] + kinds, [[str(f)] + [str(frames[f][k] or "") for k in kinds] for f in busy[:40]]))
    if len(busy) > 40:
        print(f"... {len(busy)} frames that draw")
    uses, top = collections.Counter(), 0
    for d in ops:
        s = surface(d["100"], d["2d0"] & 15)
        if d["op"] == "vblank":
            uses[s + ("shown",)] += 1
            continue
        n = FORMATS.get(s[2], ("", 1))[1]
        uses[s + ("3D" if d["op"] in IN_3D else d["op"],)] += 1
        top = max(top, s[0] + s[1] * n * min(d["2b0"] + 1, 2048))
        if d["op"] in IN_3D and d["14c"] & 0x101:
            z = surface(d["148"], 0)
            uses[z[:2] + (16, "Z")] += 1
            top = max(top, z[0] + z[1] * 2 * min(d["2b0"] + 1, 2048))
    print("\n" + table(["surface", "pitch", "format", "used by", "times"],
                       [[f"{o:x}", str(p), "Z" if c == 16 else FORMATS.get(c, ("?", 0))[0], u, str(n)] for (o, p, c, u), n in sorted(uses.items())]))
    textures = collections.Counter(t for t in map(texture, ops) if t)
    for t in textures:
        top = max(top, t[0] + t[1] * t[2] * {"8888": 4, "CL8": 1}.get(t[3], 2))
    print(f"\n{len(textures)} textures; VRAM used up to about {top:x}" + ("" if top <= 4 << 20 else ", more than a 4 MB card has"))
    print("\n" + table(["draws", "3D state"], [[str(n), m] for m, n in collections.Counter(mode(d) for d in ops if d["op"] in IN_3D).most_common(30)]))


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("what", choices=("check", "info", "draws", "image", "pixel", "scene"))
    ap.add_argument("capture")
    ap.add_argument("more", nargs="*")
    ap.add_argument("--frame", type=int)
    ap.add_argument("--record", type=int)
    ap.add_argument("--scene", type=int, default=-1)
    ap.add_argument("--surface", type=lambda v: int(v, 16))
    o = ap.parse_args()
    if o.what == "check":
        bad = 0
        for c in [o.capture] + o.more:
            r = play(c)
            bad += r.returncode != 0
            print(f"{c}: " + ("plays back exactly" if not r.returncode else "doesn't play back exactly") + "\n" + r.stdout)
        return 1 if bad else 0
    ops = operations(o.capture)
    if o.what == "info":
        info(o.capture, ops)
    elif o.what == "draws":
        print(table(HEADS, [described(d) for d in ops if d["op"] != "vblank" and o.frame in (None, d["frame"])]))
    elif o.what == "image":
        s = pick(ops, o.frame, o.surface)
        until = o.record if o.record is not None else frame_end(ops, o.frame) if o.frame else None
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "vram")
            play(o.capture, "--out", path, *(["--until", str(until)] if until is not None else []))
            with open(path, "rb") as f:
                png(o.more[0], pixels(f.read(), s, s[1], height_of(ops, s)))
        print(f"{o.more[0]}: surface {s[0]:x}, {FORMATS[s[2]][0]}")
    elif o.what == "scene":
        s = convert(o.capture, ops, o.scene)
        with gzip.open(o.more[0], "wt") as f:
            json.dump(s, f)
        print(f"{o.more[0]}: scene {s['scene']}, records {s['records'][0]} to {s['records'][1]}, {s['draws']} 3D draws, {len(s['uploads'])} pieces of "
              f"VRAM; writes left out: {s['dropped'] or 'none'}")
    else:
        x, y = (int(v) for v in o.more)
        s = pick(ops, o.frame, o.surface)
        n = FORMATS[s[2]][1]
        by_record = {d["record"]: d for d in ops}
        rows = []
        for line in play(o.capture, "--watch", f"{s[0] + (y * s[1] + x) * n:x}:{n}").stdout.split("\n"):
            w = line.split()
            if len(w) == 8 and w[0] == "watch":
                before, after = (int.from_bytes(int(v, 16).to_bytes(n, "little"), "big" if s[2] in (3, 6) else "little") for v in w[6:8])
                d = by_record.get(int(w[3]))
                if d is None or o.frame in (None, d["frame"]):
                    rows.append((described(d) if d else [w[3], w[5], "CPU or host data"] + [""] * 5) + [f"{before:0{2 * n}x}", f"{after:0{2 * n}x}"])
        print(table(HEADS + ["before", "after"], rows))
    return 0


if __name__ == "__main__":
    sys.exit(main())
