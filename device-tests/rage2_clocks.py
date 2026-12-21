"""mach64 GT-B (RAGE II+DVD, RAGE IIC): how fast the clocks run. For comparing times between cards.

The two cards' BIOSes set the clocks up differently. By the PLL registers the RAGE II+DVD runs engine and memory
from one clock, 66.8 MHz; the RAGE IIC PCI runs the memory at 83.1 MHz and the engine from its second PLL (SCLK,
PLL 0x15 and 0x17) at 74.8 MHz. Those figures rest on the crystal being 14.318 MHz and on the dividers meaning
what the later register guides say. These tests measure instead:

  rage2_clock_regs     all 32 PLL registers (read only)
  rage2_clock_crystal  the PLLs' reference. The CRTC runs a 640 x 480 mode (800 x 525 clocks a frame) from the
                       BIOS's VCLK 0 without fetching any pixels, and frames are counted over 10 s
  rage2_clock_walk     the engine: trapezoids of 8,191 pixels a row, all outside the scissor, so memory isn't
                       touched. 8,000, 16,000 and 32,000 rows, three times each; the slope leaves out the set-up

Everything is timed by the client's clock across the network, over seconds, so a reply that is half a
millisecond late doesn't matter. Log-only; tools/rage2_clocks_report.py RUN.
"""
import importlib.util
import os
import time

from pcipoke import AgentError
from pcipoke.testing import test


def _sibling(name):
    path = os.path.join(os.path.dirname(os.path.abspath(__file__)), name + ".py")
    spec = importlib.util.spec_from_file_location(f"pcipoke_dt_{name}", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


M = _sibling("_mach64")
lr, tb, yx = M.lr, M.tb, M.yx

CLOCK_CNTL = M.CLOCK_CNTL
CRTC = (("CRTC_H_TOTAL_DISP", 0x00, 0x004F0063), ("CRTC_H_SYNC_STRT_WID", 0x04, 0x002C0052),
        ("CRTC_V_TOTAL_DISP", 0x08, 0x01DF020C), ("CRTC_V_SYNC_STRT_WID", 0x0C, 0x002201EA))
FRAME_CLOCKS = 800 * 525
CRTC_INT_CNTL, CRTC_GEN_CNTL = 0x18, 0x1C
CRTC_VBLANK = 1
GEN_OFF = 0x04000200                # 8 bpp, no display requests, CRTC held
GEN_ON = 0x07000200                 # the same with CRTC_EXT_DISP_EN and CRTC_EN
WAITS = (0.1, 0.5, 2.0, 10.0)       # seconds after the first frame; each tells how many frames the next has
ROWS, REPEATS = (8000, 16000, 32000), 3
WALK_TIMEOUT_US = 8_000_000         # the client gives up on a reply after 10 s

now, sleep = time.monotonic, time.sleep         # the mock check replaces these


def setup(t):
    """Engine reset only (no VRAM access): also what the runner reruns after a hang."""
    init = t.boot.get(t.device.name, {}).get("gu_init") if t.device else None
    if init and init["ok"]:
        M.Card(t).engine_reset()


@test(requires=M.RAGE2)
def rage2_clock_regs(t):
    M.Card(t)
    t.result("pll", M.plls(t))
    t.result("CLOCK_CNTL byte 0", t.rig.io_read(t.device.bar(1).start + CLOCK_CNTL, 1))


@test(requires=M.RAGE2)
def rage2_clock_crystal(t):
    card = M.Card(t)
    card.engine_reset()
    io = t.device.bar(1).start
    regs = [off for _, off, _ in CRTC] + [CRTC_GEN_CNTL]
    before = {off: card.r(off) for off in regs}
    select = t.rig.io_read(io + CLOCK_CNTL, 1)
    t.result("before", {f"{off:#04x}": v for off, v in before.items()}, clock_cntl=select)

    def frame():
        """The client's time at the start of the next vertical blank."""
        with t.rig.batch() as b:
            b.poll(card.regs + CRTC_INT_CNTL, CRTC_VBLANK, 0, 200_000)
            b.poll(card.regs + CRTC_INT_CNTL, CRTC_VBLANK, CRTC_VBLANK, 200_000)
        return now()

    try:
        t.rig.io_write(io + CLOCK_CNTL, select & ~3, 1)
        with t.rig.batch() as b:
            b.write(card.regs + CRTC_GEN_CNTL, GEN_OFF)
            for _, off, value in CRTC:
                b.write(card.regs + off, value)
            b.write(card.regs + CRTC_GEN_CNTL, GEN_ON)
        t.result("pll", M.plls(t))
        try:
            for _ in range(3):
                frame()
            start, times = frame(), []
            for wait in WAITS:
                sleep(max(0, start + wait - now()))
                times.append(frame() - start)
            t.result("frames", times, frame_clocks=FRAME_CLOCKS)
        except AgentError as e:
            if e.name != "TIMEOUT":
                raise
            t.result("no frames", {"CRTC_INT_CNTL": card.r(CRTC_INT_CNTL), "CRTC_GEN_CNTL": card.r(CRTC_GEN_CNTL),
                                   "CRTC_VLINE_CRNT_VLINE": card.r(0x10)})
    finally:
        t.rig.io_write(io + CLOCK_CNTL, select, 1)
        with t.rig.batch() as b:
            for off in regs:
                b.write(card.regs + off, before[off])


@test(requires=M.RAGE2)
def rage2_clock_walk(t):
    """Each row is crossed by one (lead 41, trail 40) and runs once round the 13-bit X range."""
    card = M.Card(t)
    card.engine_reset()
    t.result("pll", M.plls(t))
    times = []
    for _ in range(REPEATS):
        for rows in ROWS:
            def start(w):
                M.base_state(w)
                M.trap_state(w, 0x200000, 64, lr(0, 63), tb(0, 47))
                w.drain()
                M.trapezoid(w, 41, 100, 40, rows)

            _, stuck = card.run(start)
            if stuck is not None:
                t.result("stuck", stuck)
                return
            t0 = now()
            stuck = card.settle(WALK_TIMEOUT_US)
            took = now() - t0
            if stuck is not None:
                t.result("stuck", stuck)
                return
            times.append([rows, took])
    t.result("walk", times, row_pixels=8191)
