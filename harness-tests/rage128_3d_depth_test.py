#!/usr/bin/env python3
"""device-tests/rage128_3d_depth.py against the mock card of rage128_3d_tri_test.py, given a Z buffer whose interpolation can be made coarse: the suite has to show it.
Says nothing about the real card.

    python3 harness-tests/rage128_3d_depth_test.py [-v]
"""
import json
import os
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, HERE)
import rage128_3d_tex_test as tex  # noqa: E402
import rage128_3d_tri_test as tri  # noqa: E402
import rage128_cce_pio_test as pt  # noqa: E402
import r128_ucode  # noqa: E402
from rage128_3d_stencil_test import OPS, TESTS  # noqa: E402
from rage128_scenes_test import Models  # noqa: E402
from pcipoke.runner import Runner, load_tests  # noqa: E402


class Card(tri.Card):
    """slope: Z's slopes are cut to multiples of this many 24-bit steps. low: 32-bit Z compares its low byte too. odd: bit 0 of Z_PITCH_C counts."""

    def __init__(self, slope=0, low=False, odd=True):
        self.slope, self.low, self.odd = slope, low, odd
        super().__init__()

    def unpack(self, fmt, d):
        return dict(super().unpack(fmt, d), z=tri.flt(d[2]))

    def triangle(self, fmt, vs, first, last):
        r, S = self.r, self.suite
        t, z, k = r[0x1C9C], r[0x1C98], r[0x1D40]
        before = bytes(self.vram[:16384])
        super().triangle(fmt, vs, first, last)
        if not t & 9:
            return
        base, pitch, width = r[0x1C90], (r[0x1C94] & (0x3FF if self.odd else 0x3FE)) * 8, z >> 1 & 3
        n, bits, at = ((2, 16, 0), (4, 24, 0), (4, 24, 8), (4, 24, 0))[width]
        pts = [v["at"] for v in vs]
        plane = S.plane(pts, [v["z"] for v in vs])
        if self.slope:
            (ax, ay), step = pts[0], self.slope / 2 ** 24
            sx, sy = [d // step * step for d in (plane(1, 0) - plane(0, 0), plane(0, 1) - plane(0, 0))]
            plane = lambda x, y: vs[0]["z"] + sx * (x - ax) + sy * (y - ay)       # noqa: E731
        for y, (lo, hi) in S.spans(pts).items():
            for x in range(lo, hi + 1):
                a, c = base + n * (y * pitch + x), 4 * (y * 64 + x)
                d = int.from_bytes(self.vram[a:a + n], "little")
                mine = min(int(max(plane(x + .5, y + .5), 0) * (1 << bits)), (1 << bits) - 1)
                near = not t & 1 or TESTS[z >> 4 & 7](mine << at, d if self.low and at else d & (1 << bits) - 1 << at)
                sten, ok = d >> 24, True
                if t >> 3 & 1 and width == 1:
                    ok, w = TESTS[z >> 12 & 7](k & k >> 16 & 255, sten & k >> 16 & 255), k >> 24
                    sten = OPS[z >> (16 if not ok else 20 if near else 24) & 7](sten, k & 255) & w | sten & ~w
                keep = d & ~((1 << bits) - 1 << at)
                if width == 1:
                    keep = sten << 24
                depth = mine << at if near and ok and t & 3 == 3 else d & (1 << bits) - 1 << at
                self.vram[a:a + n] = (keep | depth).to_bytes(n, "little")
                if not (near and ok):
                    self.vram[c:c + 4] = before[c:c + 4]


def run(model):
    res = tempfile.mkdtemp()
    runner = Runner(pt.Rig(model), res, out=open(os.devnull, "w"))
    runner.boot_state = {runner.rig.info.devices[0].name: {"r128_init": {"ok": True}}}
    runner.booted_for = runner._boot_key(runner.rig.info)
    for t in load_tests([os.path.join(ROOT, "device-tests", "rage128_3d_depth.py")]):
        model.suite = Models(t.module.S)
        t.module.S.SNAPS["4 bits, down"] = t.module.G.toward_zero(4)            # as the real card cuts
        runner.run_test(t)
    runner.close()
    with open(os.path.join(res, "failures.jsonl")) as f:
        failed = [json.loads(line) for line in f]
    with open(os.path.join(res, "results.jsonl")) as f:
        got = {(r["test"][11:], str(r["case"]), r["what"]): {k: tex.plain(v) for k, v in r.items()} for r in map(json.loads, f)}
    return failed, got


def main():
    path = os.path.join(tempfile.mkdtemp(), "ucode.bin")
    with open(path, "wb") as f:
        f.write(r128_ucode.pack(pt.made_up_image()))
    os.environ["PCIPOKE_R128_UCODE"] = path
    check = pt.check
    failed, got = run(Card())
    check(not failed, f"every case runs {str(failed[:1])[:600]}")
    if "-v" in sys.argv:
        for k, v in got.items():
            print("    ", *k, str(v["value"])[:300])
    planes = [v for (t, c, w), v in got.items() if t in ("plane", "size", "order", "split") and w == "error"]
    check(len(planes) == 92 and all(v["exact"] == v["pixels"] for v in planes), "an exact card has no pixel off")
    check(got["split", "odd-grid8", "error"]["pixels"] == 4096, "a grid covers the picture")
    z = dict(map(lambda row: (row[0], row[1]), got["value", "z24", "Z"]["value"]))
    check(z[1.0] == ["ffffff"] and z[.25] == ["400000"] and z[-1.0] == ["0"], "single values")
    check(got["value", "z32", "bits that changed"]["value"] == "ffffff00" and got["value", "z24-no-test", "bits that changed"]["value"] == "00000000", "bits that change")
    check(all(v["value"] == 0 for (t, c, w), v in got.items() if t == "test" and "expected" in w), "the Z test")
    check(got["st", "flat0", "texels off"]["value"][0][0] == 0 and len(got["st", "flat0", "texels off"]["value"]) == 1, "texels")
    check(got["rhw", "colour", "across"]["value"][8] in range(got["rhw", "colour", "across"]["straight"][8] - 1, got["rhw", "colour", "across"]["straight"][8] + 2), "colours are straight")
    pitches = lambda: [got["pitch", f"{w}-{p}", "pixels a row"]["value"] for w in ("z16", "z24") for p in (4, 5, 6, 7, 80, 81)]          # noqa: E731
    check(pitches() == [32, 40, 48, 56, 640, 648] * 2, "Z pitches, odd ones too")
    failed, got = run(Card(slope=16, low=True, odd=False))
    check(not failed, f"the same with a coarse card {str(failed[:1])[:600]}")
    e = got["plane", "steep", "error"]
    check(e["exact"] < e["pixels"] / 4 and min(row[0] for row in e["value"]) < -20, "coarse slopes show")
    check(got["test", "z32-3", "not drawn as expected"]["value"] > 100 and got["test", "z24-3", "not drawn as expected"]["value"] == 0, "and a low byte that counts")
    check(pitches() == [32, 32, 48, 48, 640, 640] * 2, "and a card that ignores bit 0")
    print(f"\n{pt.failures} failure(s)")
    return 1 if pt.failures else 0


if __name__ == "__main__":
    sys.exit(main())
