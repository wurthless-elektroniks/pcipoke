#!/usr/bin/env python3
"""device-tests/rage128_3d_interp.py against the mock cards of rage128_3d_tri_test.py and rage128_3d_tex_test.py,
given registers that change with every triangle, vertex buffers and YUV textures. Says nothing about the real card.

    python3 harness-tests/rage128_3d_interp_test.py [-v]
"""
import json
import os
import struct
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, HERE)
import rage128_3d_tex_test as tex  # noqa: E402
import rage128_3d_tri_test as tri  # noqa: E402
import rage128_bm_test as bm  # noqa: E402
import rage128_cce_pio_test as pt  # noqa: E402
import r128_ucode  # noqa: E402
from pcipoke.runner import Runner, load_tests  # noqa: E402


class Card(tex.Card):
    """dwords: the second dword of packet 0x23 counts dwords, not vertices; what's past them is 0. two: MAG_BLEND 2 is
    linear on the second unit. early: YUV texels become colours before they're blended."""

    def __init__(self, dwords=True, two=True, early=False):
        self.dwords, self.two, self.early = dwords, two, early
        self.memory, self.command, self.us = bytearray(bm.SIZE), 3, 0.0
        super().__init__()

    def power_on(self):
        super().power_on()
        self.vram = bytearray(bm.VRAM)
        self.r.update({0x30: 0x7033A340, 0x17C: 1, 0xA18: 0xFF})

    def packet(self, op, p):
        if op == 0x23:
            address, count, fmt, cntl = p[:4]
            assert self.command & 4 and not self.r[0x30] & 0x40, "vertices without bus mastering"
            size = 3 + sum(n for i, n in enumerate(tri.SIZES) if fmt >> i & 1)
            room = count if self.dwords else count * size
            order = range(cntl >> 16)
            if cntl >> 4 & 3 == 1:
                order = [i for d in p[4:] for i in (d & 0xFFFF, d >> 16)][:cntl >> 16]
            data = [struct.unpack_from("<I", self.vram, (address & 0x1FFFFFF) + 4 * k)[0] if k < room else 0
                    for i in order for k in range(i * size, (i + 1) * size)]
            return self.packet(0x25, [fmt, cntl | 3 << 4] + data)
        if op != 0x25:
            return super().packet(op, p)
        size = 3 + sum(n for i, n in enumerate(tri.SIZES) if p[0] >> i & 1)
        for n in range(0, len(p) - 2, 3 * size):                # the registers: anything that depends on the vertices
            for k in range(24):
                self.r[0x1A40 + 4 * k] = hash(tuple(p[2 + n:2 + n + 3 * size]) + (k,)) & 0x1FFFFFF0
        if self.r.get(0x1BC4, 0) >> 9 & 1 and p[0] == 0x81:     # the coordinates are products; the base card wants them without
            p = list(p)
            for n in range(2, len(p), 6):
                q, u, v = (tri.flt(d) for d in p[n + 3:n + 6])
                p[n + 4:n + 6] = self.suite.bits(u / q), self.suite.bits(v / q)
        try:
            return super().packet(op, p) if self.r.get(0x1C9C, 0) & 16 else tri.Card.packet(self, op, p)
        except ZeroDivisionError:       # no area
            pass

    def sample(self, ctl, first, w, h, top, lod, s, t):
        if self.two and first == 0x1D08 and ctl >> 4 & 7 == 2:
            ctl |= 1 << 4
        return super().sample(ctl, first, w, h, top, lod, s, t)

    def level(self, ctl, offset, w, h, linear, s, t):
        if ctl >> 16 & 15 not in (11, 12):
            return super().level(ctl, offset, w, h, linear, s, t)
        u, v = int(s * (16 << w) // 1) - 8, int(t * (16 << h) // 1) - 8
        x, y, four = u & 15, v & 15, []
        for j in (0, 1):
            for i in (0, 1):
                a, b = min(max((u >> 4) + i, 0), (1 << w) - 1), min(max((v >> 4) + j, 0), (1 << h) - 1)
                at = (offset & 0x3FFFFFF) + 2 * (b << w) + (a >> 1) * 4
                m = self.vram[at:at + 4]
                c = (m[2 * (a & 1)], m[1], m[3]) if ctl >> 16 & 15 == 11 else (m[2 * (a & 1) + 1], m[0], m[2])
                four.append(c if not self.early else self.suite.rgb(self.tex.yuv(*c)))
        mix = lambda p, q, f, half, by: p * (16 - f) + q * f + half >> by       # noqa: E731
        out = [mix(mix(a, b, x, 4, 3), mix(c, d, x, 4, 3), y, 16, 5) for a, b, c, d in zip(*four)]
        return self.tex.yuv(*out) if not self.early else self.suite.argb(*out)


def run(model):
    res = tempfile.mkdtemp()
    runner = Runner(bm.Rig(model), res, out=open(os.devnull, "w"))
    runner.boot_state = {runner.rig.info.devices[0].name: {"r128_init": {"ok": True}}}
    runner.booted_for = runner._boot_key(runner.rig.info)
    for t in load_tests([os.path.join(ROOT, "device-tests", "rage128_3d_interp.py")]):
        model.tex, model.suite = t.module.T, t.module.S
        runner.run_test(t)
    runner.close()
    with open(os.path.join(res, "failures.jsonl")) as f:
        failed = [json.loads(line) for line in f]
    with open(os.path.join(res, "results.jsonl")) as f:
        rows = [{k: tex.plain(v) for k, v in json.loads(line).items()} for line in f]
    got = {(r["test"][12:], str(r["case"]), r["what"]): r for r in rows}
    return failed, got, res


def main():
    path = os.path.join(tempfile.mkdtemp(), "ucode.bin")
    with open(path, "wb") as f:
        f.write(r128_ucode.pack(pt.made_up_image()))
    os.environ["PCIPOKE_R128_UCODE"] = path
    check = pt.check
    failed, got, res = run(Card())
    check(not failed, f"every case runs {str(failed[:1])[:900]}")
    if "-v" in sys.argv:
        for k, v in got.items():
            print("    ", *k, str(v.get("value"))[:200])
    check(len(got["regs", "everything", "changed"]["value"]) == 24, "the registers that change")
    check(not got["regs", "colour", "second look"]["value"], "and stay")
    size = os.path.getsize(os.path.join(res, "files", "r128_interp_setup_any_registers"))
    check(size == 33 * 512, "registers for every triangle")
    size = os.path.getsize(os.path.join(res, "files", "r128_interp_setup_any_vertices"))
    check(size == 32 * 3 * 17 * 4, "and the vertices")
    right = lambda c: got["buffer", c, "right"]["value"]       # noqa: E731
    check(right("list-120") == right("indexed-120") == [0, 1, 2, 3], "dwords counted, all there")
    check(right("list-60") == [0, 1] and not right("list-12"), "and some missing")
    exact = got["divide", "random-0-7", "less than exact"]["value"]
    check(sum(n for d, n in exact if abs(d) <= 1) == 1024, f"quotients {exact}")
    first = got["table", "0", "steps"]
    check(first["torn"] == 0 and abs(first["value"][1][0] - (1 << 26) / 257) < 2, "and all their bits")
    size = os.path.getsize(os.path.join(res, "files", "r128_interp_plane_rhw-any_pictures"))
    check(size == 12 * 16384, "a picture for every triangle")
    mag = lambda u: [got["mag", f"{u}-{n}", "filter"]["value"] == "linear" for n in range(8)]       # noqa: E731
    odd = [False, True] * 4
    check(mag("first") == odd and mag("second") == [False, True, True, True] + odd[4:], "linear filters")
    failed, got, _ = run(Card(dwords=False, two=False, early=True))
    check(right("list-12") == [0, 1, 2, 3] and right("list-6") == [0, 1], "vertices counted")
    check(mag("second") == mag("first"), "both units alike")
    wrong = got["chroma", "vyuy-first", "wrong pixels"]["value"]
    names = {f["test"] for f in failed}
    check(names == {"r128_interp_chroma"} and not wrong["converted"], "and the other way to filter YUV shows")
    print(f"\n{pt.failures} failure(s)")
    return 1 if pt.failures else 0


if __name__ == "__main__":
    sys.exit(main())
