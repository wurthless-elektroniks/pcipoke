#!/usr/bin/env python3
"""device-tests/rage128_3d_pipe.py against a mock card with a pixel pipeline whose rules can be changed: the suite has to find them.
Says nothing about the real card.

    python3 harness-tests/rage128_3d_pipe_test.py [-v]
"""
import json
import os
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, HERE)
import rage128_3d_tex_test as tex  # noqa: E402
import rage128_cce_pio_test as pt  # noqa: E402
import r128_ucode  # noqa: E402
from pcipoke.runner import Runner, load_tests  # noqa: E402

SIZES, flt = tex.SIZES, tex.flt
DTYPES = {3: 2, 4: 2, 6: 4, 7: 1, 15: 2}


class Card(tex.tri.Card):
    """mul: how two channels are multiplied, one of the suite's MULS. shorten: how one gets fewer bits, one of SHORTEN. order: the alpha test's relations by number.
    primary: INPUT_FACTOR 4 of the secondary unit takes the primary unit's result, not the vertex colour. blend: table fog blends two entries.
    keyed: TEX_CNTL_C bit 12 and CLR_CMP_FCN_3D 3 at once keep texels out that are 0x1CA4 as stored; without, nothing does."""

    def __init__(self, mul="/ 255, nearest", shorten="cut", order=("", "<", "<=", "=", ">=", ">", "<>", "<=>"), primary=True, blend=False, keyed=False):
        self.keyed, self.pal, self.pal_at = keyed, [0] * 256, 0
        self.mul, self.shorten, self.order, self.primary, self.blend, self.fog, self.fog_at = mul, shorten, order, primary, blend, [0] * 256, 0
        self.raw = {}
        super().__init__()

    def engine(self, off, v):
        if 0x1C80 <= off <= 0x1C8C:
            self.raw[off] = v
        if off == 0x1968:
            self.pal_at = v & 255
        elif off == 0x196C:
            self.pal[self.pal_at] = v & 0xFFFF
            self.pal_at = self.pal_at + 1 & 255
        elif off == 0x1A14:
            self.fog_at = v & 255
        elif off == 0x1A18:
            self.fog[self.fog_at] = v & 255
            self.fog_at = self.fog_at + 1 & 255
        else:
            super().engine(off, v)

    def packet(self, op, p):
        if op != 0x25:
            return super().packet(op, p)
        fmt, cntl, data, S, M = p[0], p[1], p[2:], self.suite, self.mod
        size = 3 + sum(n for i, n in enumerate(SIZES) if fmt >> i & 1)
        assert len(data) == size * (cntl >> 16) and cntl & 15 == 4, "vertices"
        dtype = self.raw[0x1C84] >> 8 & 15
        n, base = DTYPES[dtype], (self.raw[0x1C80] & 0x1FFFFF) << 5
        tl, br = self.raw[0x1C88], self.raw[0x1C8C]
        for k in range(0, cntl >> 16, 3):
            vs = [data[(k + i) * size:(k + i + 1) * size] for i in range(3)]
            at, field = 3, {}
            for i, w in enumerate(SIZES):
                if fmt >> i & 1:
                    field[i] = [flt(d) for d in vs[0][at:at + w]]
                    at += w
            colour = lambda i, w: [min(int(v * 256), 255) for v in field[i]] if i in field else [255] * w       # noqa: E731, B023
            b, g, rr = colour(1, 3)
            v = (colour(2, 1)[0], rr, g, b)
            sb, sg, sr = colour(4, 3)
            f = colour(5, 1)[0]
            pts = [(flt(d[0]), flt(d[1])) for d in vs]
            depth = S.plane(pts, [flt(d[2]) for d in vs])
            for y, (lo, hi) in S.spans(pts).items():
                if not tl >> 16 <= y <= br >> 16:
                    continue
                for x in range(max(lo, tl & 0xFFFF), min(hi, br & 0xFFFF) + 1):
                    where = base + (y * 64 + x) * n
                    if where + n <= len(self.vram):
                        old = int.from_bytes(self.vram[where:where + n], "little")
                        new = self.pixel(M, x, y, v, (0, sr, sg, sb), f, depth(x + .5, y + .5), old, dtype)
                        if new is not None:
                            self.vram[where:where + n] = new.to_bytes(n, "little")

    def texel(self, offset, size, x, y, fmt=6):
        """As stored."""
        w, h, n = 1 << (size & 15), 1 << (size >> 8 & 15), self.mod.T.BITS[fmt] // 8
        at = (offset & 0x3FFFFFF) + n * (y % h * w + x % w)
        return int.from_bytes(self.vram[at:at + n], "little")

    def colour(self, raw, fmt):
        T = self.mod.T
        if fmt == T.CI8:
            raw, fmt = self.pal[raw], T.RGB565
        return T.DECODERS[{T.ARGB1555: "ARGB1555", T.RGB565: "RGB565"}.get(fmt, "ARGB8888")](raw, T.widen)

    def pixel(self, M, x, y, v, spec, fog, z, old, dtype):
        r, mul, cntl = self.r, M.MULS[self.mul], self.r[0x1C9C]
        const, c = M.split(r[0x1D34]), v
        for unit, bit, comb, size in ((0x1CB0, 4, 0x1CB4, 0), (0x1D00, 5, 0x1D04, 16)):
            if cntl >> bit & 1:
                raw = self.texel(r[0x1CBC if bit == 4 else 0x1D08], r[0x1CB8] >> size, x, y, r[unit] >> 16 & 15)
                if self.keyed and bit == 4 and cntl >> 12 & 1 and r[0x1CA0] >> 30 == 3 and not (raw ^ r[0x1CA4]) & r[0x1CA8]:
                    return None
                t = M.split(self.colour(raw, r[unit] >> 16 & 15))
                w = r[comb]
                x4 = c if bit == 4 or self.primary else v
                f = {0: const, 1: [255 - q for q in const], 5: [255 - q for q in t], 6: [t[0]] * 4, 7: [255 - t[0]] * 4, 8: c}.get(w >> 4 & 15, t)
                i = {2: const, 3: [const[0]] * 4, 5: [c[0]] * 4, 9: [c[0]] * 4, 4: x4}.get(w >> 10 & 15, c)
                fa, xa = 255 - t[0] if w >> 18 & 15 == 7 else t[0], const[0] if w >> 25 & 7 == 1 else c[0]
                fn, fna = w & 15, w >> 14 & 15
                c = [M.combined(fna, fa, xa, c[0], t[0], const[0], const[0], mul)] + [M.combined(fn, f[k], i[k], c[0], t[0], const[0], const[k], mul) for k in (1, 2, 3)]
        c = list(c)
        misc = r[0x1CA0]
        if cntl >> 11 & 1:
            c[1:] = [M.one(a + b) for a, b in zip(c[1:], spec[1:])]
        if cntl >> 7 & 1:
            if misc >> 14 & 1:
                at = min(max(z, 0), 1) * 255
                fog = self.fog[int(at)]
                if self.blend:
                    fog = int(fog + (self.fog[min(int(at) + 1, 255)] - fog) * (at % 1))
            c[1:] = [M.mix(a, b, fog, mul) for a, b in zip(c[1:], M.split(r[0x1CAC])[1:])]
        if cntl >> 10 & 1 and "<=>"[(c[0] >= misc & 255) + (c[0] > misc & 255)] not in self.order[misc >> 24 & 7]:
            return None
        name = {4: "565", 3: "1555", 15: "4444", 7: "332"}.get(dtype)
        if cntl >> 9 & 1:
            d = M.split(old) if not name else [M.T.widen(q, n) if n > 1 else 255 * q if n else 255 for q, (_, n) in zip(M.fields(old, name), M.LAYOUT[name])]
            c = M.blended(c, d, misc >> 16 & 15, misc >> 20 & 15, misc >> 12 & 3, mul)
        if name:
            new = sum(M.SHORTEN[self.shorten](q, n) << at for q, (at, n) in zip(c, M.LAYOUT[name]) if n)
            return new
        mask = r[0x1D44]
        return M.packed(c) & mask | old & ~mask & 0xFFFFFFFF


def run(model, only=None):
    res = tempfile.mkdtemp()
    runner = Runner(pt.Rig(model), res, only=only, out=open(os.devnull, "w"))
    runner.boot_state = {runner.rig.info.devices[0].name: {"r128_init": {"ok": True}}}
    runner.booted_for = runner._boot_key(runner.rig.info)
    for t in load_tests([os.path.join(ROOT, "device-tests", "rage128_3d_pipe.py")]):
        model.mod, model.suite = t.module, t.module.S
        if only is None or t.name in only:
            runner.run_test(t)
    runner.close()
    with open(os.path.join(res, "failures.jsonl")) as f:
        failed = [json.loads(line) for line in f]
    with open(os.path.join(res, "results.jsonl")) as f:
        got = {(r["test"][10:], str(r["case"]), r["what"]): tex.plain(r["value"]) for r in map(json.loads, f)}
    return failed, got, runner.summary


def main():
    path = os.path.join(tempfile.mkdtemp(), "ucode.bin")
    with open(path, "wb") as f:
        f.write(r128_ucode.pack(pt.made_up_image()))
    os.environ["PCIPOKE_R128_UCODE"] = path
    check = pt.check

    failed, got, summary = run(Card())
    n = sum(sum(v.values()) for v in summary.values())
    check(not failed and n > 250, f"all {n} cases pass {str(failed[:2])[:1500]}")
    if "-v" in sys.argv:
        for k, v in got.items():
            print("    ", *k, str(v)[:260])
    best = lambda *k: list(got[k].items())[0]           # noqa: E731
    check(all(best("combine", f"{i:02d}", "fits")[1][0] == 0 for i in range(16)), "every combiner function is explained")
    check(best("combine", "05", "fits")[0] == "/ 255, nearest" and best("blend", "04-05", "fits") == ("/ 255, nearest", [0, 0, {}]), "the products")
    check("1 - texture alpha" in got["factor", "factor07", "colour"] and "constant alpha" in got["factor", "input03", "colour"], "the factors")
    check(got["second", "input04", "colour"] == ["primary"], "the secondary unit's input")
    check(got["test", "2", "drawn"]["at"][0] == got["test", "2", "drawn"]["at"][1] > 0 == got["test", "2", "drawn"]["above"][0], "the alpha test")
    check(best("pack", "1555-copy", "fits")[0] == "cut" and best("fog", "both", "fits")[1][0] == 0 < best("fog", "both", "fits, fog first")[1][0], "cut channels; fog last")
    steps = got["table", "fine", "steps"]
    check(len(steps) == 5 and steps[1][1] - steps[0][1] == 1, f"table fog's steps {steps}")
    all_of = lambda drawn: [a == b for a, b in drawn.values()]      # noqa: E731
    check(all(all(all_of(got["keys", c, "drawn"])) for c in ("both3", "both3-565-raw", "chroma-ci8-wide", "2d-source")), "a card without keys draws every texel")

    _, got, _ = run(Card(mul=">> 8, second + top bit", shorten="nearest", order=("", "<", "=", "<=", ">", "<>", ">=", "<=>"), primary=False, blend=True),
                    {f"r128_pipe_{k}": None for k in ("combine", "second", "test", "blend", "pack", "table")})
    check(best("combine", "03", "fits") == (">> 8, second + top bit", [0, 0, {}]) and best("blend", "04-05", "fits")[0] == ">> 8, second + top bit", "other products")
    check(got["second", "input04", "colour"] == ["input"] and got["second", "input08", "colour"] == ["primary"], "a secondary unit that sees the vertex colour")
    check(got["test", "2", "drawn"]["below"][0] == 0 < got["test", "2", "drawn"]["at"][0], "the other order of the alpha test")
    check(best("pack", "565-copy", "fits")[0] == "nearest", "channels to nearest")
    check(len(got["table", "sharp", "steps"]) > 200, "blended fog entries")
    _, got, _ = run(Card(keyed=True), {"r128_pipe_key": None, "r128_pipe_keys": None})
    first = [False] + [True] * 3
    check(all_of(got["keys", "both3", "drawn"]) == [False] + [True] * 5 and all_of(got["keys", "both3-1555-raw", "drawn"]) == all_of(got["keys", "both3-ci8-raw", "drawn"]) == first,
          "a key that needs both bits is found")
    check(all(all_of(got["keys", "both3-565-wide", "drawn"]) + all_of(got["keys", "both2", "drawn"])) and not any(all_of(got["keys", "both3-masked", "drawn"])),
          "it's the texel as stored, under the mask")
    check(all(all_of(got["keys", "both3-second-key", "drawn"])) and all(all_of(got["key", "compare3", "drawn"])), "and only the first unit's")
    print(f"\n{pt.failures} failure(s)")
    return 1 if pt.failures else 0


if __name__ == "__main__":
    sys.exit(main())
