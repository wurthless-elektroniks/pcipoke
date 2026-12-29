"""Checks device-tests/rage128_2d_gradient.py against a made-up card (rage128_2d_scaler_test.py's, with the interpolators' registers in one order or another): does the suite find the registers, and does it
tell rules apart? From the repository's root: python3 harness-tests/rage128_2d_gradient_test.py [-v]. About a minute."""
import json
import os
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path[:0] = [HERE, os.path.join(ROOT, "client"), os.path.join(ROOT, "tools")]
import r128_ucode                               # noqa: E402
import rage128_2d_scaler_test as st             # noqa: E402
from pcipoke.runner import Runner, load_tests   # noqa: E402

pt, plain = st.pt, st.plain
THREE = ("across", "down", "start")
REAL = [(c, k) for c in "RGBstfA" for k in THREE]                # s, t, f: nobody knows what
BY_KIND = [(c, k) for k in THREE for c in "RGB"] + [("A", k) for k in THREE]


class Card(st.Card):
    """order: what 0x1A40-0x1A6C are. middle: colours are taken at a pixel's middle. carry: the starts move down a rectangle's rows. solid: SETUP_CNTL 5:3 1 fills with SOLID_COLOR. rect: which 2D triggers do it."""

    def __init__(self, order=REAL, middle=False, carry=True, solid=False, rect=(0x143C, 0x1598)):
        self.order, self.middle, self.moves, self.solid, self.rect = {w: 0x1A40 + 4 * n for n, w in enumerate(order)}, middle, carry, solid, rect
        super().__init__()

    def engine(self, off, v):
        r, R = self.r, self.suite.R
        if off == R.DP_GUI_MASTER_CNTL:                             # the scaler's mock only knows bit 27 clear
            fn = r[0x1CA0] & 0x300 if v >> 27 & 1 else 0
            super().engine(off, v)
            r[0x1CA0] |= fn
            r[R.DP_MIX] = v & 0xFF0000
            if r[self.suite.S.SETUP_CNTL] & 1:
                r[R.DP_CNTL] = 0
        elif off == R.DP_CNTL:
            super().engine(off, 0 if r[self.suite.S.SETUP_CNTL] & 1 else v)
        elif off == self.suite.S.SETUP_CNTL and v & 1:
            super().engine(off, v)
            r[R.DP_CNTL] = 0
        elif off == 0x19B4 and r[0x1CA0] >> 8 & 3 >= 2 or off in self.rect and r[0x1CA0] >> 8 & 3 >= 2:
            w, h = (v >> 16, v & 0x3FFF) if off == 0x1598 else (v & 0x3FFF, v >> 16)
            self.fill(w, h)
        elif off == R.DST_Y_X:
            super().engine(off, v)
            r[R.DST_X], r[R.DST_Y] = st.s14(v), st.s14(v >> 16)
        else:
            mine, self.suite = self.suite, getattr(self.suite, "V", self.suite)
            super().engine(off, v)
            self.suite = mine

    def fill(self, w, h):
        r, M, R = self.r, self.suite, self.suite.R
        signed = lambda v: (v & 0x1FFFFFF0 ^ 1 << 28) - (1 << 28)       # noqa: E731
        plane = {c: [signed(r[self.order[c, k]]) for k in ("start", "across", "down")] for c in "ARGB"}
        code = r[R.DP_GUI_MASTER_CNTL] >> 8 & 15
        name, bpp = {3: "1555", 4: "565", 15: "4444", 7: "332"}.get(code), {6: 4, 7: 1, 2: 1}.get(code, 2)
        pitch, x0, y0, tex, misc = r[R.DST_PITCH] * 8 * bpp, r[R.DST_X], r[R.DST_Y], r[0x1C9C], r[0x1CA0]
        right, down = (1 if r[R.DP_CNTL] & 1 else -1), (1 if r[R.DP_CNTL] & 2 else -1)
        rop, moved = r[R.DP_MIX] >> 16 & 255, {c: s + h * dy for c, (s, dx, dy) in plane.items()}
        if down < 0:
            plane = {c: (s + 2 * dy - 0x20, dx, dy) for c, (s, dx, dy) in plane.items()}
        colour = self.shade(plane)
        for j in range(h):
            for i in range(w):
                x, y = x0 + i * right, y0 + j * down
                if x < 0 or y < 0 or not (self.clip[0] <= x <= self.clip[2] and self.clip[1] <= y <= self.clip[3]):
                    continue
                at = y * pitch + x * bpp
                old = int.from_bytes(self.vram[at:at + bpp], "little")
                c = r[M.S.SOLID_COLOR] if self.solid and r[M.S.SETUP_CNTL] >> 3 & 7 == 1 else colour(i, j)
                if tex >> 10 & 1 and not c >> 24 > (misc & 255):
                    continue
                if tex >> 9 & 1:
                    c = M.V.blend(c, old, misc >> 16 & 15, misc >> 20 & 15)
                if code == 2:
                    c = c >> 16 & 255
                elif name:
                    half = r[0x1A00] >> 4 & 1 and name != "4444"
                    c = M.V.dithered(c, name, x, y) if tex >> 8 & 1 and r[0x1A00] >> 1 & 1 and name != "4444" else M.rounded(c, name) if half else M.V.shorten(c, name, M.X.SHORTEN["cut"])
                if not R.compare_pass(r[R.CLR_CMP_CNTL], r[R.CLR_CMP_MASK], r[R.CLR_CMP_CLR_SRC], 0, c if not x0 & 1 else colour(i + 1 if x == x0 else (x ^ 1) - x0, j), old, bpp):
                    continue
                c, mask = R.rop3(rop, r[R.DP_BRUSH_FRGD_CLR], c, old), r[R.DP_WRITE_MASK]
                self.vram[at:at + bpp] = (c & mask | old & ~mask & (1 << 8 * bpp) - 1).to_bytes(4, "little")[:bpp]
        if self.moves:
            for c in "ARGB":
                r[self.order[c, "start"]] = moved[c] & 0x1FFFFF0

    def shade(self, plane):
        def at(i, j):
            out = 0
            for c in "ARGB":
                s, dx, dy = plane[c]
                v = (s + i * dx + j * dy + ((dx + dy) // 2 if self.middle else 0) >> 16) % 512
                out = out << 8 | (0 if v >= 384 else min(v, 255))
            return out
        return at


def run(model, only=None):
    res = tempfile.mkdtemp()
    runner = Runner(pt.Rig(model), res, only=only, out=open(os.devnull, "w"))
    runner.boot_state = {runner.rig.info.devices[0].name: {"r128_init": {"ok": True}}}
    runner.booted_for = runner._boot_key(runner.rig.info)
    for t in load_tests([os.path.join(ROOT, "device-tests", "rage128_2d_gradient.py")]):
        model.suite = t.module
        if only is None or t.name in only:
            runner.run_test(t)
    runner.close()
    with open(os.path.join(res, "failures.jsonl")) as f:
        failed = [json.loads(line) for line in f]
    got = {}
    with open(os.path.join(res, "results.jsonl")) as f:
        for r in map(json.loads, f):
            got[r["test"][10:], str(r["case"]), r["what"]] = plain(r["value"])
    return failed, got, runner.summary


def main():
    path = os.path.join(tempfile.mkdtemp(), "ucode.bin")
    with open(path, "wb") as f:
        f.write(r128_ucode.pack(pt.made_up_image()))
    os.environ["PCIPOKE_R128_UCODE"] = path
    check, corner = pt.check, "the card's rules"
    failed, got, summary = run(Card())
    n = sum(sum(v.values()) for v in summary.values())
    check(not failed and n > 150, f"all {n} cases pass {[(f['test'], f['case'], f.get('check') or f.get('message')) for f in failed][:6]}")
    if "-v" in sys.argv:
        for k, v in got.items():
            if not k[2].startswith("file "):
                print("    ", *k, str(v)[:260])
    best = lambda test, case, what="fits": [n for n, v in got[test, case, what].items() if v[0] == 0]        # noqa: E731
    check(all(corner in best("walk", c) for c in ("small", "over", "under", "fast", "faster", "fractions", "start-fraction", "any", "wide")), "the walk")
    check(best("walk", "faster") == [corner] and "all bits" not in best("walk", "wide"), "other walks are told apart")
    check([c for c in ("scaler", "height-width", "width-height", "gmc-last", "gmc-last-without-bit27", "xp") if corner in best("trigger", c)] == ["scaler", "height-width", "width-height", "gmc-last", "xp"], "triggers")
    check("dithered" in best("trigger", "xp-565") and "cut" in best("dst", "565-cut") and "rounded" in best("dst", "1555-round") and "dithered" in best("dst", "332-table") and best("dst", "8bpp") == ["red"], "formats")
    check([best("again", c, "fits, the second one") for c in ("place", "starts")] == [["goes on, rows"], ["starts again"]], "a second rectangle")
    check([best("pixel", c)[0] for c in ("blend", "alpha-test", "xor", "write-mask", "compare")] == ["blended", "above 60", "xored", "masked", "by its pair"], "the pixel pipeline")
    check(corner in best("clip", "scissor") and corner in best("clip", "minus"), "clipping")
    for what, model, tests in [("another order", Card(order=BY_KIND), None), ("the middle", Card(middle=True), "the pixel's middle"), ("only the scaler's trigger", Card(rect=()), None), ("SOLID_COLOR", Card(solid=True), None)]:
        failed, got, _ = run(model, {f"r128_grad_{n}": None for n in ("walk", "trigger", "setup")})
        if what == "another order":
            check(corner in best("walk", "faster") and got["walk", "small", "registers"]["R down"] == "0x1a4c", what)
        elif tests:
            check(tests in best("walk", "fast") and corner not in best("walk", "fast"), what)
        elif "trigger" in what:
            check(corner in best("trigger", "scaler") and corner not in best("trigger", "height-width"), what)
        else:
            check(best("setup", "flat") == ["SOLID_COLOR"] and corner in best("setup", "gouraud"), what)
    print(f"\n{pt.failures} failure(s)")
    return 1 if pt.failures else 0


if __name__ == "__main__":
    sys.exit(main())
