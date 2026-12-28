#!/usr/bin/env python3
"""device-tests/rage128_cce_2d.py against a mock CCE that takes 2D packets as the Mac
microcode does. It checks that the suite builds the packets it means to and can tell the
readings apart. The drawing underneath is the register suites' own models, so it says
nothing about the real card.

    python3 harness-tests/rage128_cce_2d_test.py [-v]
"""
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

BRUSH_DWORDS = {0: 2, 1: 2, 8: 32, 9: 32, 13: 0, 15: 0}


def s14(v):
    v &= 0x3FFF
    return v - 0x4000 if v & 0x2000 else v


class Cce(pt.Cce):
    """corner: PAINT draws its corner. source_fields: False leaves GMC bits 0 and 2's dwords out for packets without a
    source. palette_index: LOAD_PALETTE's first dword is an index. half_start: the scaler uses dword 6. lose: a packet
    type that takes one dword more than it was sent. key_after: the scaler's colour key sees
    the pixel drawn next to it, not the texel."""

    def __init__(self, corner=0, source_fields=True, palette_index=False, half_start=True, lose=None, key_after=True):
        self.key_after = key_after
        self.corner, self.source_fields, self.palette_index = corner, source_fields, palette_index
        self.half_start, self.lose, self.suite = half_start, lose, None
        super().__init__()

    modes = (7,)

    def power_on(self):
        super().power_on()
        self.stream, self.palette, self.mode24, self.ring = [], [0] * 256, 0, None

    def push(self, off, v):
        self.stream.append(v)
        self.run()

    def busy(self):
        return bool(self.stream)

    def write(self, off, v):
        if off == 0xF0 and v & 1:
            self.stream, self.ring = [], None
        super().write(off, v)

    def run(self):
        if self.mode not in self.modes or not self.r.get(0x7FC, 0) & pt.FREERUN:
            return
        while self.stream:
            h = self.stream[0]
            n = 0 if h >> 30 == 2 else (h >> 16 & 0x3FFF) + 1
            if h >> 30 == 3 and h >> 8 & 0x7F == self.lose:
                n += 1
            if len(self.stream) <= n:
                return
            data, self.stream = self.stream[1:n + 1], self.stream[n + 1:]
            if h >> 30 == 0:
                for i, v in enumerate(data):
                    self.engine(((h & 0x7FF) + (0 if h & 0x8000 else i)) << 2, v)
            elif h >> 30 == 3:
                self.packet(h >> 8 & 0xFF, data)

    def engine(self, off, v):
        R = self.suite.R
        if off == R.DP_GUI_MASTER_CNTL:
            self.r[off] = v & 0x7FFFFFFF
            if not v & 1:
                self.po(R.SRC_OFFSET, self.r[R.DEFAULT_PITCH] << 21 | self.r[R.DEFAULT_OFFSET] >> 5)
            if not v & 2:
                self.po(R.DST_OFFSET, self.r[R.DEFAULT_PITCH] << 21 | self.r[R.DEFAULT_OFFSET] >> 5)
            edge = self.r[R.DEFAULT_SC_BOTTOM_RIGHT]
            if not v & 4:
                self.engine(R.SRC_SC_BOTTOM_RIGHT, edge)
            if not v & 8:
                self.engine(R.SC_TOP_LEFT, 0)
                self.engine(R.SC_BOTTOM_RIGHT, edge)
            self.r[R.DP_CNTL] = self.r.get(R.DP_CNTL, 0) | 0x8003
            if v & 1 << 28:
                self.r[R.CLR_CMP_CNTL] = 0
        elif off in (R.SC_TOP_LEFT, R.SC_BOTTOM_RIGHT, R.SRC_SC_BOTTOM_RIGHT):
            x, y = {R.SC_TOP_LEFT: (R.SC_LEFT, R.SC_TOP), R.SC_BOTTOM_RIGHT: (R.SC_RIGHT, R.SC_BOTTOM),
                    R.SRC_SC_BOTTOM_RIGHT: (R.SRC_SC_RIGHT, R.SRC_SC_BOTTOM)}[off]
            self.r[x], self.r[y] = v & 0x3FFF, v >> 16 & 0x3FFF
        elif off == 0x196C:                     # 0x1968: the format in bits 13:12, the index in its low byte
            at = self.r[0x1968]
            self.palette[at & 255] = self.suite.PALETTE_FORMATS[self.suite.PALETTE_STORES[at >> 12 & 3]](v)
            self.r[0x1968] = at & ~255 | at + 1 & 255
        else:
            self.r[off] = v

    def po(self, reg, v):
        self.r[reg], self.r[reg + 4] = (v & 0x1FFFFF) << 5, v >> 21 & 0x3FF

    # ---- the header, as the microcode's shared parser has it
    def head(self, op, data):
        R, p = self.suite.R, list(data)
        g = p.pop(0)
        self.engine(R.DP_GUI_MASTER_CNTL, g)
        source = self.source_fields or op & 0x7F in (0x12, 0x1B, 0x1C)
        if g & 1 and source:
            self.po(R.SRC_OFFSET, p.pop(0))
        if g & 2:
            self.po(R.DST_OFFSET, p.pop(0))
        if g & 4 and source:
            self.engine(R.SRC_SC_BOTTOM_RIGHT, self.scissor(p.pop(0), 2))
        if g & 8:
            self.engine(R.SC_TOP_LEFT, self.scissor(p.pop(0), 0))
            self.engine(R.SC_BOTTOM_RIGHT, self.scissor(p.pop(0), 2))
        b = g >> 4 & 15
        self.brush, self.bdata, self.origin = b, [0] * 64, 0
        if b < 10:
            self.bg = self.bg if b & 1 else p.pop(0)
            self.fg = p.pop(0)
        elif b == 13:
            self.fg = p.pop(0)
        n = self.suite.brush_dwords(b, self.bpp) if b in (10, 11, 12) else BRUSH_DWORDS.get(b, 1)
        self.bdata[:n] = [p.pop(0) for _ in range(n)]
        self.r.update({self.suite.R.BRUSH_DATA0 + 4 * i: v for i, v in enumerate(self.bdata[:n])})
        if g & 1 << 31:
            self.origin = p.pop(0)
        return p

    def scissor(self, v, add):
        return v & 0xFFFF0000 | (v * 3 + add & 0xFFFF) if self.mode24 else v

    bg = fg = 0
    gmc = property(lambda self: self.r[self.suite.R.DP_GUI_MASTER_CNTL])
    bpp = property(lambda self: {2: 1, 4: 2, 5: 3, 6: 4}[self.gmc >> 8 & 15])
    rop = property(lambda self: self.gmc >> 16 & 255)

    def surface(self):
        R = self.suite.R
        assert self.r[R.DST_OFFSET] == 0 and self.r[R.DST_PITCH] == 8, "destination moved"
        n = 64 * 64 * self.bpp
        return R.Surface(bytes(self.vram[:n]), 64 * self.bpp, self.bpp)

    def put(self, s):
        self.vram[:len(s.data)] = s.data

    def clip(self):
        R = self.suite.R
        return tuple(self.r[k] for k in (R.SC_LEFT, R.SC_TOP, R.SC_RIGHT, R.SC_BOTTOM))

    def rect(self, x, y, w, h):
        R, s = self.suite.R, self.surface()

        def pixel(xx, yy):
            if self.brush == 15:
                return R.rop3(self.rop, 0, 0, s.get(xx, yy))
            pat = R.brush_pixel(self.brush, self.bdata, self.origin, xx, yy, False, self.fg, self.bg, self.bpp)
            return None if pat is None else R.rop3(self.rop, pat, 0, s.get(xx, yy))
        self.suite.fill(x, y, w, h, pixel, self.clip())(s)
        self.put(s)

    def host(self, x, y, w, h, data):
        g, s = self.gmc, self.surface()
        self.ring = self.ring or self.suite.H.HostRing()
        kind = {0: "opaque", 1: "transparent", 3: None}[g >> 12 & 3]
        self.suite.host(x, y, w, h, data, self.ring, kind, (g >> 24 & 7) == 4, bool(g & 1 << 14),
                        self.r[0x15D8], self.r[0x15DC])(s)
        self.put(s)

    def packet(self, op, p):
        R, kind = self.suite.R, op & 0x7F
        if op & 0x80:
            p = self.head(op, p)
        take = p.pop
        if kind == 0x11:
            while p:
                a, b = take(0), take(0)
                x, y = s14(a), s14(a >> 16)
                self.rect(x, y, max(s14(b) - x + self.corner, 0), max(s14(b >> 16) - y + self.corner, 0))
        elif kind == 0x1A:
            while p:
                a, b = take(0), take(0)
                self.rect(s14(a >> 16), s14(a), b >> 16, b & 0x3FFF)
        elif kind in (0x12, 0x1B, 0x1C):
            key = None
            if kind == 0x1C:
                key = (take(0), take(0), take(0))
            while p:
                a, b, c = take(0), take(0), take(0)
                s, at, pitch = self.surface(), self.r[R.SRC_OFFSET], self.r[R.SRC_PITCH] * 32
                src = None if at == 0 else R.Surface(bytes(self.vram[at:at + pitch * 64]), pitch, 4)
                self.suite.blit(a >> 16, a & 0xFFFF, s14(b >> 16), s14(b), c >> 16, c & 0xFFFF, src, self.rop, self.fg,
                                self.clip(), (self.r[R.SRC_SC_RIGHT], self.r[R.SRC_SC_BOTTOM]), key)(s)
                self.put(s)
        elif kind == 0x15:
            pts, s, state = [(s14(v), s14(v >> 16)) for v in p], self.surface(), None
            self.r[R.BRUSH_Y_X] = 0
            for (x0, y0), (x1, y1) in zip(pts, pts[1:]):
                ln = self.suite.L.ati_line(x0, y0, x1 - x0, y1 - y0, brush=self.brush, data=self.bdata, origin=0,
                                           fg=self.fg, bg=self.bg, rop=self.rop, cntl=self.r[R.DP_CNTL] & 0x8120,
                                           clip=self.clip())
                ln.lnth -= 1
                state = state or self.suite.L.new_state(ln)
                self.suite.L.draw_model("card", ln, s, state)
            self.put(s)
        elif kind in (0x18, 0x1D):
            entries = 1 if kind == 0x1D else take(0) if p else 0
            for _ in range(entries):
                spans = len(p) - 1 if kind == 0x1D else take(0)
                if not p:                       # a layout that isn't this one
                    break
                y = take(0)
                for _ in range(min(spans, len(p))):
                    v = take(0)
                    self.rect(v & 0xFFFF, y & 0xFFFF, (v >> 16) - (v & 0xFFFF), y >> 16)
                if not p:
                    break
        elif kind == 0x14:
            self.r[0x15D8], self.r[0x15DC] = take(0), take(0)
            while p:
                a, b, n = take(0), take(0), take(0)
                self.host(s14(a), s14(a >> 16), b & 0xFFFF, b >> 16, [take(0) for _ in range(n)])
        elif kind == 0x19:
            a, b = take(0), take(0)
            self.host(s14(a), s14(a >> 16), b & 0xFFFF, b >> 16, p)
        elif kind == 0x13:
            self.r[0x15D8] = take(0)
            base = take(0)
            x, y = s14(base), s14(base >> 16)
            while p:
                g = take(0)
                x += (g & 0xFF ^ 0x80) - 0x80
                w, h = g >> 16 & 0xFF, g >> 24
                bits = [take(0) for _ in range((w * h + 31) // 32)]
                if bits:
                    self.host(x, y - ((g >> 8 & 0xFF ^ 0x80) - 0x80), w, h, bits)
        elif kind == 0x1E:
            self.engine(R.SC_TOP_LEFT, self.scissor(take(0), 0))
            self.engine(R.SC_BOTTOM_RIGHT, self.scissor(take(0), 2))
        elif kind == 0x1F:
            self.mode24 = take(0)
        elif kind == 0x2C:
            first = take(0)
            self.r[0x1A20], self.r[0x1CA0] = first, 0x100
            self.r[0x1968] = 0x1000 + (first if self.palette_index else 0)
            for v in p:
                self.engine(0x196C, v)
        elif kind in (0x16, 0x17):
            key = (take(0), take(0), take(0)) if kind == 0x17 else None
            self.scale(p, key)

    def scale(self, b, key):
        s = self.surface()
        self.r[0x1CA0], self.r[0x1A20], self.r[0x19D8] = b[0], b[3], b[6]
        lanes = [0, 0]
        left = lanes[:]
        for y in range(b[10] >> 16):
            row = []
            for x in range(b[10] & 0xFFFF):
                u = ((b[6] & 0xFFFF) * self.half_start * 0x8000 + x * b[7]) >> 16
                v = ((b[6] >> 16) * self.half_start * 0x8000 + y * b[8]) >> 16
                i = v * b[5] * 8 + u
                if not b[0] & 0x400:            # filtered, weights in halves
                    px, py = x * b[7], y * b[8]
                    c, fx, fy = 0, px >> 15 & 1, py >> 15 & 1
                    for k in range(4):
                        at = b[4] + 4 * (((py >> 16) * 64) + (px >> 16)) + k
                        q = [self.vram[at], self.vram[at + 4], self.vram[at + 256], self.vram[at + 260]]
                        c |= ((q[0] * (2 - fx) + q[1] * fx) * (2 - fy) + (q[2] * (2 - fx) + q[3] * fx) * fy + 2 >> 2) << 8 * k
                elif b[3] == 6:
                    c = int.from_bytes(self.vram[b[4] + 4 * i:b[4] + 4 * i + 4], "little")
                elif b[3] == 2:
                    c = self.palette[self.vram[b[4] + i]]
                else:
                    c = self.palette[self.vram[b[4] + i] & 15]
                raw, c = c, c | 0xFF000000
                dx = (b[9] >> 16) + x
                lanes[dx & 1] = c if self.key_after else raw
                row.append((dx, c, raw))
            for dx, c, raw in row:              # the key sees the other pixel of the pair
                other = {q[0]: q[1] for q in row}.get(dx ^ 1, left[dx & 1 ^ 1])
                if not key or (other if self.key_after else raw) != key[1]:
                    s.set(dx, (b[9] & 0xFFFF) + y, c)
            left = lanes[:]
        self.put(s)


def run(model, suite="rage128_cce_2d.py"):
    res = tempfile.mkdtemp()
    runner = Runner(pt.Rig(model), res, out=open(os.devnull, "w"))
    runner.boot_state = {runner.rig.info.devices[0].name: {"r128_init": {"ok": True}}}
    runner.booted_for = runner._boot_key(runner.rig.info)
    for t in load_tests([os.path.join(ROOT, "device-tests", suite)]):
        model.suite = t.module
        runner.run_test(t)
    runner.close()
    with open(os.path.join(res, "failures.jsonl")) as f:
        failed = {(r["test"], str(r["case"])): r for r in map(json.loads, f)}
    with open(os.path.join(res, "results.jsonl")) as f:
        fits = {(r["test"], r["case"]): r["value"] for r in map(json.loads, f) if r["what"] == "fits"}
    return failed, fits, sum(sum(v.values()) for v in runner.summary.values())


def main():
    path = os.path.join(tempfile.mkdtemp(), "ucode.bin")
    with open(path, "wb") as f:
        f.write(r128_ucode.pack(pt.made_up_image()))
    os.environ["PCIPOKE_R128_UCODE"] = path
    check = pt.check

    failed, fits, n = run(Cce())
    check(not failed, f"microcode's readings: all {n} cases pass " + "; ".join(
        f"{k}: {v.get('message') or v.get('check')}" for k, v in list(failed.items())[:6]))
    if "-v" in sys.argv:
        for k, v in fits.items():
            print("    ", *k, v)
    amb = [k for k, v in fits.items() if len(v) > 1 and k[0] != "r128_pkt_polyline"
           and k != ("r128_pkt_scale", "keyed")]
    check(set(amb) <= {("r128_pkt_text", c) for c in ("plain", "height-33", "one-pixel", "opaque", "space", "wide")},
          f"only the plain cases fit several readings ({amb})")
    check(fits["r128_pkt_blit", "28"] == ["nothing"], "0x28 does nothing without a handler")

    for what, model, tests in [
            ("PAINT's corner drawn", Cce(corner=1), {"r128_pkt_paint"}),
            ("no source dwords in packets without a source", Cce(source_fields=False), {"r128_pkt_header"}),
            ("NEXT_CHAR takes one dword too many", Cce(lose=0x19), {"r128_pkt_next_char"})]:
        failed, fits, _ = run(model)
        check({k[0] for k in failed} == tests, f"{what}: found by {sorted({k[0] for k in failed})}")
    _, fits, _ = run(Cce(palette_index=True, half_start=False, key_after=False))
    check(fits["r128_pkt_scale", "ci8"] == ["565, first dword is an index"]
          and fits["r128_pkt_scale", "start-2-4"] == ["start ignored"]
          and fits["r128_pkt_scale", "keyed"] == ["key against the texel"], "the other palette and scaler readings are told apart")
    print(f"\n{pt.failures} failure(s)")
    return 1 if pt.failures else 0


if __name__ == "__main__":
    sys.exit(main())
