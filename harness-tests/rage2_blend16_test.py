#!/usr/bin/env python3
"""device-tests/rage2_blend16.py and rage2_light.py, and their reports, against a mock engine that textures, lights,
blends and dithers from the registers. Its rules can be changed, to show that the reports notice; what the cards do is
the cards' to say.

    python3 harness-tests/rage2_blend16_test.py [-v]
"""
import os
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(ROOT, "client"))
sys.path.insert(0, os.path.join(ROOT, "tools"))
import rage2_blend16_report as rb  # noqa: E402
import rage2_fields_test as ft  # noqa: E402
import rage2_light_report as rl  # noqa: E402
from pcipoke.runner import Runner, load_tests  # noqa: E402
from rage2_dither_report import RAGE_PRO, m_full  # noqa: E402

failures = 0
# a product with steps of its own, unlike any of the plain formulas for some values
T = [x * (f + 1) + (0 if x % 8 == 0 or f in (0, 255) else -(x * f % 5 == 0) * 40) >> 8 for x in range(256) for f in range(256)]
T = [max(0, v) for v in T]


def check(cond, what):
    global failures
    print(("ok   " if cond else "FAIL ") + what)
    if not cond:
        failures += 1


class Model(ft.Model):
    """By default as the cards do (run 20261221-111621). cut_reads: pixels outside the scissor blend with memory; plain:
    modulate is c i / 255; light_alpha: under modulate the blender's alpha is the texel's times the iterator's; u_first: the
    filter's order; expand: the destination's levels by bit replication."""

    def __init__(self, cut_reads=True, plain=False, light_alpha=False, u_first=False, expand=True):
        super().__init__()
        self.cut_reads, self.plain, self.light_alpha, self.u_first = cut_reads, plain, light_alpha, u_first
        self.expand, self.carry = expand, [0, 0, 0]

    def write(self, off, v):
        if off == 0x0D0 and not v & 0x100:
            self.carry = [0, 0, 0]
        super().write(off, v)

    def rect(self):
        x0, y0 = ft.sext(self.dst_y_x >> 16, 13), self.dst_y_x & 0x7FFF
        w, h = (self.hw >> 16) & 0x1FFF, self.hw & 0x7FFF
        assert (x0, y0, w, self.r[0x2D0]) == (0, 0, 256, 0x00060606)        # the suites' clears
        at = (self.r[0x100] & 0xFFFFF) * 8
        self.vram[at:at + 1024 * h] = self.r[0x2C4].to_bytes(4, "little") * (256 * h)

    def texel(self, u, v, fmt):
        n = 4 if fmt == 6 else 2
        at = self.r[0x1C0 + 4 * 8] + n * ((v & 255) * 256 + (u & 255))
        raw = int.from_bytes(self.vram[at:at + n], "little")
        if fmt == 6:
            return raw >> 16 & 255, raw >> 8 & 255, raw & 255, raw >> 24
        if fmt == 15:
            return tuple((raw >> k & 15) * 17 for k in (8, 4, 0, 12))
        if fmt == 4:
            return (raw >> 11) * 33 >> 2, (raw >> 5 & 63) * 65 >> 4, (raw & 31) * 33 >> 2, 255
        return tuple((raw >> k & 31) * 33 >> 2 for k in (10, 5, 0)) + (255 * (raw >> 15),)

    def trap(self):
        r = lambda o, b: ft.sext(self.r.get(o, 0), b)   # noqa: E731
        s3d, pix, zc = self.r[0x1FC], self.r[0x2D0], self.r.get(0x14C, 0)
        dst, bpp = pix & 15, 4 if pix & 15 == 6 else 2
        base, pitch = (self.r[0x100] & 0xFFFFF) * 8, (self.r[0x100] >> 22) * 8
        zbase = (self.r.get(0x148, 0) & 0xFFFFF) * 8
        lead, y0, rows = ft.sext(self.dst_y_x >> 16, 13), ft.sext(self.dst_y_x, 15), self.lnth & 0x7FFF
        sc, fmt = self.scissor("3d"), pix >> 28
        light, fogged, blends = s3d >> 22 & 3, s3d >> 11 & 3 == 2, s3d >> 11 & 3
        bits, shift = {6: ((8, 8, 8), (16, 8, 0)), 4: ((5, 6, 5), (11, 5, 0)), 3: ((5, 5, 5), (10, 5, 0))}[dst]
        fog = [self.r[0x2C4] >> k & 255 for k in (16, 8, 0)]
        starts = ((0x3C8, 0x3C0, 0x3C4), (0x3D4, 0x3CC, 0x3D0), (0x3E0, 0x3D8, 0x3DC), (0x3F8, 0x3F0, 0x3F4))
        iters = [[r(o, 25) & ~15 for o in regs] for regs in starts]
        for row in range(rows):
            y = y0 + row
            if s3d & 0xE == 0xC:
                self.carry = [0, 0, 0]
            for i in range(self.trail - lead):
                x = lead + i
                inside = ok = sc[0] <= x <= sc[1] and sc[2] <= y <= sc[3]
                if zc & 1 and inside:
                    z = zbase + 2 * (y * pitch + x)
                    ok = (r(0x3EC, 29) + i * r(0x3E4, 29)) >> 12 < int.from_bytes(self.vram[z:z + 2], "little")
                *c, a = [rb.component(v + i * xi + row * yi) for v, xi, yi in iters]
                if s3d >> 6 & 3 == 2:
                    s, v = r(0x354, 26) + i * r(0x34C, 26), r(0x36C, 26) + row * r(0x368, 26)
                    tx = self.texel(s >> 18, v >> 18, fmt)
                    ta = tx[3]
                    if s3d & 1 << 25:
                        s, v = s - (1 << 17), v - (1 << 17)
                        f, g, q = s >> 15 & 7, v >> 15 & 7, []
                        near = [[self.texel((s >> 18) + n, (v >> 18) + w, fmt) for n in (0, 1)] for w in (0, 1)]
                        if not self.u_first:
                            near, f, g = list(zip(*near)), g, f
                        for l, m in near:
                            q.append([self.halves(e, h, f) for e, h in zip(l, m)])
                        tx = [self.halves(e, h, g) for e, h in zip(*q)]
                    use = ta if s3d & 1 << 30 else a
                    c = [self.lit(light, s3d >> 30 & 1, e, j, ta, a) for e, j in zip(tx, c)]
                    if light != 2:
                        a = T[ta << 8 | a] if self.light_alpha and light == 1 else use
                at = base + (y * pitch + x) * bpp
                old = int.from_bytes(self.vram[at:at + bpp], "little") if inside or self.cut_reads else 0
                value = 0
                for k in range(3):
                    if blends:
                        d = old >> shift[k] & (1 << bits[k]) - 1
                        d = fog[k] if fogged else d << 8 - bits[k] | (d >> 2 * bits[k] - 8 if self.expand else 0)
                        c[k] = rb.blended(T, c[k], d, a, s3d, False)
                    m = m_full(c[k], bits[k], dst == 3 and k == 1) if bits[k] < 8 else 0
                    q = c[k] >> 8 - bits[k]
                    if s3d & 6 == 4:
                        q = min((1 << bits[k]) - 1, m + self.carry[k] >> 4)
                        self.carry[k] = m + self.carry[k] & 15
                    elif s3d & 4:
                        q = min((1 << bits[k]) - 1, m + RAGE_PRO[y & 7][x & 3] >> 4)
                    value |= q << shift[k]
                if ok:
                    self.vram[at:at + bpp] = value.to_bytes(bpp, "little")

    @staticmethod
    def halves(e, h, f):
        """e and h by eighths: each product keeps one bit below the units, their sum is rounded."""
        return ((e * (8 - f) // 4) + (h * f // 4) + 1) // 2

    def lit(self, light, map_aen, c, i, ta, ia):
        if light == 1:
            return c * i // 255 if self.plain else T[c << 8 | i]
        if light == 2 and map_aen:
            return min(255, T[c << 8 | ta] + T[i << 8 | 255 - ta])
        if light:
            return T[c << 8 | (ta if map_aen else ia)]
        return c


def run(model, name, only):
    rig = ft.Rig(model)
    res = tempfile.mkdtemp()
    runner = Runner(rig, res, out=open(os.devnull, "w"), only=only)
    runner.boot_state = {rig.info.devices[0].name: {"gu_init": {"ok": True, "vram_bytes": 4 << 20}}}
    runner.booted_for = runner._boot_key(rig.info)
    for t in load_tests([os.path.join(ROOT, "device-tests", name + ".py")]):
        if t.name in only:
            runner.run_test(t)
    runner.close()
    got = runner.summary.values()
    check(all(sum(v.values()) == v["pass"] for v in got), f"{name}: {sum(v['pass'] for v in got)} cases pass")
    return res


BLEND = {"rage2_blend16_mode": {"555_diffusion_45", "565_diffusion_23", "555_init_11", "565_ordered_45", "555_off_45", "565_off_45_fog"},
         "rage2_blend16_factor": {"s2_d3", "s6_d5", "s7_d6"},
         "rage2_blend16_cut": {"left", "right", "far_right", "above", "below", "scissor", "z_fail", "fog_right"},
         "rage2_blend16_again": {"1x1", "3x2", "1x20", "20x1"},
         "rage2_blend16_tex": {"555_45", "4444_45", "4444_22"}}


def main():
    a = rb.analyse(run(Model(), "rage2_blend16", BLEND), T)
    check(len(a) == sum(map(len, BLEND.values())) and all(r["off"] == 0 and r["drawn"] for r in a.values()),
          f"the rule gives every pixel {[(k, r['off']) for k, r in a.items() if r['off']]}")
    if "-v" in sys.argv:
        print(rb.report(a, True))
    cut = {"rage2_blend16_cut": BLEND["rage2_blend16_cut"]}
    a = rb.analyse(run(Model(cut_reads=False), "rage2_blend16", cut), T)
    check(all(r["off"] == 0 for (_, c), r in a.items() if c in ("z_fail", "fog_right"))
          and all(r["off"] and r["others"]["cut reads 0"] == 0 for (_, c), r in a.items() if c not in ("z_fail", "fog_right")),
          "a card whose cut pixels blend with 0: found")
    a = rb.analyse(run(Model(expand=False), "rage2_blend16", {"rage2_blend16_mode": {"565_ordered_45"}}), T)
    check(all(r["off"] and r["others"]["shifted"] == 0 for r in a.values()), "a card that expands by a shift: found")

    light = {"rage2_light_colour": {"modulate", "decal_iter", "decal_noise", "function3_alpha", "modulate_fog"},
             "rage2_light_alpha": {"function0_map_aen", "function1", "function2", "function2_map_aen", "function3_map_aen"},
             "rage2_light_texels": {"555_colour", "565_colour", "4444_alpha"},
             "rage2_light_filter": {"colour_8888", "alpha_4444", "decal"}}
    a = rl.analyse(run(Model(), "rage2_light", light), T)
    check(len(a) == sum(map(len, light.values())) and all(r["exact"] == r["of"] for r in a.values()),
          f"light: the rules give every pixel {[(k, r['exact']) for k, r in a.items() if r['exact'] < r['of']]}")
    if "-v" in sys.argv:
        print(rl.report(a))
    a = rl.analyse(run(Model(plain=True, light_alpha=True, u_first=True), "rage2_light",
                       {"rage2_light_colour": {"modulate_noise"}, "rage2_light_alpha": {"function1_map_aen"},
                        "rage2_light_filter": {"colour_8888"}}), T)
    best = {c: max(r["others"], key=r["others"].get) for (_, c), r in a.items()}
    check(all(r["exact"] < r["of"] for r in a.values()) and best["modulate_noise"] == "c i / 255"
          and best["function1_map_aen"] == "alpha T(texel, iterator)", "a card that lights and filters another way: noticed")
    p = rb.products()
    check(all(p[x << 8 | 255] == x and p[x << 8] == 0 for x in range(256)) and p[200 << 8 | 127] == p[200 << 8 | 128] == 100,
          "the product: T(x, 255) = x, T(x, 0) = 0, factors 127 and 128 alike")
    print(f"\n{failures} failure(s)")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
