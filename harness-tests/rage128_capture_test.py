#!/usr/bin/env python3
"""tools/rage128_capture.py against a small capture made here, after the layout in MAME's rage128_capture.h.

    python3 harness-tests/rage128_capture_test.py
"""
import contextlib
import io
import os
import struct
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "tools"))
import rage128_capture as cap  # noqa: E402

failures = 0
SIZE = 1 << 20


def check(cond, what):
    global failures
    print(("ok   " if cond else "FAIL ") + what)
    failures += not cond


def bits(v):
    return struct.unpack("<I", struct.pack("<f", v))[0]


def record(kind, value, *rest):
    return [kind << 28 | value, *rest]


def state(at, regs, image):
    file = [regs.get(4 * i, 0) for i in range(2048)]
    return (record(cap.BLOCK, at + cap.REGS, 2048, *file) + record(cap.BLOCK, at + cap.PALETTE, 256, *[0] * 256)
            + record(cap.BLOCK, at + cap.MISC, 4, 0, 0, 0, 0) + record(cap.BLOCK, at + cap.IMAGE, SIZE // 4, *struct.unpack(f"<{SIZE // 4}I", image)))


def draw(fmt, vertices, prim=4, buffer=0):
    payload = [fmt, len(vertices) << 16 | 3 << 4 | prim] + [d for v in vertices for d in v]
    return record(cap.DRAW, len(payload), buffer, *payload)


def capture():
    regs = {cap.DST_C: 8 << 21 | 0x10000 >> 5, cap.GMC_C: 4 << 8, 0x1C8C: 31 << 16 | 63, cap.PLANE_MASK: 0xFFFFFFFF, cap.FPU: 2 << 5}
    after = bytearray(SIZE)
    struct.pack_into("<H", after, 0x10000 + 2 * (5 * 64 + 7), 0xF800)
    xyz = [[bits(v) for v in p] for p in ((1, 2, 0), (21, 2, 0), (1, 12, 0))]
    words = state(0, regs, bytes(SIZE))
    words += draw(2, [p + [0, 0, 0] for p in xyz])
    words += record(cap.CREG, cap.TEX_CNTL, 1 << 4 | 3) + record(cap.CREG, cap.PRIM_CNTL, 3 << 16 | 1 << 7) + record(cap.CREG, cap.TEX_SIZE, 0x3333)
    words += record(cap.REG, cap.PRIM_OFFSET, 0xFFFF, 0x12348000) + record(cap.VRAM, 0x8000, 0xFF, 0x55) + record(cap.FRAME, 1, 16000)
    words += record(cap.PACKET, 2, 0xC0011A00, 1, 2)
    words += draw(0x80, [p + [0, 0] for p in xyz + xyz[:1]], prim=6, buffer=1)
    words += state(cap.AT_END, regs, bytes(after))
    return struct.pack(f"<{len(words) + 8}I", cap.MAGIC, cap.VERSIONS[0], 0x10025245, SIZE, 1, 2, 0, 0, *words)


def output(f, *args):
    with contextlib.redirect_stdout(io.StringIO()) as out:
        f(*args)
    return out.getvalue()


def main():
    d = tempfile.mkdtemp()
    path, data = os.path.join(d, "a.r128cap"), capture()
    with open(path, "wb") as f:
        f.write(data)
    c = cap.Capture(path)
    check(c.whole and len(c.records) == 9 and len(list(c.states())) == 2, "every record is read")
    states = [dict(regs) for _, _, regs in c.states()]
    check(cap.textures(states[0]) == [] and cap.textures(states[1]) == [(0, 3, 8, 8, [0x8000], 3 << 16 | 1 << 7)],
          "registers follow both kinds of write, with the mask")
    text = output(cap.info, path)
    check("2 draws, 3 triangles, 1 vertical blanks, 1 bytes" in text and "draws from a vertex buffer (1)" in text and "010000 565 pitch 64 (2)" in text, "info")
    check("strip" in output(cap.draws, path), "draws")
    rows = cap.picture(c.images[cap.AT_END], cap.colour_surface(states[0]), 32)
    check(rows[5][21:24] == b"\xff\0\0" and sum(map(sum, rows)) == 255, "the picture has the one red pixel")
    out = os.path.join(d, "a.png")
    output(cap.image, path, out, False, False, None)
    check(os.path.getsize(out) > 60, "image")
    for what, bad in (("cut short", data[:-8192]), ("the end state missing", data[:-4 * (SIZE // 4 + 2)]), ("another kind of file", b"RACP" + data[4:])):
        with open(path, "wb") as f:
            f.write(bad)
        try:
            cap.Capture(path)
            check(False, what)
        except ValueError as e:
            check(True, f"{what}: {str(e).split(': ', 1)[1]}")
    print(f"\n{failures} failure(s)")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
