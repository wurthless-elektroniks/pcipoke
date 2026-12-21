#!/usr/bin/env python3
"""tools/rage2_render.c, device-tests/rage2_trilinear.py and its report, without a rig. The mock card draws with the renderer
itself, from everything written to it: so this checks that the suite records all that its drawing depends on (writes, maps,
the noise past them) and that the report draws it again. Whether the renderer is right is macrun_replay.py's business.

    python3 harness-tests/rage2_trilinear_test.py [-v]
"""
import os
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(ROOT, "client"))
sys.path.insert(0, os.path.join(ROOT, "tools"))
import rage2_fields_test as ft  # noqa: E402
import rage2_trilinear_report as rt  # noqa: E402
from pcipoke.runner import Runner, load_tests  # noqa: E402
from rage2_render import Renderer, upload, write  # noqa: E402

failures = 0


def check(cond, what):
    global failures
    print(("ok   " if cond else "FAIL ") + what)
    if not cond:
        failures += 1


class Model(ft.Model):
    """Keeps every register write since the engine reset, and draws them all when the surface is read."""

    def __init__(self, renderer):
        super().__init__()
        self.renderer, self.log = renderer, []

    def write(self, off, v):
        if off == 0x0D0 and not v & 0x100:
            self.log = []
        if off >= 0x100:
            self.log.append(write(off, v))
        super().write(off, v)

    def rect(self):
        pass

    def trap(self):
        pass

    def finish(self):
        maps = bytes(self.vram[rt.TEX:rt.TEX + (320 << 10)])
        palette = [write(0x37C, i << 24 | rgb) for i, rgb in enumerate(rt.PALETTE)]
        return self.renderer.draw(stream=upload(rt.TEX, maps) + b"".join(palette + self.log))


class Rig(ft.Rig):
    def read_block(self, addr, length, width=4):
        a = addr - ft.dt.APER
        return self.m.finish()[a:a + length] if a == rt.SURF else super().read_block(addr, length, width)


def run(model, name, only=None):
    rig, res = Rig(model), tempfile.mkdtemp()
    tests = load_tests([os.path.join(ROOT, "device-tests", "rage2_trilinear.py")])
    runner = Runner(rig, res, out=open(os.devnull, "w"), only=only or {})
    runner.boot_state = {rig.info.devices[0].name: {"gu_init": {"ok": True, "vram_bytes": 4 << 20}}}
    runner.booted_for = runner._boot_key(rig.info)
    for t in tests:
        if not only or t.name in only:
            runner.run_test(t)
    runner.close()
    got = runner.summary.values()
    check(got and all(sum(v.values()) == v["pass"] for v in got), f"{name}: {sum(v['pass'] for v in got)} cases pass")
    return res


def pixels(renderer, writes, count, **kw):
    image = renderer.draw(writes=writes, **kw)
    return [int.from_bytes(image[2 * i:2 * i + 2], "little") for i in range(count)]


def main():
    with Renderer() as renderer:
        # a shaded span, no dither: 40 pixels of a red ramp, clipped at 32, drawn from the trapezoid registers alone
        span = [(0x100, 8 << 22), (0x2A8, 31 << 16), (0x2B4, 7 << 16), (0x2C8, 0xFFFFFFFF), (0x2D0, 0x30030203), (0x1FC, 0x2902C1),
                (0x124, 0x3FFFF), (0x12C, 0x3FFFE), (0x130, 0xE823), (0x134, 0), (0x138, 0x3FFFF), (0x140, 0x3FFFE),
                (0x3C0, 8 << 16), (0x3C8, 0), (0x120, 1 << 31 | 40 << 16 | 0x8000 | 1)]
        check(pixels(renderer, span, 40) == [x << 10 for x in range(32)] + [0] * 8 and renderer.pixels == 40, "a clipped span")
        fogged = [(o, v | 5 << 19 | 4 << 16 | 2 << 11) if o == 0x1FC else (o, v) for o, v in span]
        check(set(pixels(renderer, [(0x2C4, 0xFFFFFFFF)] + fogged, 32)) == {0x7FFF}, "all fog at alpha 0")

        res = run(Model(renderer), "suite")
        a = rt.analyse(res)
        if "-v" in sys.argv:
            print(rt.report(a, True))
        off = [k for k, r in a.items() if r["stuck"] or r["right"] < r["of"]]
        check(len(a) == 54 and not off, f"the report draws every case again {off}")
        shape = [r for (t, _), r in a.items() if t == "rage2_trilinear_shape"]
        check(all(r["known"] for r in shape) and sum(r["outside"] for r in shape) > 10000,
              "the non-square cases read past their maps, into the noise they put there")
        # a card whose memory past the maps differs: only the non-square cases notice
        model = Model(renderer)
        def finish():
            # memory past the last level (the smallest map, at the highest TEX_k_OFF written) left at 0
            end = max(v for o, v in model.r.items() if 0x1C0 <= o <= 0x1E8) + 64 - rt.TEX
            return renderer.draw(stream=upload(rt.TEX, bytes(model.vram[rt.TEX:rt.TEX + end])) + b"".join(
                [write(0x37C, i << 24 | rgb) for i, rgb in enumerate(rt.PALETTE)] + model.log))
        model.finish = finish
        a = rt.analyse(run(model, "suite, the noise past the maps missing"))
        check({t for (t, _), r in a.items() if r["right"] < r["of"]} == {"rage2_trilinear_shape"}, "noticed by the non-square cases only")
    print(f"\n{failures} failure(s)")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
