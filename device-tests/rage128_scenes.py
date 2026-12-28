"""Rage 128 GL: whole 3D pictures that real software drew in MAME, drawn again by the card.

MAME's rage128 device records one picture at a time ("3D capture" in its machine configuration): VRAM and
the registers before it, everything that draws, and VRAM after it. Put the files in results/scenes, or the
directory in RAGE128_SCENES, named after what they show:

    results/scenes/NAME.r128cap

One case for each. The card gets the VRAM from before, the registers and then the same packets, vertices inline,
in PIO mode 1, whose FIFO is the deepest. The whole of VRAM is saved afterwards; tools/rage128_scenes_report.py RUN
compares it with MAME's. Every picture is drawn twice, the second time over 3D surfaces with every pixel inverted: a
program often draws the same picture again, and one that never got drawn would then look right.

Checked is only that the card got through it: "in step" as in rage128_cce_2d.py, whose rules apply here too.

Left out, since nothing depends on them here: waits for the raster, the display, bus mastering and interrupts.
CPU writes to VRAM happen where they did, with the engine idle and its pixel cache flushed. MAME's tile layout isn't the
card's, so tiled surfaces are converted on the way in; the report does it on the way back. Not handled yet, and skipped
with a reason: textures in system memory.

--opt scenes=chess,unreal_nyleve plays only those whose names start with one of these. With --opt display=1 the card shows what it draws on its VGA connector: the top left 640x480 pixels, at 60 Hz. The set-up in
_boot.py already leaves that mode running, only blanked and at 8 bpp. A picture stays up while VRAM is read back.
Not for timing, since the display takes some of the memory's bandwidth.

The files hold the programs' textures, so they aren't part of this repository.
"""
import importlib.util
import os
import sys
import zlib

from pcipoke import AgentError
from pcipoke.testing import test

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(os.path.dirname(HERE), "tools"))
import rage128_capture as cap  # noqa: E402


def _sibling(name):
    path = os.path.join(HERE, name + ".py")
    spec = importlib.util.spec_from_file_location(f"pcipoke_dt_{name}", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


C = _sibling("_rage128_cce")
R = C.R
REGISTER_NAMES = R.REGISTER_NAMES       # for tools/compare.py
RAGE128_GL = C.RAGE128_GL
SCENES = os.environ.get("RAGE128_SCENES") or os.path.join(os.path.dirname(HERE), "results", "scenes")
NAMES = sorted(f[:-8] for f in os.listdir(SCENES) if f.endswith(".r128cap")) if os.path.isdir(SCENES) else []

MODE = 1
CHUNK = 96                              # dwords sent for each wait for an empty FIFO: half of it
BATCH = 24_000                          # dwords in one round trip
BLOCK = 0x10000                         # VRAM is compared and written in pieces of this
WAIT_US = 2_000_000
CANARY = C.SCRATCH[0]
WAIT_UNTIL, PALETTE_INDEX, PALETTE_DATA = 0x1720, 0x1968, 0x196C
AUX = list(range(0x1660, 0x1694, 4))
CRTC_GEN_CNTL, CRTC_EXT_CNTL, CRTC_H_SYNC_STRT_WID = 0x0050, 0x0054, 0x0204
CRTC_OFFSET, CRTC_OFFSET_CNTL, CRTC_PITCH = 0x0224, 0x0228, 0x022C
GEN_PALETTE_INDEX, GEN_PALETTE_DATA, DDA_CONFIG, DDA_ON_OFF = 0x00B0, 0x00B4, 0x02E0, 0x02E4
DISPLAY_OFF, CRT_ON = 7 << 8, 1 << 15   # CRTC_EXT_CNTL: display, vertical and horizontal sync disabled; the analogue output
SCANOUT = {3: (3, 9, 0x010701FC, 0x03E03790), 4: (4, 9, 0x010701FC, 0x03E03790), 6: (6, 5, 0x010601FC, 0x05C03790)}
held = {}                               # "vram": what the card's held when a case last read it
BRUSH = [R.BRUSH_DATA0 + 4 * i for i in range(64)]


def setup(t):
    """Nothing: every case starts from stop()."""


# ------------------------------------------------------------ from a capture to packets

def wanted(reg):
    """Registers that matter for drawing: the GUI engine's, without the waits, and the vertex walker's set-up."""
    return reg == cap.FPU or 0x1400 <= reg < 0x2000 and reg != WAIT_UNTIL


def writes(pairs):
    """Type 0 packets, neighbouring registers in one."""
    out, start, values = [], None, []
    for reg, value in pairs:
        if values and reg == start + 4 * len(values) and len(values) < 64:
            values.append(value)
            continue
        if values:
            out += C.type0(start, values)
        start, values = reg, [value]
    return out + (C.type0(start, values) if values else [])


def first_state(c):
    """The registers from before the picture, as packets: the 3D ones first, since some of them load 2D ones."""
    g = {4 * i: v for i, v in enumerate(c.blocks[cap.REGS])}
    dst_tiled, src_tiled = c.blocks[cap.MISC][:2]
    three = [cap.GMC_C, cap.MISC_3D, cap.SCALE, cap.MISC_3D, 0x1800, 0x1804] + list(range(cap.Z_OFFSET, 0x1CE8, 4)) + list(range(cap.SEC_CNTL, 0x1D48, 4))
    three += [cap.DST_C, 0x1C88, 0x1C8C, cap.SOLID, cap.WINDOW, cap.FPU, cap.SETUP]
    two = [R.DEFAULT_OFFSET, R.DEFAULT_PITCH, R.DEFAULT_SC_BOTTOM_RIGHT, R.DP_GUI_MASTER_CNTL, R.SC_LEFT, R.SC_TOP, R.SC_RIGHT, R.SC_BOTTOM,
           R.SRC_SC_RIGHT, R.SRC_SC_BOTTOM, R.DST_OFFSET, R.SRC_OFFSET, R.CLR_CMP_CNTL, R.CLR_CMP_CLR_SRC, R.CLR_CMP_CLR_DST, R.CLR_CMP_MASK,
           R.DP_BRUSH_BKGD_CLR, R.DP_BRUSH_FRGD_CLR, R.DP_SRC_FRGD_CLR, R.DP_SRC_BKGD_CLR, R.BRUSH_SCALE, R.BRUSH_Y_X, R.DP_DATATYPE, R.DP_MIX,
           R.DP_CNTL, R.DP_WRITE_MASK] + AUX + BRUSH
    pairs = [(r, g[r] | (cap.FN_ON if r == cap.MISC_3D and not i else 0)) for i, r in ((three[:k].count(r), r) for k, r in enumerate(three))]
    pairs += [(r, g[r]) for r in two] + [(R.DST_PITCH, g[R.DST_PITCH] | dst_tiled << 16), (R.SRC_PITCH, g[R.SRC_PITCH] | src_tiled << 16)]
    return (writes(pairs) + C.type0(PALETTE_INDEX, [0]) + C.type0(PALETTE_DATA, c.blocks[cap.PALETTE], one_reg=True)
            + writes([(PALETTE_INDEX, g[PALETTE_INDEX]), (cap.MISC_3D, g[cap.MISC_3D])]))


def draw_packets(payload):
    """3D_RNDR_GEN_PRIM packets, as many as a packet's length asks for."""
    fmt, cntl, data = payload[0], payload[1], payload[2:]
    n, count, prim = 3 + sum(k for i, k in enumerate(cap.SIZES) if fmt >> i & 1), cntl >> 16, cntl & 15
    if len(payload) <= 0x3FFF:
        return C.type3(0x25, payload)
    per = {1: 1, 2: 2, 4: 3, 7: 3}.get(prim)
    if not per:
        raise ValueError(f"a {cap.PRIMS.get(prim, prim)} of {count} vertices is too long for a packet")
    step, out = 0x3FF0 // n // per * per, []
    for at in range(0, count, step):
        k = min(step, count - at)
        out += C.type3(0x25, [fmt, k << 16 | cntl & 0xFFFF] + data[at * n:(at + k) * n])
    return out


def steps(c, swaps):
    """[("send", dwords) or ("vram", [(address, bytes)])] in order. swaps: tile_swaps(c)."""
    out = [("send", first_state(c))]
    pairs = []

    def tail(kind):
        if out[-1][0] != kind:
            out.append((kind, []))
        return out[-1][1]

    def flush():
        if pairs:
            tail("send").extend(writes(pairs))
            pairs.clear()

    for r in c.records:
        if r[0] == cap.CREG:
            if wanted(r[1]):
                pairs.append(r[1:3])
        elif r[0] == cap.REG:
            if wanted(r[1]):
                if r[2] != 0xFFFFFFFF:
                    raise ValueError(f"a partial write to register {r[1]:#x}")
                pairs.append((r[1], r[3]))
        elif r[0] == cap.VRAM:
            flush()
            runs = tail("vram")
            address, mask, value = r[1:]
            address = swaps.get(address >> 10, address >> 10) << 10 | address & 1023
            data = value.to_bytes(4, "little")
            lanes = [i for i in range(4) if mask >> 8 * i & 0xFF == 0xFF]
            if len(lanes) != bin(mask).count("1") / 8 or lanes != list(range(lanes[0], lanes[-1] + 1)):
                raise ValueError(f"a write to VRAM with mask {mask:#x}")
            address, data = address + lanes[0], data[lanes[0]:lanes[-1] + 1]
            if runs and runs[-1][0] + len(runs[-1][1]) == address:
                runs[-1][1].extend(data)
            else:
                runs.append((address, bytearray(data)))
        elif r[0] in (cap.PACKET, cap.DRAW):
            flush()
            if r[0] == cap.DRAW:
                tail("send").extend(draw_packets(r[2]))
            elif r[1] >> 8 & 0x7F != 0x10:
                tail("send").extend([r[1]] + r[2])
    flush()
    return out


def not_handled(c):
    """Why a capture can't be drawn yet, or None."""
    if any(r[0] == cap.TEXTURE for r in c.records):
        return "it has textures in system memory"
    try:
        cap.tile_swaps(c)
    except ValueError as e:
        return f"it has {e}"
    return None


# ------------------------------------------------------------ the card

def write_runs(b, card, runs):
    """Queue writes to VRAM: whole dwords as blocks, the odd bytes around them singly."""
    for address, data in runs:
        head = min(-address & 3, len(data))
        body = (len(data) - head) & ~3
        for i in list(range(head)) + list(range(head + body, len(data))):
            b.write8(card.vram + address + i, data[i])
        if body:
            b.write_block(card.vram + address + head, bytes(data[head:head + body]), 4)


def show(card, surface):
    """Put a colour surface on the screen. SCANOUT: the CRTC's code for a pixel format, how many pixels later than its nominal
    place the horizontal sync has to be (X.Org's r128 driver; the firmware leaves 8 bpp's 18, which shifts the picture to the
    left), and how the display's FIFO is to be refilled, worked out as Linux's aty128fb does it, with the clocks and latency
    the firmware's own 8 bpp values imply."""
    offset, pitch, code, tiled = surface
    if tiled or code not in SCANOUT:
        return False
    width, late, config, on_off = SCANOUT[code]
    with card.rig.batch() as b:
        ext, gen = b.read32(card.regs + CRTC_EXT_CNTL), b.read32(card.regs + CRTC_GEN_CNTL)
    with card.rig.batch() as b:
        for reg, value in [(CRTC_EXT_CNTL, ext.value | 1 << 10), (DDA_CONFIG, config), (DDA_ON_OFF, on_off), (CRTC_H_SYNC_STRT_WID, 0x008C0000 | 656 - 8 + late), (CRTC_GEN_CNTL, gen.value & ~0x701 | width << 8),
                           (CRTC_PITCH, pitch // 8), (CRTC_OFFSET_CNTL, 0), (CRTC_OFFSET, offset), (GEN_PALETTE_INDEX, 0)]:
            b.write32(card.regs + reg, value)
        for i in range(256):
            b.write32(card.regs + GEN_PALETTE_DATA, i * 0x010101)
        b.write32(card.regs + CRTC_EXT_CNTL, ext.value & ~DISPLAY_OFF | CRT_ON)
    return True


def fill(t, card, data):
    """Get VRAM to hold data. Pieces it is known to hold, from the last read of all of it, are left alone."""
    known = held.get("vram", b"")
    held.clear()
    for at in range(0, len(data), BLOCK):
        piece = data[at:at + BLOCK]
        if piece == known[at:at + BLOCK]:
            continue
        t.rig.write_block(card.vram + at, piece, 4)
        if t.rig.read_block(card.vram + at, len(piece), 4) != piece:
            raise RuntimeError("VRAM doesn't hold what's written to it, before any drawing: ./pcipoke reboot, then rerun")


def play(t, card, before, todo):
    """The picture on the card: (VRAM afterwards, whether every dword was taken as meant)."""
    C.stop(t, card)
    C.write_ucode(card, C.need_image(t))
    card.engine_reset()
    fill(t, card, before)
    with t.rig.batch() as b:
        card.queue_writes(b, card.default_state(6, 64, 0) + [(CANARY, 0)])
        card.wait_idle(b)
    canary = t.rng.getrandbits(32) | 1
    todo = todo + [("send", C.type0(CANARY, [canary]))]
    depth, flush, sent, stuck, status = C.PIO_MODES[MODE], card.r(R.PC_NGUI_CTLSTAT) & ~0xFF | R.PC_FLUSH_ALL, 0, False, None

    def idle(b):
        b.poll(card.regs + C.PM4_STAT, C.PM4_BUSY_BITS | 1 << 17 | 0xFFF, depth, WAIT_US)
        card.wait_idle(b, WAIT_US)

    C.start(card, MODE)
    try:
        try:
            for kind, what in todo:
                if kind == "vram":
                    with t.rig.batch() as b:
                        b.delay(100)
                        idle(b)
                        b.write32(card.regs + R.PC_NGUI_CTLSTAT, flush)
                        b.poll(card.regs + R.PC_NGUI_CTLSTAT, R.PC_BUSY, 0, 100_000)
                        write_runs(b, card, what)
                    continue
                for first in range(0, len(what), BATCH):
                    part = what[first:first + BATCH]
                    with t.rig.batch() as b:
                        for at in range(0, len(part), CHUNK):
                            b.poll(card.regs + C.PM4_STAT, 0xFFF, depth, WAIT_US)
                            for value in part[at:at + CHUNK]:
                                b.write32(card.regs + C.FIFO_WINDOW + 4 * (sent & 1), value & 0xFFFFFFFF)
                                sent += 1
            with t.rig.batch() as b:
                b.delay(100)
                idle(b)
        except AgentError as e:
            if e.name != "TIMEOUT":
                raise
            stuck = True
        if stuck:
            status = C.status(card)
        in_step = card.r(CANARY) == canary
    finally:
        C.stop(t, card)
    card.finish()
    t.result("in step", in_step, stuck=stuck, status=status, dwords=sent)
    after = t.rig.read_block(card.vram, len(before), 4)
    if in_step and not stuck:
        held["vram"] = after
    return after, in_step and not stuck


@test(requires=RAGE128_GL, cases=NAMES or ["none"], reboot="test", seed=1)
def r128_scenes(t, case):
    if not NAMES:
        t.skip(f"no captures in {SCENES}")
    only = t.option("scenes")
    if only and not case.startswith(tuple(only.split(","))):
        t.skip("not asked for")
    C.need_image(t)
    card = R.card_for(t)
    c = cap.Capture(os.path.join(SCENES, case + ".r128cap"))
    if c.vram_size > card.vram_size:
        t.skip(f"it comes from a card with {c.vram_size >> 20} MB")
    why = not_handled(c)
    if why:
        t.skip(why)
    swaps = cap.tile_swaps(c)
    todo = steps(c, swaps)
    t.result("scene", {"draws": c.draw_count, "dwords": sum(len(w) for k, w in todo if k == "send"),
                       "writes to VRAM": sum(len(d) for k, w in todo if k == "vram" for _, d in w), "tiles swapped": len(swaps)})
    if t.option("display") == "1":
        t.result("on the screen", show(card, next(s for _, s, z, _, _ in cap.surfaces(c) if not z)))
    for name, before in (("vram.zlib", c.images[0]), ("vram-again.zlib", cap.inverted(c))):
        after, ok = play(t, card, cap.swap_tiles(before, swaps), todo)
        t.save(name, zlib.compress(after, 3))
        t.check(f"in step, {name}", True, ok)
        if not ok:
            return
