#!/usr/bin/env python3
"""device-tests/rage128_scenes.py and tools/rage128_scenes_report.py against the mock card of
rage128_3d_tri_test.py. The capture's picture is what the mock itself draws, so a run has to match
it exactly, and a mock that samples elsewhere mustn't.

    python3 harness-tests/rage128_scenes_test.py
"""
import contextlib
import io
import json
import os
import struct
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, HERE)
import rage128_3d_tri_test as tri  # noqa: E402
import rage128_cce_pio_test as pt  # noqa: E402
import r128_ucode  # noqa: E402
import rage128_capture as cap  # noqa: E402
import rage128_scenes_report as report  # noqa: E402
from pcipoke.runner import Runner, load_tests  # noqa: E402
from rage128_capture_test import bits, record  # noqa: E402

TEXTURE = 0x20000


class Rig(pt.Rig):
    """VRAM may be reached while the CCE has the engine, as long as nothing is going on."""

    def write_block(self, addr, data, width=4):
        assert not self.m.busy(), "VRAM write while busy"
        self.m.vram[addr - pt.VRAM_BASE:addr - pt.VRAM_BASE + len(data)] = data

    shown = ()

    def write32(self, addr, value):
        if addr - pt.REGS in (0x22C, 0x224):
            Rig.shown += ((addr - pt.REGS, value),)
        super().write32(addr, value)

    def write8(self, addr, value):
        if addr < pt.REGS:
            return self.write_block(addr, bytes([value]))
        super().write8(addr, value)


class Models:
    """The triangle suite's models, and the 2D packet suite's for the rest."""

    def __init__(self, triangles):
        self.triangles = triangles

    def __getattr__(self, name):
        return getattr(self.triangles if hasattr(self.triangles, name) else self.triangles.P, name)


def module():
    return next(iter(load_tests([os.path.join(ROOT, "device-tests", "rage128_3d_tri.py")]))).module


class Idle(tri.Card):
    """Takes every packet and draws nothing."""

    def packet(self, op, p):
        pass


def words(S, before, after):
    """A capture: the background painted, a triangle, a texel written by the CPU, a textured triangle."""
    R, P = S.R, S.P
    regs = {R.DEFAULT_PITCH: 8, R.DEFAULT_SC_BOTTOM_RIGHT: P.pair(63, 63), R.DP_GUI_MASTER_CNTL: R.gmc(6), R.DST_PITCH: 8, R.SRC_PITCH: 8, R.SC_RIGHT: 63,
            R.SC_BOTTOM: 63, R.CLR_CMP_MASK: 0xFFFFFFFF, R.DP_WRITE_MASK: 0xFFFFFFFF, S.DST_PITCH_OFFSET_C: P.pitch_offset(0, 64),
            S.DP_GUI_MASTER_CNTL_C: S.GMC_3D, S.SC_BOTTOM_RIGHT_C: P.pair(63, 63), S.MISC_3D: S.MISC, S.SCALE_3D_CNTL: S.SCALE, S.PLANE_3D_MASK_C: 0xFFFFFFFF,
            S.PM4_VC_FPU_SETUP: S.fpu(), S.SETUP_CNTL: S.SETUP | 4 << 3, S.TEX_CNTL_C: S.TEX_CNTL}
    size = len(before)

    def state(at, image):
        return (record(cap.BLOCK, at, 2048, *[regs.get(4 * i, 0) for i in range(2048)]) + record(cap.BLOCK, at + 1, 256, *[0] * 256)
                + record(cap.BLOCK, at + 2, 4, 0, 0, 0, 0) + record(cap.BLOCK, at + 3, size // 4, *struct.unpack(f"<{size // 4}I", image)))

    def packet(p):
        return record(cap.PACKET, len(p) - 1, *p)

    def draw(p):
        return record(cap.DRAW, len(p) - 1, 0, *p[1:])

    out = state(0, bytes(before))
    out += packet(S.C.type3(0x9A, P.header(R.gmc(6), brush=[0xFF203040]) + [0, P.pair(64, 64)]))
    for reg, value in [(S.DST_PITCH_OFFSET_C, P.pitch_offset(0, 64)), (S.DP_GUI_MASTER_CNTL_C, S.GMC_3D), (S.SC_TOP_LEFT_C, 0),
                       (S.SC_BOTTOM_RIGHT_C, P.pair(63, 63)), (0x1720, 8), (0x224, 5), (S.MISC_3D, S.MISC)]:
        out += record(cap.CREG, reg, value)
    out += draw(S.draw(S.BGR, S.positions(S.LEFT, S.BGR, bgr=(.9, .5, .1))))
    out += record(cap.REG, 0x260, 0xFFFFFFFF, 1) + record(cap.VRAM, TEXTURE, 0xFFFFFFFF, 0xFFABCDEF) + record(cap.VRAM, TEXTURE + 4, 0xFFFF00, 0x123400)
    for reg, value in sorted(S.texture(TEXTURE, size=3).items()) + [(S.TEX_CNTL_C, S.TEX_CNTL | S.TEXMAP_ENABLE)]:
        out += record(cap.CREG, reg, value)
    out += draw(S.draw(S.ST, [S.vertex(S.ST, x, y, st=(x / 64, y / 64)) for x, y in S.RIGHT]))
    out += state(cap.AT_END, after)
    return struct.pack(f"<{len(out) + 8}I", cap.MAGIC, cap.VERSIONS[0], 0x10025245, size, 1, 2, 0, 0, *out)


def run(card, scenes, **options):
    res = tempfile.mkdtemp()
    runner = Runner(Rig(card), res, out=open(os.devnull, "w"), options=options)
    runner.boot_state = {runner.rig.info.devices[0].name: {"r128_init": {"ok": True}}}
    runner.booted_for = runner._boot_key(runner.rig.info)
    os.environ["RAGE128_SCENES"] = scenes
    for t in load_tests([os.path.join(ROOT, "device-tests", "rage128_scenes.py")]):
        runner.run_test(t)
    runner.close()
    with open(os.path.join(res, "results.jsonl")) as f:
        got = {(r["case"], r["what"]): r for r in map(json.loads, f)}
    with open(os.path.join(res, "failures.jsonl")) as f:
        failed = [json.loads(line) for line in f]
    return res, got, failed


def reported(res, scenes):
    with contextlib.redirect_stdout(io.StringIO()) as out:
        sys.argv = ["report", res, "--scenes", scenes, "--png", os.path.join(res, "png")]
        report.main()
    return out.getvalue()


def main():
    check, d = pt.check, tempfile.mkdtemp()
    path = os.path.join(tempfile.mkdtemp(), "ucode.bin")
    with open(path, "wb") as f:
        f.write(r128_ucode.pack(pt.made_up_image()))
    os.environ["PCIPOKE_R128_UCODE"] = path
    S, size = module(), pt.VRAM

    def card(kind=tri.Card, **options):
        c = kind(**options)
        c.suite = Models(S)
        return c

    def scene(after, before=bytes(i * 7 & 0xFF for i in range(size))):
        with open(os.path.join(d, "one.r128cap"), "wb") as f:
            f.write(words(S, before, after))

    def columns(text, surface="colour"):
        """The report's cells for a surface."""
        return next(line for line in text.splitlines() if surface in line).replace("|", " ").split()

    scene(bytes(size))
    c = card()
    res, got, failed = run(c, d)
    check(not failed and ("one", "file vram-again.zlib") in got, f"the scene plays, twice {failed[:1]}")
    vram = bytes(c.vram)
    check(vram[TEXTURE:TEXTURE + 7] == b"\xef\xcd\xab\xff" + bytes([(TEXTURE + 4) * 7 & 0xFF]) + b"\x34\x12", "the CPU's writes arrive, bytes and all")
    pixel = struct.unpack_from("<I", vram, 4 * (20 * 64 + 12))[0]
    check(vram[4 * 63:4 * 64] == b"\x40\x30\x20\xff" and pixel == 0xFFE68019, f"background and first triangle ({pixel:08x})")
    scene(vram)
    res, got, failed = run(card(), d)
    text = reported(res, d)
    check(not failed and "4096 (100.00%)" in text and "0 bytes differ elsewhere" in text, "the same picture is reported as the same")
    check(columns(text)[-2:] == ["0", "0"] and "differently" not in text, "and as drawn everywhere")
    check(len(os.listdir(os.path.join(res, "png"))) == 3, "pictures are written")
    res, _, failed = run(card(at=(.5, .9)), d)
    text = reported(res, d)
    check(not failed and "100.00%" not in text.split("alpha")[0] and "0 bytes differ elsewhere" in text, "a card that samples elsewhere is reported as different")
    scene(vram, vram)
    res, _, failed = run(card(Idle), d)
    text = reported(res, d)
    check(not failed and columns(text)[-2:] == ["4096", "0"], "a card that draws nothing over the finished picture is found out")
    check(not Rig.shown, "the display is left alone")
    res, got, failed = run(card(), d, display="1")
    check(not failed and got["one", "on the screen"]["value"] and Rig.shown == ((0x22C, 8), (0x224, 0)),
          f"--opt display=1 puts the picture on the screen {failed[:1]}")
    print(f"\n{pt.failures} failure(s)")
    return 1 if pt.failures else 0


if __name__ == "__main__":
    sys.exit(main())
