"""mach64 GT-B (RAGE II+DVD, RAGE IIC): whole pictures that real software drew in MAME, drawn again by the cards.

MAME's atirage device records what a program sends to the card ("3D capture" in its machine configuration); tools/atirage_capture.py
turns one picture of a capture into a scene file:

    tools/atirage_capture.py scene CAPTURE.r2cap results/scenes/NAME.scene

One case for every *.scene file in results/scenes (or the directory in RAGE2_SCENES). Each puts the scene's textures and registers on
the card, sends the writes the driver sent, and reads the colour and Z surfaces back. Log-only; tools/rage2_scenes_report.py RUN compares
them with MAME's and writes pictures. The scene files hold the programs' textures, so they aren't part of this repository.

  rage2_scenes       the pictures
  rage2_scenes_find  which draw the engine gets stuck on, if it does. NAME/free sends the scene without any wait and, when it sticks, logs the
                     engine's registers at once and 2 s later. NAME/steps waits for the engine after every draw, so that the one that sticks is
                     known, and then draws that one again as it was and with one thing changed at a time (VARIANTS); --find in the report
"""
import base64
import gzip
import importlib.util
import json
import os
import struct
import zlib

from pcipoke.rig import AgentError
from pcipoke.testing import test


def _sibling(name):
    path = os.path.join(os.path.dirname(os.path.abspath(__file__)), name + ".py")
    spec = importlib.util.spec_from_file_location(f"pcipoke_dt_{name}", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


M = _sibling("_mach64")
SCENES = os.environ.get("RAGE2_SCENES") or os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "results", "scenes")
NAMES = sorted(f[:-6] for f in os.listdir(SCENES) if f.endswith(".scene")) if os.path.isdir(SCENES) else []


def setup(t):
    """Engine reset only (no VRAM access): also what the runner reruns after a hang."""
    init = t.boot.get(t.device.name, {}).get("gu_init") if t.device else None
    if init and init["ok"]:
        M.Card(t).engine_reset()


def _unpacked(text):
    return zlib.decompress(base64.b64decode(text))


@test(requires=M.RAGE2, cases=NAMES or ["none"])
def rage2_scenes(t, case):
    if not NAMES:
        t.skip(f"no scene files in {SCENES}")
    path = os.path.join(SCENES, case + ".scene")
    with gzip.open(path, "rt") as f:
        s = json.load(f)
    t.result("setup", {k: s[k] for k in ("capture", "scene", "records", "draws")} | dict(
        surfaces=[{k: v for k, v in p.items() if k != "mame"} for p in s["surfaces"]]))
    writes = list(struct.iter_unpack("<II", _unpacked(s["writes"])))

    def draw(w):
        w.regs_(s["registers"])
        for reg, value in writes:
            w.reg(reg, value)
            if reg == FILL:
                # as the driver does: a RAGE II+DVD can get stuck if 3D's registers arrive during a 2D fill (rage2_fill_draw.py)
                w.drain()
    M.recorded(M.Card(t), [(at, _unpacked(data)) for at, data in s["uploads"]], draw, [(p["offset"], p["length"]) for p in s["surfaces"]])
    # the scene's own picture, so that a run can be read without the scene file
    t.save("mame.zlib", zlib.compress(b"".join(_unpacked(p["mame"]) for p in s["surfaces"]), 6))


# ---------------------------------------------------------------- where it sticks

FILL, DRAW = 0x118, 0x120
# read while the engine is stuck: what it's doing, and the registers of the draw
SNAPSHOT = [M.FIFO_STAT, M.GUI_STAT, 0x100, 0x104, 0x108, 0x110, 0x114, 0x120, 0x124, 0x128, 0x12C, 0x130, 0x138, 0x13C, 0x140, 0x148, 0x14C, 0x180,
            0x190, 0x194, 0x1A8, 0x1AC, 0x1B4, *range(0x1C0, 0x1EC, 4), 0x1FC, 0x2A0, 0x2A4, 0x2AC, 0x2B0, 0x2C4, 0x2C8, 0x2D0, 0x2D4, 0x2D8,
            0x300, 0x304, 0x308, *range(0x340, 0x374, 4), *range(0x3C0, 0x3FC, 4)]
CNTL, LENGTH = 0x1FC, DRAW
# {name: ((register, keep these bits, set these), ...)}
VARIANTS = {
    "same": (), "same_2": (), "same_3": (),
    "no_blend_or_fog": ((CNTL, ~0x1800, 0),),
    "no_dither": ((CNTL, ~0x6, 0),),
    "replace": ((CNTL, ~0xC00000, 0),),
    "blend_fcn_0": ((CNTL, ~0x0C000000, 0),),
    "point_sampled": ((CNTL, ~0x0E000000, 0),),
    "shaded": ((CNTL, ~0xC0, 0xC0),),
    "no_z": ((0x14C, 0, 0),),
    "z_always": ((0x14C, ~0x70, 0x70),),
    "source_height_1": ((0x194, 0, 1),),
    "one_row": ((LENGTH, ~0x7FFF, 1),),
    "flat_texture": tuple((reg, 0, 0) for reg in (*range(0x340, 0x354, 4), *range(0x358, 0x36C, 4))),       # S and T don't move
}
MAX_STUCK = 4


def _attempt(card, build):
    """Run build(w), then wait for idle. None, or what the registers held when a wait ran out."""
    try:
        with card.rig.batch() as b:
            w = M.Writer(b, card.regs)
            build(w)
            w.drain()
        return None
    except AgentError as e:
        if e.name != "TIMEOUT":
            raise
        first = {f"{reg:03X}": card.r(reg) for reg in SNAPSHOT}
        try:
            card.rig.poll(card.regs + M.GUI_STAT, M.GUI_ACTIVE, 0, 2_000_000)
            slow = True
        except AgentError as again:
            if again.name != "TIMEOUT":
                raise
            slow = False
        later = {k: v for k, v in ((f"{reg:03X}", card.r(reg)) for reg in SNAPSHOT) if v != first[k]}
        card._recover(e.detail)
        return dict(registers=first, changed_in_2_s=later, only_slow=slow)


@test(requires=M.RAGE2, cases=[f"{n}/{how}" for n in NAMES for how in ("free", "steps")] or ["none"])
def rage2_scenes_find(t, case):
    if not NAMES:
        t.skip(f"no scene files in {SCENES}")
    name, how = case.split("/")
    with gzip.open(os.path.join(SCENES, name + ".scene"), "rt") as f:
        s = json.load(f)
    writes, card = list(struct.iter_unpack("<II", _unpacked(s["writes"]))), M.Card(t)
    card.engine_reset()

    def before(w):
        M.base_state(w)
        w.drain()
        for p in s["uploads"]:
            w.b.write_block(card.ap + p[0], _unpacked(p[1]), 4)
        w.regs_(s["registers"])
    if _attempt(card, before) is not None:
        t.result("stuck", None, where="before the scene")
        return

    if how == "free":
        got = _attempt(card, lambda w: w.regs_(writes))
        t.result("free", got)
    else:
        now, start, found, kick = dict(s["registers"]), 0, 0, 0
        for i, (reg, value) in enumerate(writes):
            now[reg] = value
            if reg not in (FILL, DRAW) and i + 1 < len(writes):
                continue
            part, start = writes[start:i + 1], i + 1
            got = _attempt(card, lambda w: w.regs_(part))
            if got is not None:
                found += 1
                tried = {}
                for variant, changes in VARIANTS.items():
                    state = dict(now)
                    for r, keep, new in changes:
                        state[r] = state.get(r, 0) & keep & 0xFFFFFFFF | new
                    # everything but the starters, the interpolators while SCALE_3D_FCN isn't 0
                    order = [(CNTL, 0xC0)] + [(r, v) for r, v in state.items() if r not in (FILL, DRAW, CNTL, 0x10C)] + [(CNTL, state[CNTL]), (reg, state[reg])]
                    again = _attempt(card, lambda w: w.regs_(order))
                    tried[variant] = "drawn" if again is None else "slow" if again["only_slow"] else "stuck"
                t.result(f"stuck {found}", got, kick=kick, write=i, state={f"{r:03X}": v for r, v in now.items()}, tried=tried)
                if found == MAX_STUCK:
                    break
                _attempt(card, lambda w: w.regs_([(CNTL, 0xC0)] + [(r, v) for r, v in now.items() if r not in (FILL, DRAW, CNTL, 0x10C)] + [(CNTL, now[CNTL])]))
            kick += 1
        t.result("steps", dict(kicks=kick, stuck=found))
    wrong = {}
    for p in s["surfaces"]:
        data, mame = t.rig.read_block(card.ap + p["offset"], p["length"], 4), _unpacked(p["mame"])
        t.save(f"{p['what']}.zlib", zlib.compress(data, 6))
        n = p["bytes"]
        wrong[p["what"]] = sum(data[k:k + n] != mame[k:k + n] for k in range(0, len(mame), n))
    t.result("pixels that differ from MAME", wrong)
