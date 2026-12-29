#!/usr/bin/env python3
"""device-tests/rage128_2d_scaler.py against a mock card with a scaler whose rules can be changed: the suite has to find them, and mustn't write a register while the engine
is busy or the CCE has it. Says nothing about the real card.

    python3 harness-tests/rage128_2d_scaler_test.py [-v]
"""
import collections
import json
import os
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, HERE)
import rage128_cce_pio_test as pt  # noqa: E402
import r128_ucode  # noqa: E402
from pcipoke.runner import Runner, load_tests  # noqa: E402

SHARED = ((6, 8, 3), (8, 10, 1), (12, 12, 7), (16, 16, 255), (24, 24, 7))       # bit in SCALE_3D_CNTL, in MISC_3D_STATE_CNTL_REG, mask
KEEPS = {0x1994: 0x07FF0FFF, 0x1998: 0x03FFFFFF, 0x199C: 0xC01F01FF, 0x19A8: 0x0FFFFFFF, 0x19AC: 0x0FFFFFFF, 0x1A08: 0x0E3FFCFF, 0x1A20: 0xC3FF03FF}
PALETTES = (0, 1, 2, 10)


def s14(v):
    return (v & 0x3FFF ^ 0x2000) - 0x2000


class Card(pt.Cce):
    """The card as runs 20261228-081447 to -083616 have it, with ways to differ. border: the bits of PRIM_TEX_CNTL_C that put the border colour in the filter's upper row.
    repeats: the walk ends where SCALE_SRC_HEIGHT_WIDTH says. low: how many low bits of the accumulators and increments don't count. keep_alpha: SCALE_3D_CNTL bit 30 has to be set for a texel's alpha.
    enable: blending needs TEX_CNTL_C bit 9. swap_key: the 2D compare looks at the other pixel of a pair in rectangles that start at an odd one. pitch_bytes: SCALE_PITCH counts 8 bytes. carry: a
    second rectangle goes on where the first stopped. early: a palette can be loaded at any time. tiles: PRIM_TEX_0_OFFSET_C's tile bits count. times: SCALE_PITCH's multiplier does."""

    def __init__(self, border=3 << 11, repeats=True, low=0, keep_alpha=True, enable=True, swap_key=True, pitch_bytes=False, carry=False, early=False, tiles=True, times=True):
        self.border, self.repeats, self.low, self.keep_alpha, self.enable, self.swap_key, self.pitch_bytes, self.carry, self.early, self.tiles, self.times = \
            border, repeats, low, keep_alpha, enable, swap_key, pitch_bytes, carry, early, tiles, times
        self.waiting = False
        super().__init__()

    def power_on(self):
        super().power_on()
        self.r, self.pal, self.waiting = collections.defaultdict(int), [0] * 256, False

    def busy(self):
        return self.waiting or bool(self.fifo)

    def write(self, off, v):
        if off == 0xF0 and v & 1:
            self.waiting = False
        super().write(off, v)

    def run(self):
        """Type 0 packets, and SCALING with nothing but a DP_GUI_MASTER_CNTL in front of its block."""
        while self.mode == 7 and self.fifo and len(self.fifo) > (self.fifo[0] >> 16 & 0x3FFF) + 1:
            h = self.fifo.pop(0)
            data = [self.fifo.pop(0) for _ in range((h >> 16 & 0x3FFF) + 1)]
            if h >> 30 == 0:
                for i, v in enumerate(data):
                    self.engine(((h & 0x7FF) + i) << 2, v)
            else:
                assert h >> 8 & 0xFF == 0x96 and len(data) == 12 and not data[0] & 15
                for off, v in zip((self.suite.R.DP_GUI_MASTER_CNTL, 0x1CA0, 0x1C9C, 0x1A08, 0x1A20, 0x1998, 0x199C, 0x19D8, 0x19A0, 0x19A4, 0x19B0, 0x19B4), data):
                    self.engine(off, v)

    def engine(self, off, v):
        r, R = self.r, self.suite.R
        r[off] = v & KEEPS.get(off, 0xFFFFFFFF)
        if off in (0x1800, 0x1C9C):
            r[0x1800] = r[0x1C9C] = v & 0xFF7FFFFF
        if off == R.DP_GUI_MASTER_CNTL:
            for reg, value in ((R.DST_OFFSET, r[R.DEFAULT_OFFSET]), (R.DST_PITCH, r[R.DEFAULT_PITCH]), (R.CLR_CMP_CNTL, 0), (R.DP_WRITE_MASK, 0xFFFFFFFF)):
                r[reg] = value
            r[R.DP_CNTL] |= 3
            self.scissor(0, r[R.DEFAULT_SC_BOTTOM_RIGHT])
            if not v >> 27 & 1:
                self.engine(0x1CA0, r[0x1CA0] & ~0x300)
        elif off in (R.SC_TOP_LEFT, 0x1C88):
            self.scissor(v, None)
        elif off in (R.SC_BOTTOM_RIGHT, 0x1C8C):
            self.scissor(None, v)
        elif off == 0x1A00:
            r[0x1CA0] = r[0x1CA0] & ~sum(m << b for _, b, m in SHARED) | sum((v >> a & m) << b for a, b, m in SHARED)
        elif off == 0x1CA0:
            r[0x1A00] = r[0x1A00] & ~sum(m << a for a, _, m in SHARED) | sum((v >> b & m) << a for a, b, m in SHARED)
        elif off == 0x19D8:
            r[0x19A8], r[0x19AC], r[off] = (v & 0x1FFF) << 15, (v >> 16 & 0xFFF) << 15, v & 0x30000000
            r[0x199C] = r[0x199C] & 0x3FFFFFFF | v & 0xC0000000
        elif off == 0x1CBC:
            r[0x1998], r[off] = v & 0x3FFFFFF, v & 0xC3FFFFFF
        elif off == 0x1998:
            r[0x1CBC] = v & 0x3FFFFFF
        elif off == 0x1CB0:
            r[0x1A20] = r[0x1A20] & ~0x3FF | v >> 16 & 0x3FF
        elif off == 0x196C:
            if self.early or r[0x1A20] & 15 in PALETTES:
                self.pal[r[0x1968] & 255] = v & 0xFFFF
            r[0x1968] += 1
        elif off == 0x1A20:
            r[0x1CB0] = r[0x1CB0] & 0xFFFF | (v & 0x3FF) << 16
            if v in (4, 6):
                r[0x1CA0] &= 0x3FFFFFFF
        elif off == 0x19B0:
            r[off] = 0
            r[R.DST_X], r[R.DST_Y] = s14(v >> 16), s14(v)
        elif off == 0x19B4:
            r[off] = 0
            if r[0x19D8] >> 28 & 1 or not r[R.DP_CNTL] & 1:
                self.waiting = True
            elif v & 0x3FFF and v >> 16:
                self.scale(v & 0x3FFF, v >> 16 & 0x3FFF)

    clip = [0, 0, 0, 0]

    def scissor(self, first, last):
        if first is not None:
            self.clip = [first & 0x3FFF, first >> 16] + self.clip[2:]
        if last is not None:
            self.clip = self.clip[:2] + [last & 0x3FFF, last >> 16]

    def raw(self, u, v):
        r, T = self.r, self.suite.T
        n = T.BITS[r[0x1A20] & 15] // 8
        pitch = (r[0x199C] & 0x1FF) * 8 * (1 if self.pitch_bytes else n)
        slot = r[0x199C] >> 17 & 15
        pitch <<= r[0x199C] >> 30 if self.times else 0
        base = r[0x1CBC + 4 * slot if slot < 11 else 0x1D08 + 4 * (slot - 11)] if slot or self.tiles else r[0x1998]
        place = T.tile_offset(u * n, v, pitch) if base >> 31 and self.tiles else v * pitch + u * n
        place += (base & 0x3FFFFFF) & ~(n - 1)
        return int.from_bytes(self.vram[place:place + n], "little")

    def texel(self, u, v, apart=False):
        """apart: a 4:2:2 texel as FF, Y, U, V."""
        r, T = self.r, self.suite.T
        fmt, value = r[0x1A20] & 15, self.raw(u, v)
        alpha = 0 if r[0x1A00] >> 30 & 1 or not self.keep_alpha else 0xFF000000
        if fmt in (11, 12):
            a, b, y = self.raw(u & ~1, v), self.raw(u | 1, v), 0 if fmt == 11 else 8
            part = value >> y & 255, a >> 8 - y & 255, b >> 8 - y & 255
            return 0xFF000000 | part[0] << 16 | part[1] << 8 | part[2] if apart else T.yuv(*part)
        if fmt in (1, 2, 10):
            c = T.DECODERS[("RGB565", "ARGB1555", "ARGB4444", "white")[r[0x1A20] >> 8 & 3]](self.pal[value & (15 if fmt == 1 else 255)], T.widen)
            return (c if fmt < 10 else c & 0xFFFFFF | value >> 8 << 24) | alpha
        name = {3: "ARGB1555", 4: "RGB565", 5: "blue alone", 6: "ARGB8888", 7: "RGB332", 8: "luma", 9: "grey in alpha too", 13: "alpha and grey", 14: "AVYU", 15: "ARGB4444"}.get(fmt, "white")
        return T.DECODERS[name](value, T.widen) | alpha

    def scale(self, w, h):
        r, M, R = self.r, self.suite, self.suite.R
        fn = r[0x1CA0] >> 8 & 3
        code = r[R.DP_GUI_MASTER_CNTL] >> 8 & 15
        name = {3: "1555", 4: "565", 15: "4444", 7: "332"}.get(code)
        bpp = {6: 4, 5: 3, 7: 1, 2: 1}.get(code, 2)
        pitch = r[R.DST_PITCH] * 8 * (1 if bpp == 3 else bpp)
        x0, y0 = r[R.DST_X], r[R.DST_Y]
        cut = lambda v: v >> self.low << self.low         # noqa: E731
        ax, ay, ix, iy = (cut(r[reg]) for reg in (0x19A8, 0x19AC, 0x19A0, 0x19A4))
        tex, misc, rop, key = r[0x1C9C], r[0x1CA0], r[R.DP_GUI_MASTER_CNTL] >> 16 & 255, r[R.CLR_CMP_CNTL]
        sf, df, masked = misc >> 16 & 15, misc >> 20 & 15, tex >> 13 & 1
        size = r[0x1994] if self.repeats else 0
        last = (size & 0xFFF) - 1 & 0xFFF, (size >> 16) - 1 & 0x7FF
        scissor_unit = 3 if bpp == 3 else 1
        for j in range(h):
            y = y0 + j * (1 if r[R.DP_CNTL] & 2 else -1)
            out, old = {}, {}
            for i in range(w):
                x, pu, pv = x0 + i, ax + i * ix & 0xFFFFFFF, ay + j * iy & 0x7FFFFFF
                if x < 0 or y < 0:
                    continue
                d = old[x] = int.from_bytes(self.vram[y * pitch + x * bpp:y * pitch + x * bpp + bpp], "little")
                u, v = min(pu >> 16, last[0]), min(pv >> 16, last[1])
                if fn != 1:
                    out[x] = 0x5A5A5A5A * fn & (1 << 8 * bpp) - 1
                    continue
                c = self.texel(u, v) if misc >> 10 & 1 else self.soft(pu, pv, last, masked)
                if c is None or masked and c >> 24 == 0:
                    continue
                if tex >> 12 & 1 and misc >> 30 in (2, 3) and (self.raw(u, v) == r[0x1A24]) == (misc >> 30 == 3):
                    continue
                if r[0x1A08] & 15 == 15:
                    c = 0
                if tex >> 10 & 1 and not c >> 24 > (misc & 255):
                    continue
                if tex >> 9 & 1 or not self.enable and (sf or df):
                    if name:
                        a, red, g, b = (M.T.widen(q, n) if n > 1 else 255 * q if n else 255 for q, (_, n) in zip(M.X.fields(d, name), M.X.LAYOUT[name]))
                        d = M.S.argb(red, g, b, a)
                    c = M.blend(c, d, sf, df)
                if code == 2:
                    c = c >> 16 & 255
                elif name:
                    half = r[0x1A00] >> 4 & 1 and name != "4444"
                    whole = M.shorten(c, name, M.X.SHORTEN["half added" if half else "cut"])
                    c = M.dithered(c, name, x, y) if tex >> 8 & 1 and r[0x1A00] >> 1 & 1 else whole & 0x7FFF | c >> 31 << 15 if name == "1555" else whole
                out[x] = c & (1 << 8 * bpp) - 1
            for x, c in out.items():
                other = out.get(x ^ 1, c) if self.swap_key and x0 & 1 else c
                if not R.compare_pass(key, r[R.CLR_CMP_MASK], r[R.CLR_CMP_CLR_SRC], r[R.CLR_CMP_CLR_DST], other, old[x], bpp):
                    continue
                if self.clip[0] <= x * scissor_unit <= self.clip[2] and self.clip[1] <= y <= self.clip[3]:
                    c, mask = R.rop3(rop, r[R.DP_BRUSH_FRGD_CLR], c, old[x]), r[R.DP_WRITE_MASK]
                    self.vram[y * pitch + x * bpp:y * pitch + x * bpp + bpp] = (c & mask | old[x] & ~mask & (1 << 8 * bpp) - 1).to_bytes(4, "little")[:bpp]
        if r[0x1A20] & 15 not in PALETTES and not self.early:
            self.pal = [0x1234] * 256           # its memory held texels
        if self.carry:
            r[0x19AC] = r[0x19AC] + h * r[0x19A4] & 0xFFFFFFF

    def soft(self, pu, pv, last, masked):
        u, v, fx, fy = min(pu >> 16, last[0]), min(pv >> 16, last[1]), pu >> 12 & 15, pv >> 12 & 15
        below = min(v + 1, last[1])
        four = [self.texel(a, b, True) for b in (v, below) for a in (u, min(u + 1, last[0]))]
        if masked:
            near = four[(fx >> 3) + (fy >> 3) * 2]
            four = [c if c >> 24 else near for c in four]
            if not near >> 24:
                return None
        if self.border and self.r[0x1CB0] & self.border == self.border and fy >= 8 and below != v:
            four[:2] = [self.r[self.suite.S.PRIM_TEXTURE_BORDER_COLOR_C]] * 2
        out = 0
        for k in (0, 8, 16, 24):
            a, b, c, d = (q >> k & 255 for q in four)
            up = a * (16 - fx) + b * fx + 4 >> 3
            out |= (up * (16 - fy) + (c * (16 - fx) + d * fx + 4 >> 3) * fy + 16 >> 5) << k
        if self.r[0x1A20] & 15 in (11, 12):
            out = out & 0xFF000000 | self.suite.T.yuv(out >> 16 & 255, out >> 8 & 255, out & 255) & 0xFFFFFF
        return out


def plain(v):
    if isinstance(v, dict):
        return v["value"] if set(v) == {"value", "hex"} else {k: plain(x) for k, x in v.items()}
    return [plain(x) for x in v] if isinstance(v, list) else v


def run(model, only=None):
    res = tempfile.mkdtemp()
    runner = Runner(pt.Rig(model), res, only=only, out=open(os.devnull, "w"))
    runner.boot_state = {runner.rig.info.devices[0].name: {"r128_init": {"ok": True}}}
    runner.booted_for = runner._boot_key(runner.rig.info)
    for t in load_tests([os.path.join(ROOT, "device-tests", "rage128_2d_scaler.py")]):
        model.suite = t.module
        if only is None or t.name in only:
            runner.run_test(t)
    runner.close()
    with open(os.path.join(res, "failures.jsonl")) as f:
        failed = [json.loads(line) for line in f]
    got, more = {}, {}
    with open(os.path.join(res, "results.jsonl")) as f:
        for r in map(json.loads, f):
            k = r["test"][12:], str(r["case"]), r["what"]
            got[k], more[k] = plain(r["value"]), {n: plain(v) for n, v in r.items()}
    return failed, got, more, runner.summary


def main():
    path = os.path.join(tempfile.mkdtemp(), "ucode.bin")
    with open(path, "wb") as f:
        f.write(r128_ucode.pack(pt.made_up_image()))
    os.environ["PCIPOKE_R128_UCODE"] = path
    check = pt.check
    names = lambda failed: sorted({(f["test"][12:], str(f["case"]), f.get("check") or f.get("message")) for f in failed})       # noqa: E731
    failed, got, more, summary = run(Card())
    n = sum(sum(v.values()) for v in summary.values())
    check(not failed and n > 300, f"all {n} cases pass {names(failed)[:8]}")
    if "-v" in sys.argv:
        for k, v in got.items():
            if not k[2].startswith("file "):
                print("    ", *k, str(v)[:300], str({a: b for a, b in more[k].items() if a in ("first", "row", "texel", "odd")})[:200])

    def best(test, case, what="fits"):
        """The readings that get nothing wrong."""
        return [n for n, v in got[test, case, what].items() if v[0] == 0]
    black = lambda c: "a black upper row" in best("context", c)        # noqa: E731
    check([c for c in ("clean", "ones", "ones-border", "bit11", "wrap-t3", "wrap-s3", "wrap-both3", "size", "clean-again", "packet-clean", "packet-ones") if black(c)] == ["ones", "wrap-t3", "wrap-both3", "packet-ones"],
          "which cases have a black upper row")
    pal = lambda c: got["palette", c, "pixels in the palette's colours"]        # noqa: E731
    check(pal("early")["20"] < 100 and pal("survives") == {"0": 960, "40": 960} and pal("destroyed")["40"] < 100, "the palette's memory")
    check(got["address", "16bit-3dtile2", "layout"] == ["tiles, pitch 512, every other row's number XOR 0"], "tiles by the 3D engine's register")
    check(got["hang", "bit28", "the engine finishes"] is False and got["hang", "bit31", "the engine finishes"] is True, "bits that hang")
    check({"SCALE_START", "SCALE_OFFSET_0", "PRIM_TEX_0_OFFSET_C", "SCALE_3D_DATATYPE", "PRIM_TEX_CNTL_C", "TEX_CNTL", "TEX_CNTL_C"} == set(got["regs", "fn1", "also changed"]), f"registers {got['regs', 'fn1', 'also changed']}")
    for what, model, tests in [("no tiles", Card(tiles=False), {"address"}), ("no multiplier", Card(times=False), {"address", "hang"}), ("a palette of its own", Card(early=True), {"palette"}), ("no end of the source", Card(repeats=False), {"copy", "walk", "edge"}),
                               ("low bits dropped", Card(low=4), {"walk"}), ("alpha always kept", Card(keep_alpha=False), {"copy", "filter", "blend", "key", "format"}),
                               ("blending without its enable bit", Card(enable=False), {"blend"}), ("the key at the right pixel", Card(swap_key=False), {"key"}), ("a pitch in bytes", Card(pitch_bytes=True), {"address", "copy", "again"}),
                               ("going on where the first stopped", Card(carry=True), {"again"}), ("no border colour", Card(border=0), {"context"})]:
        failed, _, _, _ = run(model, {f"r128_scaler_{n}": None for n in tests | {"copy", "again"}})
        seen = {f["test"][12:] for f in failed}
        check(seen == tests, f"{what}: found by {sorted(seen)}")
    print(f"\n{pt.failures} failure(s)")
    return 1 if pt.failures else 0


if __name__ == "__main__":
    sys.exit(main())
