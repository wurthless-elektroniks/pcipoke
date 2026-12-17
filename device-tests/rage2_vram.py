"""mach64 GT-B (RAGE II+DVD, RAGE IIC): VRAM through the host aperture and through the 2D engine, with
HW_DEBUG as _boot.py left it and as the macrun streams write it.

Why: the macrun streams start with a plain write of HW_DEBUG = 0x0000000B (the Mac OS 3D extension
does HW_DEBUG |= 0xB; macrun's fake chip read 0). On a PC RAGE IIC with SDRAM the bring-up only passes
its VRAM test with HW_DEBUG bit 18 set (byte 2 = 0x6; with 0x2 the high dwords of each 64-bit word
fail), and after that plain write the engine's surfaces came back with the low 32 bits of every 64-bit
word right and the high 32 bits a constant. This measures that directly, on whichever card is fitted.

Two cases: "boot" (HW_DEBUG as _boot.py left it) and "stream" (the whole dword 0x0000000B, as the
streams hold it; rage2_macrun.py now ORs it in, as the driver does). Each case:

  host     distinct dwords written through the aperture over 64 KB at 1 MB, read back
  fill32   a 2D solid fill of 256 x 64 at 32 bpp (0x12345678) at 2 MB, over a cleared 1 KB-wide area
  fill16   a 2D solid fill of 256 x 64 at 16 bpp ARGB1555 (0x5A5A) at 2.5 MB, the same way

and logs, for each, the dwords (or 16-bit pixels) that read back wrong, split by their place in the
64-bit word (low / high dword; pixel 0-3), with the first few wrong values. HW_DEBUG goes back to the
boot value after every case. Log-only (t.result): a case fails only if it can't run.
"""
import importlib.util
import os
import struct

from pcipoke.testing import test


def _sibling(name):
    path = os.path.join(os.path.dirname(os.path.abspath(__file__)), name + ".py")
    spec = importlib.util.spec_from_file_location(f"pcipoke_dt_{name}", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


M = _sibling("_mach64")
lr, tb = M.lr, M.tb

HW_DEBUG = 0x07C
STREAM_HW_DEBUG = 0x0000000B
SETTINGS = ["boot", "stream"]
HOST_AT, HOST_BYTES = 1 << 20, 64 << 10
FILL32_AT, FILL16_AT = 2 << 20, (2 << 20) + (512 << 10)
FILL_W, FILL_H = 256, 64
COLOUR32, COLOUR16 = 0x12345678, 0x5A5A


def setup(t):
    """Engine reset only (no VRAM access): also what the runner reruns after a hang."""
    if M.ready(t):
        M.Card(t).engine_reset()


def _pattern(i):
    return (i * 0x9E3779B1 + 0x5A17C3E5) & 0xFFFFFFFF


def _hw_debug_value(boot, setting):
    return boot if setting == "boot" else STREAM_HW_DEBUG


def _log_dwords(t, what, data, expect):
    """Wrong dwords by place in the 64-bit word (expect: index -> wanted value)."""
    words = struct.unpack(f"<{len(data) // 4}I", data)
    bad = {"low": 0, "high": 0}
    first = []
    for i, v in enumerate(words):
        want = expect(i)
        if v != want:
            bad["high" if i & 1 else "low"] += 1
            if len(first) < 8:
                first.append(f"{4 * i:#x}: {v:#010x} (wanted {want:#010x})")
    t.result(what, {"dwords": len(words), "wrong_low": bad["low"], "wrong_high": bad["high"]}, first=first)


def _log_pixels16(t, what, data, pitch_px, want):
    """Wrong 16-bit pixels of the fill by place in the 64-bit word (pixel 0-3)."""
    px = struct.unpack(f"<{len(data) // 2}H", data)
    bad = [0, 0, 0, 0]
    first = []
    for y in range(FILL_H):
        for x in range(FILL_W):
            v = px[y * pitch_px + x]
            if v != want:
                bad[x & 3] += 1
                if len(first) < 8:
                    first.append(f"({x},{y}): {v:#06x}")
    t.result(what, {"pixels": FILL_W * FILL_H, "wrong_by_place": bad}, first=first)


@test(requires=M.RAGE2, cases=SETTINGS)
def rage2_vram(t, case):
    card = M.Card(t)
    rig, ap, regs = t.rig, card.ap, card.regs
    boot = M.ready(t).get("regs", {}).get("HW_DEBUG")      # as _boot.py left it, whatever ran since
    if boot is None:
        boot = rig.read32(regs + HW_DEBUG)
    value = _hw_debug_value(boot, case)
    t.result("HW_DEBUG", value, boot=boot)
    rig.write32(regs + HW_DEBUG, value)
    try:
        t.result("HW_DEBUG read back", rig.read32(regs + HW_DEBUG))

        # host: distinct dwords through the aperture
        n = HOST_BYTES // 4
        rig.write_block(ap + HOST_AT, struct.pack(f"<{n}I", *(_pattern(i) for i in range(n))), 4)
        _log_dwords(t, "host", rig.read_block(ap + HOST_AT, HOST_BYTES, 4), _pattern)

        # 2D fills over a cleared area (the clear itself is a 32 bpp engine fill, so its result is logged)
        card.engine_reset()
        _, stuck = card.run(lambda w: (M.base_state(w), M.clear(w, FILL32_AT, 1 << 20), w.drain()))
        if stuck is not None:
            t.result("clear", "engine stuck", gui_stat=stuck)
            return
        _log_dwords(t, "clear (engine fill to 0, 32 bpp)", rig.read_block(ap + FILL32_AT, 64 << 10, 4), lambda i: 0)

        pitch32 = 256
        _, stuck = card.run(lambda w: (M.fill(w, FILL32_AT, pitch32, M.PIX_2D_32, lr(0, pitch32 - 1),
                                              tb(0, FILL_H - 1), 0, 0, FILL_W, FILL_H, COLOUR32), w.drain()))
        if stuck is not None:
            t.result("fill32", "engine stuck", gui_stat=stuck)
        else:
            _log_dwords(t, "fill32", rig.read_block(ap + FILL32_AT, pitch32 * 4 * FILL_H, 4),
                        lambda i: COLOUR32)

        pitch16 = 512
        _, stuck = card.run(lambda w: (M.fill(w, FILL16_AT, pitch16, M.PIX_2D_16, lr(0, pitch16 - 1),
                                              tb(0, FILL_H - 1), 0, 0, FILL_W, FILL_H, COLOUR16), w.drain()))
        if stuck is not None:
            t.result("fill16", "engine stuck", gui_stat=stuck)
        else:
            _log_pixels16(t, "fill16", rig.read_block(ap + FILL16_AT, pitch16 * 2 * FILL_H, 4), pitch16, COLOUR16)
    finally:
        rig.write32(regs + HW_DEBUG, boot)
