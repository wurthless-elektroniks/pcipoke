#!/usr/bin/env python3
"""device-tests/rage2_vram_weak.py and its report against a mock card that draws with tools/rage2_render.c and has a weak
bit of its own: bit 11 of the dword at 0x305150 reads 1, where it holds 0, on one CPU read in 50 (and on every read of a sweep's 256 KB
chunk, so that one pass shows it). Checks that the suite
runs, that the report finds the weak bit in the CPU and sweep cases and nowhere else, and that the texture cases' majority
is the renderer's. Whether the card does any of this is the card's to say.

    python3 harness-tests/rage2_vram_weak_test.py [-v]
"""
import os
import random
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(ROOT, "client"))
sys.path.insert(0, os.path.join(ROOT, "tools"))
import rage2_fields_test as ft  # noqa: E402
import rage2_vram_weak_report as rw  # noqa: E402
from pcipoke.runner import Runner, load_tests  # noqa: E402
from rage2_render import Renderer, upload, write  # noqa: E402

failures = 0
WEAK, RATE = 0x305150, 50


def check(cond, what):
    global failures
    print(("ok   " if cond else "FAIL ") + what)
    if not cond:
        failures += 1


class Model(ft.Model):
    """Everything written since the engine reset, drawn by the renderer when VRAM is read."""

    def __init__(self, renderer):
        super().__init__()
        self.renderer, self.log, self.image, self.start = renderer, [], None, None

    def write(self, off, v):
        if off == 0x0D0 and not v & 0x100:              # engine reset: start again from what VRAM holds
            self.start, self.log = self.drawn(), []
        if off >= 0x100:
            self.log.append(write(off, v))
            self.image = None
        super().write(off, v)

    def upload(self, at, data):
        self.log.append(upload(at, data))
        self.image = None

    def rect(self):
        pass

    def trap(self):
        pass

    def drawn(self):
        if self.image is None:
            self.image = self.renderer.draw(stream=b"".join(self.log), start=self.start)
        return self.image


class Rig(ft.Rig):
    def __init__(self, model):
        super().__init__(model)
        self.rng = random.Random(1)

    def _vram_read(self, a, length):
        data = bytearray(self.m.drawn()[a:a + length])
        if a <= WEAK < a + length and not data[WEAK - a + 1] & 8 and (length == 256 << 10 or self.rng.randrange(RATE) == 0):
            data[WEAK - a + 1] |= 8                     # bit 11
        return bytes(data)

    def read(self, addr, width=4):
        if addr >= ft.REGS:
            return super().read(addr, width)
        return int.from_bytes(self._vram_read(addr - ft.dt.APER, width), "little")

    def read_block(self, addr, length, width=4):
        return self._vram_read(addr - ft.dt.APER, length)

    def write(self, addr, value, width=4):
        if addr < ft.REGS:
            self.m.upload(addr - ft.dt.APER, value.to_bytes(width, "little"))
            return
        super().write(addr, value, width)

    def write_block(self, addr, data, width=4):
        self.m.upload(addr - ft.dt.APER, bytes(data))

    def delay(self, us):
        pass

    def batch(self):
        """As the real client's: a batched block read has .data, everything else .value."""
        rig = self

        class Result:
            def __init__(self, name, got):
                self.data, self.value = (got, None) if name in ("read_block", "read_rect") else (None, got)

        class Batch:
            def __enter__(self):
                return self

            def __exit__(self, *exc):
                return False

            def __getattr__(self, name):
                fn = getattr(rig, name)
                return lambda *a, **k: Result(name, fn(*a, **k))
        return Batch()


def main():
    with Renderer() as renderer:
        rig, res = Rig(Model(renderer)), tempfile.mkdtemp()
        os.environ["RAGE2_WEAK_PASSES"] = "1"
        runner = Runner(rig, res, out=open(os.devnull, "w"))
        runner.boot_state = {rig.info.devices[0].name: {"gu_init": {"ok": True, "vram_bytes": 4 << 20}}}
        runner.booted_for = runner._boot_key(rig.info)
        for t in load_tests([os.path.join(ROOT, "device-tests", "rage2_vram_weak.py")]):
            runner.run_test(t)
        runner.close()
        got = runner.summary
        check(all(sum(v.values()) == v["pass"] for v in got.values()) and sum(v["pass"] for v in got.values()) == 22,
              f"every case runs: {dict(got)}")
        text = rw.report(res, renderer)
        if "-v" in sys.argv:
            print(text)
        lines = {line.split("|")[1].strip(): line for line in text.splitlines() if line.startswith("| ")}
        weak_word = [lines[c] for c in ("weak_zero", "weak_seen", "weak_bit11_only_clear")]
        check(all("(bits 11)" in line for line in weak_word) and "(bits" not in lines["weak_bit11_set"]
              and not any("(bits" in lines[c] for c in lines if c.startswith("control_")), "the weak bit, at its word only")
        check("11:" in lines["zero"] and "11:" in lines["5a"] and "11:" not in lines["a5"],
              "the sweep finds it where the pattern leaves bit 11 clear (0xAAAAAAAA sets it)")
        check(all("exact" in lines[f"{p}_{s}"] for p in ("weak", "control")
                  for s in ("point_magnified", "bilinear_magnified", "point_minified", "bilinear_minified")),
              "texture cases: the majority is the renderer's")
    print(f"\n{failures} failure(s)")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
