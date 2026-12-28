#!/usr/bin/env python3
"""device-tests/rage128_3d_tri.py against a mock CCE that draws 3D_RNDR_GEN_PRIM triangles
with the registers behaving as they did on a card in run 20261227-125530. It checks that the suite
sends what it means to and that it notices a card that differs.

    python3 harness-tests/rage128_3d_tri_test.py [-v]
"""
import json
import os
import struct
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, HERE)
import rage128_cce_2d_test as two  # noqa: E402
import rage128_cce_pio_test as pt  # noqa: E402
import r128_ucode  # noqa: E402
from pcipoke.runner import Runner, load_tests  # noqa: E402

MISC, SCALE = 0x1CA0, 0x1A00
SETUP, SETUP_PM4, PM4_BITS = 0x1BC4, 0x1BD4, 0x3FC1B8
LOCKED = (0x1BC8, 0x1BCC)                                       # SOLID_COLOR, WINDOW_XY_OFFSET
SIZES = (1, 3, 1, 1, 3, 1, 1, 2, 2, 1)                          # dwords for each vertex format bit


def flt(d):
    return struct.unpack("<f", struct.pack("<I", d))[0]


def channel(v):
    return min(max(v, 0), 255)


class Card(two.Cce):
    """at: the sample point. rounding: a float colour to 8 bits, one of the suite's names. alias: SCALE_3D_FN is one field in both
    registers. lock: the registers that can't be written while it is 0. bgr: colours come blue first. face: which area sign is clockwise.
    slot: 0 takes every texture from slot 0. vertex: extra dwords a vertex takes. persp: False never divides by RHW.
    first: flat shading takes the first vertex whatever bit 14 says. strip: False doesn't swap a strip's every other triangle."""
    modes = (1, 3, 5, 7, 15)

    def __init__(self, at=(.5, .5), rounding="x 256, down", alias=True, lock=LOCKED, bgr=True, face=1, slot=None, vertex=0, persp=True,
                 first=False, strip=True):
        self.at, self.rounding, self.alias, self.lock, self.bgr, self.face, self.slot = at, rounding, alias, lock, bgr, face, slot
        self.vertex, self.persp, self.first, self.strip = vertex, persp, first, strip
        super().__init__()

    def write(self, off, v):
        if off == 0x71C:
            return self.engine(off, v)
        super().write(off, v)

    fn = property(lambda self: self.r.get(MISC, 0) >> 8 & 3)

    def engine(self, off, v):
        R = self.suite.R
        if off in self.lock and not self.fn:
            return
        if off in (SETUP, SETUP_PM4):
            self.r[SETUP] = self.r[SETUP_PM4] = v & (0x3FFFFF if off == SETUP else PM4_BITS)
            return
        if off in (R.DP_GUI_MASTER_CNTL, 0x1C84):
            super().engine(R.DP_GUI_MASTER_CNTL, v)
            if not v >> 27 & 1:
                self.function(0)
        elif off == 0x1C80:
            self.po(R.DST_OFFSET, v)
        elif off in (0x1C88, 0x1C8C):
            super().engine(R.SC_TOP_LEFT if off == 0x1C88 else R.SC_BOTTOM_RIGHT, v)
        else:
            super().engine(off, v)
            if off == MISC and self.alias:
                self.function(v >> 8 & 3)
            if off == SCALE and self.alias:
                self.function(v >> 6 & 3)
            if off == 0x1D44:
                self.r[R.DP_WRITE_MASK] = v

    def function(self, n):
        self.r[MISC] = self.r.get(MISC, 0) & ~0x300 | n << 8
        if self.alias:
            self.r[SCALE] = self.r.get(SCALE, 0) & ~0xC0 | n << 6

    def packet(self, op, p):
        if op != 0x25:
            return super().packet(op, p)
        fmt, cntl, data = p[0], p[1], p[2:]
        assert cntl >> 4 & 3 == 3, "not an inline walk"
        size, vs = 3 + self.vertex + sum(n for i, n in enumerate(SIZES) if fmt >> i & 1), []
        for k in range(cntl >> 16):
            d = data[k * size:(k + 1) * size]
            if len(d) < size:
                break
            vs.append(self.unpack(fmt, d))
        prim, tris = cntl & 7, []
        for i in range(2, len(vs)):
            if prim == 4 and i % 3 == 2:
                tris.append((vs[i - 2:i + 1], vs[i - 2], vs[i]))
            elif prim == 5:
                tris.append(([vs[0], vs[i - 1], vs[i]], vs[i - 1], vs[i]))
            elif prim == 6:
                tri = [vs[i - 1], vs[i - 2], vs[i]] if i & 1 and self.strip else vs[i - 2:i + 1]
                tris.append((tri, vs[i - 2], vs[i]))
        for tri, first, last in tris:
            self.triangle(fmt, tri, first, last)

    def unpack(self, fmt, d):
        v = {"at": (flt(d[0]), flt(d[1])), "w": 1.0, "c": (255, 255, 255, 255), "s": (0, 0, 0), "f": 1.0, "st": (0, 0)}
        d, r = d[3:], self.suite.COLOUR_ROUNDINGS[self.rounding]
        rgb = [255] * 3
        alpha = 255
        for i, n in enumerate(SIZES):
            if not fmt >> i & 1:
                continue
            f, d = d[:n], d[n:]
            if i == 0:
                v["w"] = flt(f[0])
            elif i in (1, 4):
                c = [channel(r(flt(x))) for x in (f[::-1] if self.bgr else f)]
                rgb, v["s"] = (c, v["s"]) if i == 1 else (rgb, c)
            elif i == 2:
                alpha = channel(r(flt(f[0])))
            elif i == 3:
                rgb, alpha = [f[0] >> 16 & 255, f[0] >> 8 & 255, f[0] & 255], f[0] >> 24
            elif i == 5:
                v["f"] = flt(f[0])
            elif i == 6:
                v["f"], v["s"] = (f[0] >> 24) / 255, [f[0] >> 16 & 255, f[0] >> 8 & 255, f[0] & 255]
            elif i == 7:
                v["st"] = flt(f[0]), flt(f[1])
        v["c"] = (*rgb, alpha)
        return v

    def triangle(self, fmt, tri, first, last):
        r, S = self.r, self.suite
        if self.fn != 2:
            return
        setup = r.get(0x71C, 0)
        apart = 4 ** ((setup >> 7 & 1) - (r.get(SETUP, 0) >> 19 & 1))       # the sub-pixel bits disagree
        pts = [(v["at"][0] * apart, v["at"][1] * apart) for v in tri]
        (ax, ay), (bx, by), (cx, cy) = pts
        area = ((bx - ax) * (cy - ay) - (by - ay) * (cx - ax)) * self.face
        front = area < 0 if setup & 1 else area > 0
        if setup >> (3 if front else 1) & 3 != 3:
            return
        shade, fn = setup >> 5 & 3, r.get(0x1BC4, 0) >> 3 & 7
        if shade == 0:
            c = r.get(0x1BC8, 0)
            cols = [(c >> 16 & 255, c >> 8 & 255, c & 255, c >> 24)] * 3
        elif shade == 1:
            cols = [(last if setup >> 14 & 1 and not self.first else first)["c"]] * 3
        else:
            cols = [tri[fn - 1]["c"]] * 3 if 1 <= fn <= 3 else [v["c"] for v in tri]
        def at(values):
            return S.plane(pts, values)
        ch = [at([c[i] for c in cols]) for i in range(4)]
        sp, fog = [at([v["s"][i] for v in tri]) for i in range(3)], at([v["f"] for v in tri])
        persp = self.persp and not r.get(0x1CB0, 0) >> 14 & 1
        ws = [v["w"] if persp else 1.0 for v in tri]
        direct = r.get(0x1BC4, 0) >> 9 & 1
        w = at(ws)
        st = [at([v["st"][i] * (1 if direct else m) for v, m in zip(tri, ws)]) for i in (0, 1)]
        cntl, s = r.get(0x1C9C, 0), self.surface()
        clip = self.clip()
        for y, (lo, hi) in S.spans(pts, *self.at).items():
            for x in range(max(lo, clip[0]), min(hi, clip[2]) + 1):
                if not clip[1] <= y <= clip[3]:
                    continue
                px, py = x + self.at[0], y + self.at[1]
                c = [channel(round(f(px, py))) for f in ch]
                if cntl >> 4 & 1:
                    q = w(px, py)
                    t = self.texel(st[0](px, py) / q, st[1](px, py) / q)
                    c = [t >> 16 & 255, t >> 8 & 255, t & 255, t >> 24]
                if cntl >> 11 & 1:
                    c[:3] = [min(a + round(f(px, py)), 255) for a, f in zip(c, sp)]
                if cntl >> 7 & 1:
                    f, k = fog(px, py), r.get(0x1CAC, 0)
                    c[:3] = [round(a * f + b * (1 - f)) for a, b in zip(c, (k >> 16 & 255, k >> 8 & 255, k & 255))]
                s.set(x, y, c[3] << 24 | c[0] << 16 | c[1] << 8 | c[2])
        self.put(s)

    def texel(self, u, v):
        k = self.r[0x1CB8]
        pitch, size, height, least = (k >> i & 15 for i in (0, 4, 8, 12))
        base = self.r[0x1CBC + 4 * (size - least if self.slot is None else self.slot)]
        u, v = int(u * (1 << size) // 1) & (1 << size) - 1, int(v * (1 << height) // 1) & (1 << height) - 1
        a = base + 4 * ((v << pitch) + u)
        return int.from_bytes(self.vram[a:a + 4], "little")


def run(model):
    res = tempfile.mkdtemp()
    runner = Runner(pt.Rig(model), res, out=open(os.devnull, "w"))
    runner.boot_state = {runner.rig.info.devices[0].name: {"r128_init": {"ok": True}}}
    runner.booted_for = runner._boot_key(runner.rig.info)
    for t in load_tests([os.path.join(ROOT, "device-tests", "rage128_3d_tri.py")]):
        model.suite = t.module
        runner.run_test(t)
    runner.close()
    with open(os.path.join(res, "failures.jsonl")) as f:
        failed = {(r["test"], str(r["case"])): r for r in map(json.loads, f)}
    with open(os.path.join(res, "results.jsonl")) as f:
        got = {(r["test"], str(r["case"]), r["what"]): r for r in map(json.loads, f)}
    return failed, got, runner.summary


def main():
    path = os.path.join(tempfile.mkdtemp(), "ucode.bin")
    with open(path, "wb") as f:
        f.write(r128_ucode.pack(pt.made_up_image()))
    os.environ["PCIPOKE_R128_UCODE"] = path
    check = pt.check
    log = "-v" in sys.argv

    def tests(failed):
        return sorted({k[0] for k in failed})

    failed, got, summary = run(Card())
    n = sum(sum(v.values()) for v in summary.values())
    check(not failed, f"the card as measured: all {n} cases pass " + "; ".join(f"{k}: {v}"[:300] for k, v in list(failed.items())[:4]))
    if log:
        for k, v in got.items():
            print("    ", *k, str(v["value"])[:200])
    every = [{tuple(p["value"] if isinstance(p, dict) else p for p in q) for q in got["r128_tri_cover", str(i), "sample points"]["value"]["4 bits, down"]}
             for i in range(16)]
    left = set.intersection(*every)
    check((8, 8) in left and len(left) <= 4, f"16 triangles narrow the sample point down to {sorted(left)} sixteenths")
    fits = {c: got["r128_tri_colour", c, "colour fits"]["value"] for c in ("codes", "halves", "256ths", "random", "range")}
    check(set.intersection(*map(set, fits.values())) == {"x 256, down"}, f"the colour rounding is found ({fits})")
    check(got["r128_tri_first", "solid", "solid colour from"]["value"] == "SOLID_COLOR", "the solid colour's register is told apart")
    regs = [k[1] for k, v in got.items() if k[2] == "write with SCALE_3D_FN 0" and v["value"] == "ignored"]
    check(regs == ["SOLID_COLOR", "WINDOW_XY_OFFSET"] and "SETUP_CNTL" in got["r128_3d_regs", "SETUP_CNTL_PM4", "also changed"]["value"]
          and "DP_WRITE_MASK" in got["r128_3d_regs", "PLANE_3D_MASK_C", "also changed"]["value"], "the register test sees the locks and the shared registers")
    check(all(got["r128_tri_mode", m, "drawn as in mode 7"]["value"] for m in ("5", "15", "3", "1")), "the other modes draw")

    failed, got, _ = run(Card(at=(.5, .625), rounding="x 255, down"))
    every = [{tuple(p["value"] if isinstance(p, dict) else p for p in q) for q in got["r128_tri_cover", str(i), "sample points"]["value"]["4 bits, down"]}
             for i in range(16)]
    check((8, 10) in set.intersection(*every) and (8, 8) not in set.intersection(*every) and not failed, "a sample point 1/8 pixel lower is told apart")
    check(set.intersection(*(set(got["r128_tri_colour", c, "colour fits"]["value"]) for c in ("codes", "halves", "256ths", "random")))
          == {"x 255, down"}, "colours rounded down are told apart")
    for what, card, tests_ in [
            ("SCALE_3D_FN separate in the two registers", Card(alias=False), {"r128_tri_state"}),
            ("SOLID_COLOR not locked", Card(lock=()), {"r128_tri_state"}),
            ("every context register locked", Card(lock=LOCKED + tuple(range(0x1C90, 0x1CA0, 4))), {"r128_tri_state"}),
            ("red first", Card(bgr=False), {"r128_tri_first", "r128_tri_flat", "r128_tri_gouraud", "r128_tri_format"}),
            ("front faces the other way round", Card(face=-1), {"r128_tri_face", "r128_tri_prim"}),
            ("every texture from slot 0", Card(slot=0), {"r128_tri_slot"}),
            ("no divide by RHW", Card(persp=False), {"r128_tri_tex"}),
            ("flat shading by the first vertex", Card(first=True), {"r128_tri_flat"}),
            ("strips without the swap", Card(strip=False), {"r128_tri_prim"})]:
        failed, _, _ = run(card)
        found = {k[0] for k in failed}
        check(tests_ <= found, f"{what}: found by {sorted(found)}")
    failed, _, _ = run(Card(vertex=1))
    check(("r128_tri_format", "2") in failed and len(failed) > 40, f"a vertex one dword longer: {len(failed)} cases fail")
    print(f"\n{pt.failures} failure(s)")
    return 1 if pt.failures else 0


if __name__ == "__main__":
    sys.exit(main())
