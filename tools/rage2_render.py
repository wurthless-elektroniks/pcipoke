#!/usr/bin/env python3
"""Draw what a RAGE II+DVD or RAGE IIC draws from its register writes (rage2_render.c, compiled with $CC or cc).

    with Renderer() as r:
        r.draw([(offset, value), ...], uploads=[(address, bytes), ...], card="IIC")
        r.vram[...]                     # the 4 MB afterwards

Writes and uploads can also come mixed, as one stream: write() and upload() give its pieces. Checked against
the cards by macrun_replay.py. After a draw: pixels (walked), cl8 (a CL8 texture was drawn), read_above (a blend read VRAM
from 3 MB on), outside (pixels that read a texel past their level's texels).
"""
import os
import shutil
import struct
import subprocess
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
CARDS = {"II+DVD": 0, "IIC": 1, 0x4755: 0, 0x4756: 1}


def write(offset, value):
    return struct.pack("<II", offset, value & 0xFFFFFFFF)


def upload(address, data):
    return b"".join(struct.pack("<II", 0x80000000 | address + i, v) for i, v in enumerate(data))


class Renderer:
    def __init__(self, source=os.path.join(HERE, "rage2_render.c")):
        self.dir = tempfile.mkdtemp()
        self.exe = os.path.join(self.dir, "rage2_render")
        subprocess.run([os.environ.get("CC", "cc"), "-O2", "-o", self.exe, source], check=True)
        self.vram, self.pixels, self.cl8, self.read_above, self.outside = b"", 0, False, False, 0

    def __enter__(self):
        return self

    def __exit__(self, *_):
        shutil.rmtree(self.dir)

    def draw(self, writes=(), uploads=(), card="II+DVD", stream=None, start=None):
        """Uploads first, then the writes, onto cleared VRAM (or start, 4 MB); or a ready-made stream. Returns the VRAM
        afterwards."""
        if stream is None:
            stream = b"".join(upload(*u) for u in uploads) + b"".join(write(*w) for w in writes)
        source, out = (os.path.join(self.dir, f"{n}-{os.getpid()}") for n in ("stream", "vram"))
        with open(source, "wb") as f:
            f.write(stream)
        args = [self.exe, source, out, str(CARDS[card])]
        if start is not None:
            args.append(os.path.join(self.dir, f"start-{os.getpid()}"))
            with open(args[-1], "wb") as f:
                f.write(start)
        r = subprocess.run(args, check=True, capture_output=True, text=True)
        self.pixels, self.cl8, self.read_above, self.outside = (int(v) for v in r.stdout.split())
        with open(out, "rb") as f:
            self.vram = f.read()
        return self.vram
