#!/usr/bin/env python3
"""device-tests/rage128_3d_tex.py against a mock card with a texture unit whose rules can be changed: the suite has to find them.
Says nothing about the real card.

    python3 harness-tests/rage128_3d_tex_test.py [-v]
"""
import json
import math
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

SIZES, flt = tri.SIZES, tri.flt


class Card(tri.Card):
    """least_pitch: a row takes at least that many bytes. swap: every other row of tiles has its number XORed with it. weight: bits of a bilinear weight. high_nibble: the
    left one of two CI4 texels. bias: levels for each step of TEX_CNTL_C's LOD bias. rule: the texels a pixel, from dS/dx, dT/dx, dS/dy, dT/dy. expand: how few
    bits become eight. bank: the palette's number takes bit 8 too, so 0x110 isn't entry 0x10. blocks: it knows S3TC."""

    def __init__(self, least_pitch=1, swap=0, weight=8, high_nibble=False, bias=0.0, rule=lambda a, b, c, d: max(math.hypot(a, b), math.hypot(c, d)), expand="bits repeated",
                 bank=False, blocks=False):
        self.blocks = blocks
        self.least_pitch, self.swap, self.weight, self.high_nibble, self.bias, self.lod_rule, self.expand, self.bank = \
            least_pitch, swap, weight, high_nibble, bias, rule, expand, bank
        self.pal, self.pal_at = [0] * 512, 0
        super().__init__()

    def engine(self, off, v):
        if off == 0x1968:
            self.pal_at = v
        elif off == 0x196C:
            self.pal[self.pal_at & (511 if self.bank else 255)] = v & 0xFFFF
            self.pal_at += 1
        else:
            super().engine(off, v)

    def packet(self, op, p):
        if op != 0x25:
            return super().packet(op, p)
        fmt, cntl, data = p[0], p[1], p[2:]
        size = 3 + sum(n for i, n in enumerate(SIZES) if fmt >> i & 1)
        assert len(data) == size * (cntl >> 16) and cntl & 15 == 4, "vertices"
        vs = []
        for k in range(cntl >> 16):
            d = [flt(v) for v in data[k * size:(k + 1) * size]]
            vs.append((d[0], d[1], d[3], d[4:6], d[6:8] if fmt & 0x100 else d[4:6]))
        s = self.surface()
        for i in range(0, len(vs), 3):
            self.textured(s, vs[i:i + 3])
        self.put(s)

    def textured(self, s, vs):
        r, S = self.r, self.suite
        pts = [v[:2] for v in vs]
        second = r[0x1C9C] >> 5 & 1
        ctl = r[0x1D00 if second else 0x1CB0]
        size = r[0x1CB8] >> (16 if second else 0)
        st = [v[4 if second and ctl & 1 else 3] for v in vs]
        rhw = S.plane(pts, [v[2] for v in vs])
        over = [S.plane(pts, [a[k] * v[2] for a, v in zip(st, vs)]) for k in (0, 1)]
        at = lambda x, y: tuple(f(x, y) / rhw(x, y) for f in over)      # noqa: E731
        w, h, big, least = size & 15, size >> 8 & 15, size >> 4 & 15, size >> 12 & 15
        flat = len({v[2] for v in vs}) == 1
        rho = None
        for y, (lo, hi) in S.spans(pts).items():
            for x in range(lo, hi + 1):
                sx, sy = at(x + .5, y + .5)
                if rho is None or not flat:
                    a, b = at(x + 1.5, y + .5), at(x + .5, y + 1.5)
                    rho = self.lod_rule((a[0] - sx) * (1 << w), (a[1] - sy) * (1 << h), (b[0] - sx) * (1 << w), (b[1] - sy) * (1 << h))
                bias = r[0x1C9C] >> 24
                lod = math.log2(max(rho, 1e-9)) + (bias - 256 if bias & 128 else bias) * self.bias
                s.set(x, y, self.sample(ctl, 0x1D08 if second else 0x1CBC, w, h, big - least, lod, sx, sy))

    def sample(self, ctl, first, w, h, top, lod, s, t):
        least, most = ctl >> 1 & 7, ctl >> 4 & 7
        one = lambda level, linear: self.level(ctl, self.r[first + 4 * (top - level)], max(w - level, 0), max(h - level, 0), linear, s, t)       # noqa: E731
        if ctl >> 7 & 1 or least < 2 or lod <= 0:
            return one(0, (least if lod > 0 else most) & 1)
        lod = min(lod, top)
        if least < 4:
            return one(int(lod + .5), least & 1)
        k = min(int(lod), top - 1)
        a, b, f = one(k, least & 1), one(k + 1, least & 1), lod - k
        return sum(int((a >> n & 255) * (1 - f) + (b >> n & 255) * f) << n for n in (0, 8, 16, 24))

    def level(self, ctl, offset, w, h, linear, s, t):
        u, v = s * (1 << w), t * (1 << h)
        mode = ctl >> 8 & 3, ctl >> 11 & 3
        if not linear:
            return self.fetch(ctl, offset, w, h, math.floor(u), math.floor(v), mode)
        u, v, n = u - .5, v - .5, 1 << self.weight
        x, y = math.floor(u), math.floor(v)
        fx, fy = int((u - x) * n) / n, int((v - y) * n) / n
        four = [(self.fetch(ctl, offset, w, h, x + i, y + j, mode), (fx if i else 1 - fx) * (fy if j else 1 - fy)) for j in (0, 1) for i in (0, 1)]
        return sum(int(sum((c >> k & 255) * q for c, q in four)) << k for k in (0, 8, 16, 24))

    def fetch(self, ctl, offset, w, h, x, y, mode):
        place = []
        for c, n, m in ((x, 1 << w, mode[0]), (y, 1 << h, mode[1])):
            if m == 3 and not 0 <= c < n:
                return self.r[0x1D38]
            c = c % n if m == 0 else min(c % (2 * n), 2 * n - 1 - c % (2 * n)) if m == 1 else min(max(c, 0), n - 1)
            place.append(c)
        (x, y), fmt, T = place, ctl >> 16 & 15, self.tex
        bits = T.BITS[fmt]
        pitch, xb = max((bits << w) >> 3, self.least_pitch), x * bits >> 3
        off = y * pitch + xb
        if offset >> 30 and pitch % 64 == 0:
            off = T.tile_offset(xb, y, pitch)
            off = (off >> 10 ^ (self.swap if y >> 4 & 1 else 0)) << 10 | off & 1023
        at = (offset & 0x3FFFFFF) + off
        kind = ctl >> 26 & 3
        if fmt == 0 and kind and self.blocks:
            a, r, g, b = T.s3tc(bytes(self.vram[offset & 0x3FFFFFF:][:8192]), kind)[y * 64 + x]
            return a << 24 | r << 16 | g << 8 | b
        raw = int.from_bytes(self.vram[at:at + max(bits // 8, 1)], "little")
        if bits == 4:
            raw = raw >> (4 if bool(x & 1) != self.high_nibble else 0) & 15
        if fmt in (1, 2, 10):
            raw = self.pal[raw & 255]
            fmt = {1: 3, 2: 15}.get(ctl >> 24 & 3, 4)
        name = {3: "ARGB1555", 4: "RGB565", 5: "RGB888", 6: "ARGB8888", 7: "RGB332", 8: "grey", 9: "grey", 13: "alpha and grey", 14: "ARGB8888", 15: "ARGB4444"}.get(fmt, "white")
        return T.DECODERS[name](raw, T.EXPAND[self.expand])


class BorderCard(Card):
    """The card's bilinear filter, and a border colour whose bytes mean what the arguments say. how: "blended", "converted" or "colour", as in r128_tex_border; y, u, v, a: the
    bits a part comes from, or None for 128 (and 255 for a)."""

    def __init__(self, how, y, u, v, a):
        self.how, self.picks = how, (y, u, v, a)
        super().__init__(weight=4)

    def level(self, ctl, offset, w, h, linear, s, t):
        T, fmt, reg = self.tex, ctl >> 16 & 15, self.r[0x1D38]
        if ctl >> 8 & 3 != 3 or not linear or fmt not in T.YUV_NAMES:
            return super().level(ctl, offset, w, h, linear, s, t)
        rgb = lambda c: (c >> 16 & 255, c >> 8 & 255, c & 255)      # noqa: E731

        def texel(u, v):
            if not (0 <= u < 1 << w and 0 <= v < 1 << h):
                y, cb, cr, a = [none if k is None else reg >> k & 255 for k, none in zip(self.picks, (0, 128, 128, 255))]
                c = rgb(reg) if self.how == "colour" else (y, cb, cr) if self.how == "blended" else rgb(T.yuv(y, cb, cr))
                return (*c, a)
            row, a = self.vram[offset + (T.BITS[fmt] // 8 << w) * v:][:T.BITS[fmt] // 8 << w], 255
            if fmt == T.Y8:
                c = row[u], 128, 128
            elif fmt == T.AYUV444:
                b, g, r, a = row[4 * u:4 * u + 4]
                c = g, b, r
            else:
                pair = row[u // 2 * 4:u // 2 * 4 + 4]
                y0, cb, y1, cr = pair if fmt == T.VYUY else (pair[1], pair[0], pair[3], pair[2])
                c = (y1 if u & 1 else y0), cb, cr
            return (*(c if self.how == "blended" else rgb(T.yuv(*c))), a)

        (x, fx), (y, fy) = (divmod(math.floor((min(max(c, 0), 1 - 2 ** -18) * (1 << n) - .5) * 16), 16) for c, n in ((s, w), (t, h)))
        four = [texel(x + i, y + j) for j in (0, 1) for i in (0, 1)]
        out = [(p * (16 - fx) + q * fx + 4 >> 3) * (16 - fy) + (r * (16 - fx) + z * fx + 4 >> 3) * fy + 16 >> 5 for p, q, r, z in zip(*four)]
        return out[3] << 24 | (T.yuv(*out[:3]) & 0xFFFFFF if self.how == "blended" else out[0] << 16 | out[1] << 8 | out[2])


def run(model, only=None):
    res = tempfile.mkdtemp()
    runner = Runner(pt.Rig(model), res, only=only, out=open(os.devnull, "w"))
    runner.boot_state = {runner.rig.info.devices[0].name: {"r128_init": {"ok": True}}}
    runner.booted_for = runner._boot_key(runner.rig.info)
    for t in load_tests([os.path.join(ROOT, "device-tests", "rage128_3d_tex.py")]):
        model.tex, model.suite = t.module, t.module.S
        if only is None or t.name in only:
            runner.run_test(t)
    runner.close()
    with open(os.path.join(res, "failures.jsonl")) as f:
        failed = [json.loads(line) for line in f]
    with open(os.path.join(res, "results.jsonl")) as f:
        got = {(r["test"][9:], str(r["case"]), r["what"]): plain(r["value"]) for r in map(json.loads, f)}
    return failed, got, runner.summary


def plain(v):
    if isinstance(v, dict):
        return v["value"] if set(v) == {"value", "hex"} else {k: plain(x) for k, x in v.items()}
    return [plain(x) for x in v] if isinstance(v, list) else v


def main():
    path = os.path.join(tempfile.mkdtemp(), "ucode.bin")
    with open(path, "wb") as f:
        f.write(r128_ucode.pack(pt.made_up_image()))
    os.environ["PCIPOKE_R128_UCODE"] = path
    check = pt.check

    failed, got, summary = run(Card())
    n = sum(sum(v.values()) for v in summary.values())
    check(not failed and n > 150, f"all {n} cases pass {str(failed[:2])[:1500]}")
    if "-v" in sys.argv:
        for k, v in got.items():
            print("    ", *k, str(v)[:260])
    layouts = {k[1]: v for k, v in got.items() if k[2] == "layout"}
    check(all(layouts.values()) and layouts["16bit-8x8"] == ["linear, pitch 16"] and layouts["32bit-64x64-level2"] == ["linear, pitch 64"], "every layout is explained")
    decoders = {k[1]: v[0][0] for k, v in got.items() if k[2] == "format"}
    check([decoders[c] for c in ("03", "04", "05", "06", "07", "08", "13", "15")] == ["ARGB1555", "RGB565", "RGB888", "ARGB8888", "RGB332", "grey", "alpha and grey", "ARGB4444"], "the formats")
    check(got["palette", "ci8-format1", "entries, bytes"][0] == ["ARGB1555", "bits repeated"] and set(got["palette", "ci8-start-high", "bright"]) == {"16", "17", "18", "19"}, "the palette")
    across = {k[1]: v for k, v in got.items() if k[2] == "across" and k[0] == "wrap"}
    check(across["mirror-nearest"].startswith("4455667777665544") and across["border-nearest"].count("#") == 48 and across["clamp-border"].startswith("0000"), "the modes outside")
    levels = got["lod", "filter5", "levels"]
    check(all(isinstance(g, float) and abs(g - min(max(k, 0), 7)) < .04 for k, g in levels), "the levels are what they should be")
    check(list(got["slope", "slanted", "largest error"])[0] in ("longer step", "step down") and got["unit2", "own-st", "from"] == [5, 9], "slopes and the second unit")

    _, got, _ = run(Card(least_pitch=32, swap=1, high_nibble=True, expand="zeroes below", bank=True), {"r128_tex_address": None, "r128_tex_format": None, "r128_tex_palette": None, "r128_tex_s3tc": None})
    check(got["address", "16bit-8x8", "layout"] == ["linear, pitch 32"] and got["address", "32bit-64x64-level4", "layout"] == ["linear, pitch 32"], "a least pitch of 32 bytes is found")
    check(got["address", "16bit-256x256-tile3", "layout"] == ["tiles, pitch 512, every other row's number XOR 1"], f"swapped tiles are found {got['address', '16bit-256x256-tile3', 'layout']}")
    check(got["format", "03", "format"][0][1] == "zeroes below" and got["palette", "ci8-start-high", "bright"] == {}, "zeroes below, and a palette number with 9 bits")
    kinds = lambda got: [len({got["s3tc", f"{u}-kind{k}", "picture"] for k in range(4)}) for u in ("first", "second")]      # noqa: E731
    check(kinds(got) == [1, 1], "a card that doesn't know S3TC")
    _, got, _ = run(Card(blocks=True), {"r128_tex_s3tc": None})
    check(kinds(got) == [4, 4] and [got["s3tc", f"second-kind{k}", n] for k, n in ((1, "DXT1"), (2, "DXT2/3"), (3, "DXT4/5"))] == [4096] * 3, "and one that does")
    _, got, _ = run(Card(weight=4, bias=1 / 32, rule=lambda a, b, c, d: max(map(abs, (a, b, c, d)))),
                    {"r128_tex_weight": None, "r128_tex_lod": {"filter5-bias20", "filter5-biasff"}, "r128_tex_slope": None})
    steps = got["weight", "linear-s", "steps"]
    check(len(steps) == 16 and steps[1][0] == 256, f"bilinear weights of 4 bits {steps[:3]}")
    shift = [g - k for k, g in got["lod", "filter5-bias20", "levels"] if 0 < k < 5]
    check(all(abs(v - 1) < .04 for v in shift), "a LOD bias of one level")
    check(list(got["slope", "turned", "largest error"])[0] == "largest number", "another rule for the level")
    parts = {24: "31:24", 16: "23:16", 8: "15:8", 0: "7:0", None: "128"}
    for how, *picks in (("blended", 8, 0, 16, 24), ("blended", 16, 8, 0, 24), ("blended", 24, None, None, None), ("converted", 0, 24, 8, 16), ("colour", None, None, None, 24)):
        failed, got, _ = run(BorderCard(how, *picks), {"r128_tex_border": None})
        want = dict(zip("RGB", (["23:16"], ["15:8"], ["7:0"]))) if how == "colour" else {k: [parts[n]] for k, n in zip("YUV", picks)}
        found = [got["border", f"{f}-3060a8d0", "border"] for f in ("y8", "vyuy", "yvyu", "ayuv")]
        alpha = {str(got["border", f"{f}-3060a8d0", "alpha"]) for f in ("y8", "vyuy", "yvyu", "ayuv")}
        check(not failed and found == [[{"how": how, **want}]] * 4 and alpha == {str(["255" if picks[3] is None else parts[picks[3]]])}, f"a border colour {how}, from bits {picks} {str(found[0])[:200]}")
    grey = got["border", "y8-00000000", "coloured pixels"]
    check(grey == {"edge": 0, "inside": 0} and got["border", "y8-7f2080e0", "coloured pixels"]["edge"] > 1000, "and whether the edge stays grey")
    print(f"\n{pt.failures} failure(s)")
    return 1 if pt.failures else 0


if __name__ == "__main__":
    sys.exit(main())
