#!/usr/bin/env python3
"""device-tests/rage2_scenes.py and tools/rage2_scenes_report.py against a mock card that draws with rage2_render.c, with a small made-up
scene and with the ones in results/scenes, if any. Checks the replay and the report, not the real card.

    python3 harness-tests/rage2_scenes_test.py
"""
import base64
import gzip
import json
import os
import struct
import sys
import tempfile
import zlib

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(ROOT, "client"))
sys.path.insert(0, os.path.join(ROOT, "tools"))
import rage2_fields_test as ft  # noqa: E402
import rage2_scenes_report as rep  # noqa: E402
from pcipoke.runner import Runner, load_tests  # noqa: E402
from rage2_render import Renderer, upload, write  # noqa: E402

failures = 0


def check(cond, what):
    global failures
    print(("ok   " if cond else "FAIL ") + what)
    if not cond:
        failures += 1


class Model(ft.Model):
    """Draws everything since the last engine reset when it's asked for VRAM. broken: a pixel wrong in every draw; sticks: a dithered
    trapezoid leaves the engine busy until a reset."""

    def __init__(self, renderer, broken=False, sticks=False):
        super().__init__()
        self.sticks, self.stuck = sticks, False
        self.renderer, self.broken, self.log = renderer, broken, []

    def write(self, off, v):
        if off == 0x0D0 and not v & 0x100:
            self.finish()
            self.stuck = False
        if off == 0x120 and self.sticks and self.r.get(0x1FC, 0) & 4:
            self.stuck = True
        if off >= 0x100:
            self.log.append((off, v))
        super().write(off, v)

    def gui_stat(self):
        return super().gui_stat() | self.stuck

    def rect(self):
        pass

    trap = rect

    def finish(self):
        if any(o == 0x120 for o, _ in self.log):
            start = bytes(self.vram).ljust(4 << 20, b"\0")
            image = bytearray(self.renderer.draw(stream=b"".join(write(*w) for w in self.log), card="IIC", start=start))
            image[1000] ^= self.broken
            self.vram[:] = image[:len(self.vram)]
        self.log = []


class Rig(ft.Rig):
    def read_block(self, addr, length, width=4):
        self.m.finish()
        return super().read_block(addr, length, width)


def packed(data):
    return base64.b64encode(zlib.compress(data)).decode()


def made_up(renderer):
    """A fill and a shaded trapezoid, 64 x 32 at 1555."""
    writes = [(0x1FC, 0), (0x100, 8 << 22), (0x2D0, 0x30303), (0x2A8, 63 << 16), (0x2B4, 31 << 16), (0x2C4, 0x1234), (0x2C8, 0xFFFFFFFF), (0x2D4, 0x70007),
              (0x2D8, 0x100), (0x330, 3), (0x10C, 0), (0x118, 64 << 16 | 32), (0x1FC, 0xC5), (0x3C8, 200 << 16), (0x3D4, 99 << 16), (0x3E0, 0),
              (0x124, 0x3FFFF), (0x12C, 0x3FFFE), (0x130, 0x6023), (0x134, 8 << 16 | 4), (0x138, 0x3FFFF), (0x140, 0x3FFFE), (0x120, 1 << 31 | 40 << 16 | 0x8000 | 20)]
    size = 64 * 32 * 2
    under = bytes(range(256)) * 16
    image = renderer.draw(stream=upload(0, under) + b"".join(write(*w) for w in writes), card="IIC")
    return dict(capture="made up", scene=0, records=[0, 1], draws=1, chip="IIC", uploads=[[0, packed(under)]], registers=[[0x1FC, 0xC0], [0x3F8, 0], [0x1FC, 0]],
                writes=packed(struct.pack(f"<{2 * len(writes)}I", *(v for w in writes for v in w))),
                surfaces=[dict(what="colour", format="1555", bytes=2, pitch=64, rows=32, offset=0, length=size, mame=packed(image[:size]))])


def run(model, scenes, find=False):
    os.environ["RAGE2_SCENES"] = scenes
    rig, res = Rig(model), tempfile.mkdtemp()
    runner = Runner(rig, res, out=open(os.devnull, "w"))
    runner.boot_state = {rig.info.devices[0].name: {"gu_init": {"ok": True, "vram_bytes": 4 << 20}}}
    runner.booted_for = runner._boot_key(rig.info)
    for t in load_tests([os.path.join(ROOT, "device-tests", "rage2_scenes.py")]):
        if (t.name == "rage2_scenes_find") == find:
            runner.run_test(t)
    runner.close()
    got = runner.summary.values()
    check(all(sum(v.values()) == v["pass"] for v in got), f"every case passes ({sum(v['pass'] for v in got)})")
    if find:
        return rep.load(res)
    rows = []
    for c in rep.rec.read(res, "rage2_scenes"):
        with open(os.path.join(res, c.recs["file mame.zlib"]["value"]), "rb") as f:
            rows += rep.compare(c.name.strip("/"), c.setup["surfaces"], c.surfaces, zlib.decompress(f.read()))
    return rows


def main():
    with Renderer() as renderer, tempfile.TemporaryDirectory() as d:
        with gzip.open(os.path.join(d, "one.scene"), "wt") as f:
            json.dump(made_up(renderer), f)
        rows = run(Model(renderer), d)
        check(len(rows) == 1 and rows[0][2].startswith("0 of"), f"the made-up scene comes back as it was {rows}")
        rows = run(Model(renderer, broken=True), d)
        check(rows[0][2].startswith("1 of"), "a wrong pixel is found")
        got = run(Model(renderer), d, find=True)
        check(got["rage2_scenes_find", "one/steps"]["steps"]["value"] == dict(kicks=2, stuck=0) and got["rage2_scenes_find", "one/free"]["free"]["value"] is None
              and all(got["rage2_scenes_find", c]["pixels that differ from MAME"]["value"] == dict(colour=0) for c in ("one/free", "one/steps")), "nothing sticks")
        got = run(Model(renderer, sticks=True), d, find=True)
        tried = got["rage2_scenes_find", "one/steps"]["stuck 1"]["tried"]
        check({k for k, v in tried.items() if v == "drawn"} == {"no_dither"} and got["rage2_scenes_find", "one/free"]["free"]["value"]["registers"]["338"] & 1,
              "a draw that sticks is found, and what makes it stick")
        real = os.path.join(ROOT, "results", "scenes")
        if os.path.isdir(real) and any(f.endswith(".scene") for f in os.listdir(real)):
            rows = run(Model(renderer), real)
            check(rows and all(r[2].startswith("0 of") for r in rows), f"the {len(rows)} surfaces in results/scenes too")
    print(f"\n{failures} failure(s)")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
