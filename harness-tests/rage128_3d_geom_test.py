#!/usr/bin/env python3
"""device-tests/rage128_3d_geom.py against a mock card with known rules for lines, points and the stipple: the suite has to find them.
Says nothing about the real card.

    python3 harness-tests/rage128_3d_geom_test.py [-v]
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
from pcipoke.runner import Runner, load_tests  # noqa: E402

SIZES, MISC = tri.SIZES, tri.MISC


def signed(v, n):
    return v - (1 << n) if v >> n - 1 else v


class Card(tri.Card):
    """along, across, diagonal: the rule for lines, as the suite names them; last: the rule with SU_POLY_LINE_NOT_LAST clear. point: what is added to
    a point before its pixel is taken. zero: positions are cut toward 0. x, y: BRUSH_Y_X's fields for the stipple. order: its bits.
    offset: WINDOW_XY_OFFSET counts. wild: some lines go astray."""

    def __init__(self, along="floor", across="centre up", diagonal="diagonal x", last="floor+", point=0, zero=True, x=0, y=8, order="bytes first to last, each from bit 7",
                 offset=True, wild=False):
        self.rule, self.last, self.point, self.zero, self.x, self.y, self.order, self.offset, self.wild = \
            (along, across, diagonal), last, point, zero, x, y, order, offset, wild
        super().__init__()

    def packet(self, op, p):
        if op != 0x25:
            return super().packet(op, p)
        G, fmt, cntl, data, r = self.geom, p[0], p[1], p[2:], self.r
        assert cntl >> 4 & 3 == 3 and self.fn == 2
        fpu, setup = r[0x71C], r[0x1BC4]
        assert (fpu >> 7 & 1) == (setup >> 19 & 1), "the sub-pixel bits disagree"
        size, vs = 3 + sum(n for i, n in enumerate(SIZES) if fmt >> i & 1), []
        assert len(data) == size * (cntl >> 16), "vertex size"
        off = r.get(0x1BCC, 0) if self.offset else 0
        for k in range(cntl >> 16):
            v = self.unpack(fmt, data[k * size:(k + 1) * size])
            vs.append(v)
        self.snap = f"{4 if setup >> 19 & 1 else 2} bits, " + ("nearest" if fpu >> 15 & 1 else "to zero" if self.zero else "down")
        for v in vs:
            v["at"] = tuple(self.suite.SNAPS[self.snap](n) / 256 + signed(o, 16) / 16 for n, o in zip(v["at"], (off >> 16, off & 0xFFFF)))
        prim, shade = cntl & 15, fpu >> 5 & 3
        pick = (lambda g: g[-1 if fpu >> 14 & 1 else 0]["c"]) if shade == 1 else (lambda g: None)
        if shade == 0:
            c = r[0x1BC8]
            pick = lambda g: (c >> 16 & 255, c >> 8 & 255, c & 255, c >> 24)     # noqa: E731
        s = self.surface()
        if prim == 1:
            for v in vs:
                self.dot(s, v, pick([v]))
        elif prim in (2, 3):
            for i in range(0, len(vs) - 1, 2 if prim == 2 else 1):
                self.line(s, vs[i], vs[i + 1], pick(vs[i:i + 2]))
        elif prim in (4, 7):
            for i in range(0, len(vs) - 2, 3):
                self.polygon(G, s, vs[i:i + 3], pick(vs[i:i + 3]))
        self.put(s)

    def plot(self, s, x, y, c, pattern=True):
        r, lo = self.r, self.clip()
        if not (lo[0] <= x <= lo[2] and lo[1] <= y <= lo[3]):
            return
        if pattern and self.gmc >> 4 & 15 == 9:
            at = r.get(self.geom.BRUSH_Y_X, 0)
            row = r.get(self.geom.BRUSH_DATA0 + 4 * (y + (at >> self.y & 31) & 31), 0)
            if not row >> self.geom.BIT_ORDERS[self.order](x + (at >> self.x & 31) & 31) & 1:
                return
        c = c[3] << 24 | c[0] << 16 | c[1] << 8 | c[2]
        if r[0x1C9C] >> 9 & 1:                                  # ONE, ONE
            c = min(c + (s.get(x, y) & 0xFFFFFF), 0xFFFFFFFF)
        s.set(x, y, c)

    def dot(self, s, v, c):
        q = self.suite.SNAPS[self.snap]
        x, y = (int((q(n) / 256 + self.point) // 1) for n in v["at"])
        self.plot(s, x, y, c or v["c"], False)

    def line(self, s, a, b, c):
        G, q = self.geom, self.suite.SNAPS[self.snap]
        along = self.rule[0] if self.r[0x1BC4] >> 18 & 1 else self.last
        ends = [tuple(q(n) / 256 for n in v["at"]) for v in (a, b)]
        rule = ", ".join(("uncut", along) + (self.rule[1:] if along not in G.WHOLE else ("-", "diagonal -")))
        m = 0 if abs(ends[1][0] - ends[0][0]) >= abs(ends[1][1] - ends[0][1]) else 1
        for p in G.line_pixels(rule, *ends):
            k = (p[m] + .5 - ends[0][m]) / (ends[1][m] - ends[0][m] or 1)
            col = c or [tri.channel(int(u + (v - u) * k // 1)) for u, v in zip(a["c"], b["c"])]
            self.plot(s, p[0], p[1] + (3 if self.wild and p[0] % 7 == 0 and p[1] < 60 else 0), col, False)

    def polygon(self, G, s, vs, c):
        fpu, pts = self.r[0x71C], [v["at"] for v in vs]
        (ax, ay), (bx, by), (cx, cy) = pts
        front = ((bx - ax) * (cy - ay) - (by - ay) * (cx - ax) < 0) == bool(fpu & 1)
        fn = fpu >> (3 if front else 1) & 3
        if fn == 1:
            for v in vs:
                self.dot(s, v, c)
        elif fn == 2:
            for i in range(3):
                self.line(s, vs[i], vs[(i + 1) % 3], c)
        elif fn == 3:
            for x, y in self.suite.pixels(self.suite.spans(pts, snap=self.snap)):
                self.plot(s, x, y, c or vs[0]["c"])


def run(model, only=None):
    res = tempfile.mkdtemp()
    runner = Runner(pt.Rig(model), res, only=only, out=open(os.devnull, "w"))
    runner.boot_state = {runner.rig.info.devices[0].name: {"r128_init": {"ok": True}}}
    runner.booted_for = runner._boot_key(runner.rig.info)
    for t in load_tests([os.path.join(ROOT, "device-tests", "rage128_3d_geom.py")]):
        model.geom, model.suite = t.module, t.module.S
        if only is None or t.name in only:
            runner.run_test(t)
    runner.close()
    with open(os.path.join(res, "failures.jsonl")) as f:
        failed = [json.loads(line) for line in f]
    with open(os.path.join(res, "results.jsonl")) as f:
        got = {(r["test"], str(r["case"]), r["what"]): r for r in map(json.loads, f)}
    return failed, got, runner.summary


def plain(v):
    if isinstance(v, dict):
        return v["value"] if set(v) == {"value", "hex"} else {k: plain(x) for k, x in v.items()}
    return [plain(x) for x in v] if isinstance(v, list) else v


def common(got, how):
    """The rules that fit every case of lines with these bits."""
    sets = [set(plain(v["value"])) for k, v in got.items() if k[0] == "r128_geom_line" and k[2] == "rules that fit" and k[1].endswith("/" + how)]
    return set.intersection(*sets)


def main():
    path = os.path.join(tempfile.mkdtemp(), "ucode.bin")
    with open(path, "wb") as f:
        f.write(r128_ucode.pack(pt.made_up_image()))
    os.environ["PCIPOKE_R128_UCODE"] = path
    check = pt.check

    failed, got, summary = run(Card())
    n = sum(sum(v.values()) for v in summary.values())
    check(not failed and n > 100, f"all {n} cases pass {str(failed[:2])[:1200]}")
    if "-v" in sys.argv:
        for k, v in got.items():
            if k[2] not in ("lines", "points"):
                print("    ", *k, str(plain(v["value"]))[:260])
    check(common(got, "4bit") == {"16ths, floor, centre up, diagonal x"}, f"the rule for lines {sorted(common(got, '4bit'))}")
    check(common(got, "4bit-last") == {"16ths, floor+, centre up, diagonal x"}, f"with the last pixel {sorted(common(got, '4bit-last'))}")
    check(common(got, "2bit") == {"quarters, floor, centre up, diagonal x"}, f"two sub-pixel bits {sorted(common(got, '2bit'))}")
    pattern = lambda c: plain(got["r128_geom_stipple", c, "pattern"]["value"])      # noqa: E731
    bits, want = "bytes first to last, each from bit 7", {"none": (0, 0), "4:0": (5, 0), "12:8": (0, 3), "20:16": (0, 0), "28:24": (0, 0), "all": (9, 6)}
    check(all(pattern(f"{k}/msb") == [[bits, *v, "first row first"]] for k, v in want.items()), "the stipple's origin and bits")
    rounding = {}
    for (test, case, what), v in got.items():
        if test == "r128_geom_cover" and what == "roundings":
            kind = case.split("/")[0]
            rounding[kind] = rounding.get(kind, set(plain(v["value"]))) & set(plain(v["value"]))
    check(rounding["negative"] == {"4 bits, to zero"} and rounding["negative-2bit"] == {"2 bits, to zero"} and rounding["round"] == {"4 bits, nearest"}
          and rounding["round-2bit"] == {"2 bits, nearest"} and all(rounding.values()), f"roundings {rounding}")
    check(all(not d["only here"] and not d["only alone"] for k, v in got.items() if k[2] == "against the parts alone" for d in plain(v["value"])), "faces are their parts")
    check(plain(got["r128_geom_type2", "9", "triangles"]["value"]) == [[0, 1, 2], [3, 4, 5], [6, 7, 8]], "primitive 7 taken as a list")

    for along, across, diagonal in (("centres", "dda", "diagonal y"), ("card", "-", "diagonal -"), ("floor", "bresenham down", "diagonal x"), ("diamond", "-", "diagonal -")):
        failed, got, _ = run(Card(along, across, diagonal), {"r128_geom_line": None})
        fits = common(got, "4bit")
        if "bresenham" in across:                               # it only knows whole pixels, so other cuts and diagonals can fit as well
            fits = {f"16ths, {along}, {across}, {diagonal}"} if all(f", {along}, {across}, " in r for r in fits) else fits
        check(fits == {f"16ths, {along}, {across}, {diagonal}"}, f"{along}, {across}: {sorted(fits)}")
    _, got, _ = run(Card(zero=False, x=16, y=0, order="bit x", point=.5), {"r128_geom_cover": None, "r128_geom_stipple": None, "r128_geom_point": None})
    check(all("4 bits, down" in plain(v["value"]) and "4 bits, to zero" not in plain(v["value"]) for k, v in got.items() if k[2] == "roundings" and k[1].startswith("negative/")),
          "positions cut down are told apart")
    check(pattern("all/lsb") == [["bit x", 13, 9, "first row first"]], f"another stipple {pattern('all/lsb')}")
    check(len(plain(got["r128_geom_point", "x", "pixels, from the point's own"]["value"])) == 2, "points rounded to nearest show")
    failed, _, _ = run(Card(wild=True), {"r128_geom_line": None})
    check(len(failed) > 20, "lines that go astray fail")
    print(f"\n{pt.failures} failure(s)")
    return 1 if pt.failures else 0


if __name__ == "__main__":
    sys.exit(main())
