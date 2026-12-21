#!/usr/bin/env python3
"""device-tests/rage2_lines.py and tools/rage2_lines_report.py against a mock card that draws lines from the
registers, by default as the cards do (run 20261221-100709), with ties, last pixel, colour steps and patterns that
a test can change. Checks that the suite draws what it says and that the report tells the readings apart.

    python3 harness-tests/rage2_lines_test.py [-v]
"""
import os
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(ROOT, "client"))
sys.path.insert(0, os.path.join(ROOT, "tools"))
import rage2_dither_report as dr  # noqa: E402
import rage2_fields_test as ft  # noqa: E402
import rage2_lines_report as rep  # noqa: E402
from pcipoke.runner import Runner, load_tests  # noqa: E402

failures = 0


def check(cond, what):
    global failures
    print(("ok   " if cond else "FAIL ") + what)
    if not cond:
        failures += 1


class Model(ft.Model):
    """tie: a zero error steps "clear" (while DST_BRES_SIGN is clear), "never", "always" or by "octant"; drop:
    DST_LAST_PEL clear leaves the last pixel out; minor: the minor axis's increment counts; kills: cut pixels add to
    the dither carry; along: mono patterns run along the line."""

    def __init__(self, tie="clear", drop=True, minor=True, kills=True, along=False):
        super().__init__()
        self.tie, self.drop, self.minor, self.kills, self.along = tie, drop, minor, kills, along
        self.carry = [0, 0, 0]

    def write(self, off, v):
        if off == 0x0D0 and not v & 0x100:
            self.carry = [0, 0, 0]
        super().write(off, v)
        if off == 0x120 and not v & 0x80008000:
            self.bres()

    def rect(self):
        if (self.r.get(0x2D8, 0) >> 16) & 3 != 1:
            return super().rect()
        x0, y0 = self.dst_y_x >> 16, self.dst_y_x & 0x7FFF
        for y in range(y0, y0 + (self.hw & 0x7FFF)):
            for x in range(x0, x0 + ((self.hw >> 16) & 0x1FFF)):
                self.plot("2d", x, y, self.r[0x2C4] if self.bit(x, y) else self.r[0x2C0])

    def bit(self, col, row):
        return (self.r[0x280 + (row & 4)] >> (8 * (row & 3) + 7 - (col & 7))) & 1

    def bres(self):
        r = lambda o, b=32: ft.sext(self.r.get(o, 0), b)  # noqa: E731
        c, fcn, s3d = self.r[0x130], (self.r.get(0x1FC, 0) >> 6) & 3, self.r.get(0x1FC, 0)
        xs, ys, ymaj, sign = 1 if c & 1 else -1, 1 if c & 2 else -1, c & 4, c & 0x800
        x, y = ft.sext(self.dst_y_x >> 16, 13), ft.sext(self.dst_y_x, 15)
        err, inc, dec = r(0x124, 18), r(0x128, 18), r(0x12C, 18)
        n = self.lnth & 0x7FFF
        drawn = n - (1 if self.drop and not c & 0x20 else 0)
        zero = {"never": False, "always": True, "clear": not sign, "octant": not (sign and (xs > 0 if ymaj else ys > 0))}[self.tie]
        if fcn:
            err += inc
        col, xi, yi = ([r(o + 12 * k, 25) for k in range(3)] for o in (0x3C8, 0x3C0, 0x3C4))
        st = [[r(o + 24 * k, 28) for o in (0x354, 0x34C, 0x350)] for k in range(2)]
        z, zx, zy, zc = r(0x3EC, 29), r(0x3E4, 29), r(0x3E8, 29), self.r.get(0x14C, 0)
        sc = self.scissor("3d")
        for i in range(n):
            step = err > 0 or err == 0 and zero
            inside = sc[0] <= x <= sc[1] and sc[2] <= y <= sc[3]
            if i >= drawn:
                pass
            elif not fcn:
                colour = self.r[0x2C4]
                if (self.r[0x2D8] >> 16) & 3 == 1 and not (self.bit(i, 0) if self.along else self.bit(x, y)):
                    colour = self.r[0x2C0] if self.r[0x2D4] & 0x1F != 3 else None
                if self.r[0x2D4] >> 16 == 5:
                    a = (self.r[0x100] & 0xFFFFF) * 8 + (y * 128 + x) * 4
                    colour ^= int.from_bytes(self.vram[a:a + 4], "little")
                if colour is not None and not (c & 0x40 and not ymaj and not step):
                    self.plot("2d", x, y, colour)
            else:
                v = [rep.colour({"rgb": col, "x_inc": [0] * 3, "y_inc": [0] * 3, "ymaj": ymaj}, "each axis", 0, 0, 0, rep.DEFAULT)][0]
                if fcn == 2:
                    u, w = ((s[0] >> 21) & 31 for s in st)
                    t = int.from_bytes(self.vram[0x300000 + 2 * (32 * w + u):][:2], "little")
                    v = [dr._expand(k, 5, "replicate") for k in dr.channels(t, "555")]
                ok = inside
                if zc & 1:
                    a = (self.r[0x148] & 0xFFFFF) * 8 + (y * 128 + x) * 2
                    ok = ok and (z >> 12) < int.from_bytes(self.vram[a:a + 2], "little")
                if self.r[0x2D0] & 15 == 6:
                    value = v[0] << 16 | v[1] << 8 | v[2]
                else:
                    if s3d & 8:
                        self.carry = [0, 0, 0]
                    m = [dr.m_full(k, 5, j == 1) for j, k in enumerate(v)]
                    q = [min(31, (a + b) >> 4) for a, b in zip(m, self.carry)]
                    value = q[0] << 10 | q[1] << 5 | q[2]
                    if ok or self.kills:
                        self.carry = [(a + b) & 15 for a, b in zip(m, self.carry)]
                if ok:
                    self.plot("3d", x, y, value)
            if i == n - 1:                      # the registers stay at the last pixel
                break
            err += dec if step else inc
            if step and fcn:
                err += dec if err > 0 else inc
            if step or not ymaj:
                x = ft.sext(x + xs, 13)
                if self.minor or not ymaj:
                    col, z = [a + b for a, b in zip(col, xi)], z + zx
                    st = [[s[0] + s[1], s[1], s[2]] for s in st]
            if step or ymaj:
                y = ft.sext(y + ys, 15)
                if self.minor or ymaj:
                    col, z = [a + b for a, b in zip(col, yi)], z + zy
                    st = [[s[0] + s[2], s[1], s[2]] for s in st]
        self.dst_y_x = (x & 0x1FFF) << 16 | (y & 0x7FFF)
        self.r[0x124] = err & 0x3FFFF
        if fcn:
            self.r[0x3EC] = z & 0x1FFFFFFF
            for k in range(3):
                self.r[0x3C8 + 12 * k] = col[k] & 0x1FFFFFF
            for k in range(2):
                self.r[0x354 + 24 * k] = st[k][0] & 0x3FFFFE0


def run(model, only=None):
    rig = ft.Rig(model)
    res = tempfile.mkdtemp()
    runner = Runner(rig, res, out=open(os.devnull, "w"), only=only)
    runner.boot_state = {rig.info.devices[0].name: {"gu_init": {"ok": True, "vram_bytes": 4 << 20}}}
    runner.booted_for = runner._boot_key(rig.info)
    for t in load_tests([os.path.join(ROOT, "device-tests", "rage2_lines.py")]):
        if only is None or t.name in only:
            runner.run_test(t)
    runner.close()
    return runner.summary, res


def fits(res):
    data = rep.load(res)
    ims, stuck = rep.images(res, data)
    return ims, stuck, data


def main():
    s, res = run(Model())
    check(all(sum(v.values()) == v["pass"] for v in s.values()), f"every case passes ({ {k: v['pass'] for k, v in s.items()} })")
    ims, stuck, data = fits(res)
    check(not stuck, f"{len(ims)} images, none stuck")
    best = (rep.TIES[0], rep.COUNTS[0])
    plain = [i for i in ims if len(i.lines) == 1 and not any(i.lines[0].get(k) for k in ("poly", "pattern", "z"))
             and "bit31" not in i.case]
    check(all(not i.drawn() for i in ims if "bit31" in i.case), "LNTH bit 31: no line")
    check(all(best in rep.geometry(i) for i in plain), "every plain line is the walk's")
    geo = [rep.geometry(i) for i in plain]
    check(any(all((t, rep.COUNTS[0]) in g for t in rep.TIES) for g in geo) and
          all(any((t, rep.COUNTS[0]) not in g for g in geo) for t in rep.TIES[1:]),
          "and the ties tell the readings of a zero error apart")
    c3 = [i for i in plain if i.fmt == "8888" and i.lines[0].get("mode", "3d") == "3d"]
    check(all("each axis" in rep.colours(i, best) for i in c3) and sum(rep.colours(i, best) == ["each axis"] for i in c3) > 40,
          "colours and texels step with each axis, and only that fits the sloping lines")
    after = [rep.afterwards(i, best) for i in plain]
    check(all(set(a) <= {"last pixel", ""} for a in after), "position, error and interpolators stay at the last pixel")
    d = {c: [rep.dither(i, best) for i in ims if i.case == c] for c in ("dither", "dither_scissor", "dither_z", "dither_init")}
    cut = d["dither_scissor"] + d["dither_z"]
    check(all("every pixel adds" in f for f in d["dither"] + cut) and not any("drawn pixels add" in f for f in cut),
          "the dither carry: cut pixels add")
    pp = "DITHER_INIT restarts it per pixel"
    check(all(pp in f for f in d["dither_init"]) and [pp] in d["dither_init"],
          "DITHER_INIT per pixel: found (on a steep line every pixel is a new row)")
    check(all("each axis" in rep.z_line(i, best) for i in ims if i.case == "z"), "Z along a line")
    poly = [rep.polygon(i) for i in ims if i.case == "poly"]
    check(all(any(n.startswith(rep.POLYGON) for n in f) for f in poly), "polygon lines: the pixels before a step of Y")
    pat, why = rep.pattern_of(res, data)
    check(why is None and all("by screen position" in rep.pattern(i, pat, best)[0] for i in ims if i.lines[0].get("pattern")),
          "patterns by screen position")
    text = rep.report(res, verbose=True)
    check("## Pixels" in text and "## Registers after a line" in text and "## DST_POLYGON_EN" in text, "report renders")

    for tie, name in (("always", "always"), ("never", "never"), ("octant", rep.TIES[3])):
        ims, _, _ = fits(run(Model(tie=tie), {"rage2_line_octants": None})[1])
        geo = [rep.geometry(i) for i in ims]
        check(all((name, rep.COUNTS[0]) in g for g in geo) and not all(best in g for g in geo), f"a zero error that steps ({name}): found")
    ims, _, _ = fits(run(Model(drop=False), {"rage2_line_length": {"3d-short", "2d-short"}})[1])
    check(all((rep.TIES[0], rep.COUNTS[1]) in rep.geometry(i) for i in ims), "a card that ignores DST_LAST_PEL: found")
    ims, _, _ = fits(run(Model(minor=False), {"rage2_line_octants": {"3d-e_s", "3d-s_w"}, "rage2_line_texture": {"e_s"}})[1])
    check(all("major axis only" in rep.colours(i, best) for i in ims), "a card that steps colours by the major axis only: found")
    ims, _, _ = fits(run(Model(kills=False), {"rage2_line_clip": {"dither_scissor"}})[1])
    check(all(rep.dither(i, best) == ["drawn pixels add"] for i in ims), "a card whose cut pixels don't add: found")
    ims, _, data = fits(run(Model(along=True), {"rage2_line_2d": {"mono"}, "rage2_line_pattern_fill": None})[1])
    pat = [[None] * 8] * 8
    mock = Model()
    mock.r[0x280], mock.r[0x284] = 0x0F35A1C7, 0x9B62E813
    pat = [[bool(mock.bit(x, y)) for x in range(8)] for y in range(8)]
    check(all("along the line, row 0 from column 0" in rep.pattern(i, pat, best)[0] for i in ims), "patterns along the line: found")
    if "-v" in sys.argv:
        print(rep.report(res))
    print(f"\n{failures} failure(s)")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
