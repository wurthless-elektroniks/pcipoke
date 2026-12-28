#!/usr/bin/env python3
"""device-tests/rage128_3d_stencil.py against the mock card of rage128_3d_tri_test.py, given a Z and stencil buffer that works
as OpenGL describes it, and with ways a card might differ: the log has to tell them apart. "mask" is how the card was in run 20261227-133233.

    python3 harness-tests/rage128_3d_stencil_test.py [-v]
"""
import json
import os
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, HERE)
import rage128_3d_tri_test as tri  # noqa: E402
import rage128_cce_pio_test as pt  # noqa: E402
import r128_ucode  # noqa: E402
from rage128_scenes_test import Models  # noqa: E402
from pcipoke.runner import Runner, load_tests  # noqa: E402

TESTS = [lambda a, b: False, lambda a, b: a < b, lambda a, b: a <= b, lambda a, b: a == b, lambda a, b: a >= b, lambda a, b: a > b,
         lambda a, b: a != b, lambda a, b: True]
OPS = [lambda s, r: s, lambda s, r: 0, lambda s, r: r, lambda s, r: min(s + 1, 255), lambda s, r: max(s - 1, 0), lambda s, r: s ^ 255,
       lambda s, r: s, lambda s, r: s]


class Card(tri.Card):
    """quirk: "z-write" needs Z write on to write the stencil, "z-test" takes Z failed when the test is off, "mask" keeps Z and
    stencil if the plane mask's top byte is 0, and writes Z only with the test on."""

    def __init__(self, quirk=None):
        self.quirk = quirk
        super().__init__()

    def triangle(self, fmt, vs, first, last):
        r, S = self.r, self.suite
        t, z, k = r[0x1C9C], r[0x1C98], r[0x1D40]
        mask, base, w = r[0x1D44], r[0x1C90], (r[0x1C94] & 0x3FF) * 8
        (ax, ay), (bx, by), (cx, cy) = (v["at"] for v in vs)
        front = ((bx - ax) * (cy - ay) - (by - ay) * (cx - ax) < 0) == bool(r[0x71C] & 1)
        if self.fn != 2 or r[0x71C] >> (3 if front else 1) & 3 != 3:
            return
        cb, zb = (4 if r[S.R.DP_GUI_MASTER_CNTL] >> 8 & 15 == 6 else 2), 4 if z >> 1 & 3 else 2
        colour = r.get(0x1BC8, 0) if r[0x71C] >> 5 & 3 == 0 else 0xFFFFFFFF
        for y, (lo, hi) in S.spans([v["at"] for v in vs]).items():
            for x in range(lo, hi + 1):
                a, c = base + zb * (y * w + x), cb * (y * 64 + x)
                d = int.from_bytes(self.vram[a:a + zb], "little")
                depth, sten, mine = (d & 0xFFFFFF, d >> 24, 0x800000) if zb == 4 else (d, 0, 0x8000)
                near = not t & 1 or TESTS[z >> 4 & 7](mine, depth)
                if t >> 3 & 1:
                    m = k >> 16 & 255
                    ok = TESTS[z >> 12 & 7](k & m, sten & m)
                    passed = near and not (self.quirk == "z-test" and not t & 1)
                    new = OPS[z >> (16 if not ok else 20 if passed else 24) & 7](sten, k & 255)
                    if self.quirk != "z-write" or t & 2:
                        sten = new
                    near = near and ok
                if near and t & 2 and (t & 1 or self.quirk != "mask"):
                    depth = mine
                if self.quirk != "mask" or mask >> 24:
                    self.vram[a:a + zb] = (sten << 24 | depth).to_bytes(zb, "little")
                if near:
                    old = int.from_bytes(self.vram[c:c + cb], "little")
                    self.vram[c:c + cb] = ((old & ~mask | colour & mask) & (1 << 8 * cb) - 1).to_bytes(cb, "little")


def run(model):
    res = tempfile.mkdtemp()
    runner = Runner(pt.Rig(model), res, out=open(os.devnull, "w"))
    runner.boot_state = {runner.rig.info.devices[0].name: {"r128_init": {"ok": True}}}
    runner.booted_for = runner._boot_key(runner.rig.info)
    for t in load_tests([os.path.join(ROOT, "device-tests", "rage128_3d_stencil.py")]):
        model.suite = Models(t.module.S)
        runner.run_test(t)
    runner.close()
    with open(os.path.join(res, "failures.jsonl")) as f:
        failed = [json.loads(line) for line in f]
    with open(os.path.join(res, "results.jsonl")) as f:
        got = {(r["case"], r["what"]): r["value"] for r in map(json.loads, f)}
    return failed, got


def main():
    path = os.path.join(tempfile.mkdtemp(), "ucode.bin")
    with open(path, "wb") as f:
        f.write(r128_ucode.pack(pt.made_up_image()))
    os.environ["PCIPOKE_R128_UCODE"] = path
    check = pt.check

    def row(got, case):
        return [tuple(got[case, f"Z {z}"][k] for k in ("stencil", "Z", "colour") if k in got[case, f"Z {z}"]) for z in ("7fffff", "800000", "800001")]

    failed, got = run(Card())
    check(not failed, f"every case runs {str(failed[:1])[:600]}")
    if "-v" in sys.argv:
        for k, v in got.items():
            print("    ", *k, v)
    yes, no, fail = ("replace", "written", "drawn"), ("increment", "kept", "kept"), ("invert", "kept", "kept")
    check(row(got, "test-write-all-pass") == [no, no, yes] and row(got, "test-write-all-fail") == [fail] * 3, "Z passed, Z failed and stencil failed")
    check(row(got, "notest-nowrite-none-pass") == [("replace", "kept", "kept")] * 3, "without Z test and write, colour masked")
    check(row(got, "as-is") == [("replace", "kept", "kept")] * 3 and row(got, "zfail-3") == [("increment", "kept", "kept")] * 2 + [("keep", "written", "drawn")],
          "Chess's draw and the operations")
    check(row(got, "565-z16-ffffffff") == [("kept", "kept")] * 2 + [("kept", "kept")] and got["565-z16-ffffffff", "Z f00000"] == {"Z": "written", "colour": "drawn"},
          "a 16-bit Z buffer")
    check(all(got[c, "outside"] in (0, {"value": 0, "hex": "0x0"}) for c, w in got if w == "outside"), "nothing outside the rectangle")
    kept = {}
    for quirk in ("z-write", "z-test", "mask"):
        failed, got = run(Card(quirk))
        kept[quirk] = [c for c in ("as-is", "z-write", "z-test", "z-always", "zfail-replace", "mask-all") if row(got, c)[2][0] == "keep"]
        check(not failed and kept[quirk][0] == "as-is", f"{quirk}: no mark in {kept[quirk]}")
        if quirk == "mask":
            check(row(got, "8888-z24-01000000")[2][:2] == ("replace", "written") and row(got, "8888-z24-00ff0000")[2][:2] == ("keep", "kept"), "and the mask bits are told apart")
    check(len(set(map(tuple, kept.values()))) == 3, "the three are told apart")
    print(f"\n{pt.failures} failure(s)")
    return 1 if pt.failures else 0


if __name__ == "__main__":
    sys.exit(main())
