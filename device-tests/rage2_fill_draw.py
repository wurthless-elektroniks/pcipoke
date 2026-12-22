"""mach64 GT-B (RAGE II+DVD, RAGE IIC): a 3D draw queued behind a 2D fill, and why the engine sometimes never starts it.

Replaying a program's pictures (rage2_scenes.py), a RAGE II+DVD got stuck in about one of six, always on the first trapezoid after the two fills that
clear Z and colour: registers as sent, the lead edge stepped, no pixel drawn, busy until an engine reset. With a wait for the engine after every
draw it never did, and a RAGE IIC never did either way.

This sends the Mac OS driver's own sequence (two fills, about 60 register writes, a small shaded trapezoid, and the start of the next one), REPEATS times
for each of VARIANTS, one after the other in turn, and counts how often the engine sticks. A draw that sticks costs 50 ms and an engine reset, and
counts as a pass in the run's summary: the report has the numbers.

Found (run 20261222-121115): only the RAGE II+DVD sticks, and only if registers are written while a fill runs. Waiting after the fills, or no fill: 0 of
60. Waiting only before the trapezoid's start still sticks, so it's the fill that never ends, not the trapezoid that doesn't start.
Log-only; tools/rage2_fill_draw_report.py RUN.
"""
import collections
import importlib.util
import os

from pcipoke.rig import AgentError
from pcipoke.testing import test


def _sibling(name):
    path = os.path.join(os.path.dirname(os.path.abspath(__file__)), name + ".py")
    spec = importlib.util.spec_from_file_location(f"pcipoke_dt_{name}", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


M = _sibling("_mach64")
REPEATS = int(os.environ.get("RAGE2_REPEATS", 60))
SURF, ZBUF, PITCH = 0x100000, 0x240000, 640
SRC_CNTL, SIZES, CNTL = 0x1B4, (0x190, 0x194, 0x1A8, 0x1AC), 0x1FC
SHADE = 0x0A2902C3                      # the driver's SCALE_3D_CNTL for a shaded draw at 32 bpp
TIMEOUT_US = 50_000


def setup(t):
    """Engine reset only (no VRAM access): also what the runner reruns after a hang."""
    init = t.boot.get(t.device.name, {}).get("gu_init") if t.device else None
    if init and init["ok"]:
        M.Card(t).engine_reset()


def fill(offset, code, width, height, colour):
    return [(0x100, M.off_pitch(offset, PITCH)), (SRC_CNTL, 0), (0x2A8, M.lr(0, width - 1)), (0x2B4, M.tb(0, height - 1)), (0x2C4, colour), (0x2D4, 0x70003),
            (0x2D8, 0x100), (0x2D0, code * 0x010101), (0x308, 0), (0x330, 3), (0x10C, 0), (0x118, width << 16 | height)]


def state(width, height):
    return [(0x2D0, 0x60060206), *((r, 1) for r in SIZES), (0x2C0, 0), (0x180, 0x14000000), (0x100, M.off_pitch(SURF, PITCH)), (0x2A8, M.lr(0, width - 1)),
            (0x2B4, M.tb(0, height - 1)), (0x2C4, 0xFFFFFFFF), (0x2C8, 0xFFFFFFFF), (0x2D4, 0x70003), (0x2D8, 0x503), (0x300, 0), (0x304, 0), (0x308, 0),
            (CNTL, SHADE), (0x370, 0), (0x1C0, 0), (CNTL, SHADE), (0x148, M.off_pitch(ZBUF, PITCH)), (0x14C, 0x111), (SRC_CNTL, 0x1024), (0x2D0, 0x60060206),
            (CNTL, SHADE), (0x14C, 0x111), (CNTL, SHADE)]


TRAPEZOID = [(0x194, 0), (0x124, 0xFFFFFFFC), (0x128, 0x14), (0x12C, 0xFFFFFFEC), (0x130, 0x8822), (0x134, 0x00CD0045), (0x138, 0xFFFFFFFE), (0x13C, 0x20), (0x140, 0xFFFFFFF4),
             (0x3C0, 0x64730), (0x3C4, 0xFFE5CDFC), (0x3C8, 0x412404), (0x3CC, 0x64730), (0x3D0, 0xFFE5CDFC), (0x3D4, 0x412404), (0x3D8, 0x64730),
             (0x3DC, 0xFFE5CDFC), (0x3E0, 0x412404), (0x3E4, 0xFFFB56D1), (0x3E8, 0x2F666), (0x3EC, 0x0B7E6DB5), (0x120, 0x80CD8001)]
IDLE = "idle"                           # wait for the engine here


def sequence(fills=2, width=364, height=164, wait=None, drop=(), keep_src=False, height_1=False, last_state=False, z=True, again=True, extra=0):
    """wait: "fills", after them; "draw", right before the write that starts the trapezoid; "fifo", for an empty FIFO before the trapezoid's registers.
    drop: registers never written. keep_src: SRC_CNTL stays 0x1024 through the fills. height_1: SRC_HEIGHT1 stays 1. last_state: SRC_CNTL and the
    source sizes once more before the trapezoid. extra: more writes between the fills and the draw, so that it comes later."""
    out = (fill(ZBUF, 3, width, height, 0xFFFFFFFF) if fills > 1 else []) + (fill(SURF, 6, width, height, 0xFFFFFFFF) if fills else [])
    if keep_src:
        out = [(r, 0x1024 if r == SRC_CNTL else v) for r, v in out]
    if wait == "fills":
        out.append(IDLE)
    out += state(width, height) + [(CNTL, SHADE)] * extra
    if last_state:
        out += [(SRC_CNTL, 0x1024)] + [(r, 1) for r in SIZES]
    trapezoid = [w for w in TRAPEZOID if not (height_1 and w[0] == 0x194)]
    out += trapezoid[:-1] + ([IDLE] if wait == "draw" else []) + trapezoid[-1:] + (trapezoid if again else [])
    if not z:
        out = [w if w == IDLE or w[0] != 0x14C else (0x14C, 0) for w in out]
    return [w for w in out if w == IDLE or w[0] not in drop]


VARIANTS = {
    "as the driver": sequence(),
    "idle after the fills": sequence(wait="fills"),
    "idle before the start": sequence(wait="draw"),
    "one fill": sequence(fills=1),
    "no fill": sequence(fills=0),
    "fills of 8 rows": sequence(height=8),
    "fills of 40 rows": sequence(height=40),
    "fills of 100 rows": sequence(height=100),
    "fills of 300 rows": sequence(height=300),
    "fills of 640 x 480": sequence(width=640, height=480),
    "50 writes later": sequence(extra=50),
    "200 writes later": sequence(extra=200),
    "SRC_CNTL kept": sequence(keep_src=True),
    "SRC_HEIGHT1 1": sequence(height_1=True),
    "source set again": sequence(last_state=True),
    "source sizes only": sequence(drop=(SRC_CNTL,)),
    "no Z": sequence(z=False),
    "nothing after it": sequence(again=False),
}
SEEN = (M.FIFO_STAT, M.GUI_STAT, 0x104, 0x108, 0x120, 0x124, SRC_CNTL, *SIZES, CNTL, 0x3C8, 0x3EC)


def _once(card, writes):
    """None if everything was drawn, else the registers of the engine that wasn't idle after 50 ms."""
    try:
        with card.rig.batch() as b:
            w = M.Writer(b, card.regs)
            for item in writes:
                if item == IDLE:
                    w.drain(TIMEOUT_US)
                else:
                    if w.pending >= M.FIFO_GROUP:
                        w.b.poll(w.regs + M.FIFO_STAT, 0xFF00, 0, TIMEOUT_US)
                        w.pending = 0
                    w.reg(*item)
            w.drain(TIMEOUT_US)
        return None
    except AgentError as e:
        if e.name != "TIMEOUT":
            raise
        return {f"{reg:03X}": card.r(reg) for reg in SEEN}


@test(requires=M.RAGE2)
def rage2_fill_draw(t):
    card = M.Card(t)
    stuck, where = collections.Counter(), {}
    for _ in range(REPEATS):
        for name, writes in VARIANTS.items():
            card.engine_reset()
            with card.rig.batch() as b:
                w = M.Writer(b, card.regs)
                M.base_state(w)
                w.regs_(((SRC_CNTL, 0), (0x190, 0x16C), (0x194, 0), (0x1A8, 1), (0x1AC, 1), (CNTL, 0), (0x14C, 0)))      # as the last picture's copy leaves them
                w.drain()
            got = _once(card, writes)
            if got is None:
                continue
            stuck[name] += 1
            key = " ".join(f"{k}={v:x}" for k, v in got.items())
            where.setdefault(name, collections.Counter())[key] += 1
            card.engine_reset()
            card.rig.poll(card.regs + M.GUI_STAT, M.GUI_ACTIVE, 0, M.IDLE_WAIT_US)     # a hang if even that doesn't clear it
    t.result("stuck", {name: stuck[name] for name in VARIANTS}, repeats=REPEATS)
    t.result("registers", {name: dict(c.most_common(3)) for name, c in where.items()})
