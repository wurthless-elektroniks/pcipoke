"""RAGE II+DVD: replay the macrun suite's register streams (Mac OS 9 "ATI 3D Accelerator",
RAGE IIC code 0x206) on the real card and log what it draws. Nothing is judged: every case's
results go to results.jsonl (and crops of what was drawn to files/); a case only fails if it
can't run (agent error, a FIFO or idle wait that times out, a lost rig).

Data: device-tests/data/macrun_iic/<group>.jsonl.gz, made by tools/macrun_to_pcipoke.py from
macrun's suite results (see that tool for the changes it makes to the streams:
writes below 0x100 other than HW_DEBUG dropped, VRAM offsets from 3 MB moved down by 2 MB). HW_DEBUG
writes are OR'd into the value _boot.py left, as the driver's read-modify-write does on real hardware.

Tests:
  rage2_engine_fill    canary: one engine solid fill, read back (the engine's first use)
  macrun_<group>       one per macrun group (geom, prims, tex, tags, fog, ...); case ids are
                       the macrun ids without the chip part, e.g. any_000_opaque

Each case:
  1. engine reset (GEN_TEST_CNTL bit 8 off and on), FIFO and host error flags cleared, as the
     Mac OS driver does at 44.17 s in the MAME imacg3 trace
  2. VRAM 0-3 MB cleared to 0 with one engine fill (macrun's fake VRAM started at 0)
  3. the 3D-side registers the streams use set to 0 (macrun's fake chip started at 0), and the
     few the 3D extension inherits from the driver: SRC_CNTL, HOST_CNTL, PAT_CNTL = 0,
     DP_CHAIN_MASK 0x4210 (16 bpp) or 0x8080 (32 bpp), as the driver sets them
  4. the stream, through the aperture's register block, waiting before every 8 writes for
     at least 8 free FIFO entries (FIFO_STAT bits 15:8 clear, as atyfb does); cache-line
     bursts (HOST_DATA0-7) go out as one block write
  5. wait for the engine to go idle (GUI_STAT bit 0), then read back every 640x480 surface the
     case drew into (front buffer, back buffer, Z) and log its CRC, non-zero pixel count,
     bounding box, and a zlib-compressed crop of the bounding box
  6. log FIFO_STAT and GUI_STAT (bit 31 of FIFO_STAT = FIFO overflow: the pacing was wrong)

MACRUN_IDLE_EACH_DRAW=1 waits for the engine to go idle after every DST_BRES_LNTH write (each trapezoid),
so no register write reaches the chip while a draw is running (for telling timing-dependent output from
the rest). MACRUN_DATA=<dir> reads the data from somewhere else. MACRUN_FIFO_WAIT_US sets how long a FIFO wait
may take (default 200 ms): geom edge_cases and edge_cases_tex hold a triangle that takes the card
about 0.8 s to draw, so they time out at the default. Set MACRUN_SURFACES=front to read back only the front buffer (about a third of the
transfer); the default reads all of them.

MACRUN_DAC=read logs the DAC (screen) palette and DAC_CNTL before each case. MACRUN_DAC=RRGGBB also loads every
palette entry with that colour first (8-bit DAC for the load, DAC_CNTL put back), and puts the palette back after
the case. The streams' DAC_CNTL writes are dropped, so a CL8 draw shows one fixed DAC entry (209 on the RAGE II+DVD,
0 on the PCI RAGE IIC), whatever the uninitialised palette holds; this pins it down.

Register names are recalled from atyfb / atiregs.h; the setup values come from the MAME trace.
"""
import array
import gzip
import json
import os
import struct
import zlib

from pcipoke.testing import test

RAGE2 = dict(vendor=0x1002, device=(0x4755, 0x4756))      # RAGE II+DVD, RAGE IIC PCI (as _mach64.RAGE2)
MIN_VRAM = 4 << 20                  # the streams' surfaces and textures sit up to 4 MB
DATA = os.environ.get("MACRUN_DATA") or os.path.join(os.path.dirname(os.path.abspath(__file__)), "data", "macrun_iic")
REGS = 0x7FFC00                     # block 0 in the aperture (BAR0)

GEN_TEST_CNTL, BUS_CNTL = 0x0D0, 0x0A0
DST_OFF_PITCH, DST_Y_X, DST_HEIGHT_WIDTH = 0x100, 0x10C, 0x118
HW_DEBUG = 0x07C
DST_BRES_LNTH = 0x120                # a write with bit 15 set starts a trapezoid
IDLE_EACH_DRAW = os.environ.get("MACRUN_IDLE_EACH_DRAW") == "1"
Z_CNTL, SRC_CNTL, SCALE_3D_CNTL, HOST_DATA0, HOST_CNTL, PAT_CNTL = 0x14C, 0x1B4, 0x1FC, 0x200, 0x240, 0x288
SC_LEFT_RIGHT, SC_TOP_BOTTOM = 0x2A8, 0x2B4
DP_FRGD_CLR, DP_WRITE_MASK, DP_CHAIN_MASK, DP_PIX_WIDTH, DP_MIX, DP_SRC = 0x2C4, 0x2C8, 0x2CC, 0x2D0, 0x2D4, 0x2D8
CLR_CMP_CNTL, FIFO_STAT, GUI_TRAJ_CNTL, GUI_STAT = 0x308, 0x310, 0x330, 0x338
BUS_HOST_ERR_ACK = 0x00800000
GUI_ENGINE_ENABLE = 0x100

# 3D-side registers the RAGE IIC streams write, zeroed before each case. Left out: the
# initiators (DST_HEIGHT_WIDTH 0x118, DST_BRES_LNTH 0x120), HOST_DATA, the scissors and DP
# registers (the clear sets them), TEX_PALETTE 0x37C (a write loads a palette entry).
ZERO_REGS = ([0x124, 0x128, 0x12C, 0x130, 0x134, 0x138, 0x13C, 0x140, 0x148, 0x14C, 0x180, 0x18C, 0x190,
              0x194, 0x1A8, 0x1AC, 0x1B4] + list(range(0x1C0, 0x1E8, 4)) + [0x1FC, 0x300, 0x304, 0x308, 0x330]
             + list(range(0x340, 0x374, 4)) + list(range(0x3C0, 0x3FC, 4)))

CLEAR_BYTES = 3 << 20               # surfaces end below 0x2C3000, textures below that
WIDTH, HEIGHT = 640, 480
BYTES_PER_PIXEL = {2: 1, 3: 2, 4: 2, 5: 3, 6: 4}
FIFO_GROUP = 8
FIFO_WAIT_US = int(os.environ.get("MACRUN_FIFO_WAIT_US", 200_000))     # geom edge_cases needs ~1 s
IDLE_WAIT_US = 2_000_000
DAC_W_INDEX, DAC_DATA, DAC_R_INDEX, DAC_CNTL = 0x0C0, 0x0C1, 0x0C3, 0x0C4
DAC_8BIT, DAC_CL8_INDEX = 0x100, 0x800
DAC_MODE = os.environ.get("MACRUN_DAC", "")


# ------------------------------------------------------------------ helpers

def _card(t):
    init = t.boot.get(t.device.name, {}).get("gu_init")
    if not init or not init["ok"]:
        t.skip("_boot.py's card init didn't run or its VRAM test failed")
    if init["vram_bytes"] < MIN_VRAM:
        t.skip(f"{init['vram_bytes'] >> 20} MB of VRAM; the streams need {MIN_VRAM >> 20} MB")
    return t.device.bar(0).start


class Writer:
    """Register writes into a batch, paced by the FIFO."""

    def __init__(self, b, ap):
        self.b, self.regs, self.pending = b, ap + REGS, FIFO_GROUP

    def wait_fifo(self):
        self.b.poll(self.regs + FIFO_STAT, 0xFF00, 0, FIFO_WAIT_US)
        self.pending = 0

    def reg(self, off, value, width=4, lane=0):
        if self.pending >= FIFO_GROUP:
            self.wait_fifo()
        self.b.write(self.regs + off + lane, value, width)
        self.pending += 1

    def burst(self, off, values):
        self.wait_fifo()
        self.b.write_block(self.regs + off, struct.pack(f"<{len(values)}I", *values), 4)
        self.pending = len(values)

    def idle(self):
        self.b.poll(self.regs + GUI_STAT, 1, 0, IDLE_WAIT_US)


def engine_reset(t, ap):
    regs = ap + REGS
    gen = t.rig.read32(regs + GEN_TEST_CNTL)
    with t.rig.batch() as b:
        b.write(regs + GEN_TEST_CNTL, gen & ~GUI_ENGINE_ENABLE, 4)
        b.write(regs + GEN_TEST_CNTL, gen | GUI_ENGINE_ENABLE, 4)
        b.write(regs + GUI_STAT, 0, 4)
        b.write(regs + FIFO_STAT, 0, 4)
    bus = t.rig.read32(regs + BUS_CNTL)
    t.rig.write32(regs + BUS_CNTL, bus | BUS_HOST_ERR_ACK)


def fill32(w, offset, pitch_px, width, height, colour):
    """Solid fill at 32 bpp, top-left to bottom-right."""
    for off, value in ((SCALE_3D_CNTL, 0), (Z_CNTL, 0), (SRC_CNTL, 0),
                       (DST_OFF_PITCH, ((pitch_px // 8) << 22) | (offset // 8)),
                       (DP_PIX_WIDTH, 0x00060606), (DP_WRITE_MASK, 0xFFFFFFFF), (DP_MIX, 0x00070007),
                       (DP_SRC, 0x00000100), (DP_FRGD_CLR, colour), (CLR_CMP_CNTL, 0),
                       (SC_LEFT_RIGHT, (pitch_px - 1) << 16), (SC_TOP_BOTTOM, (height - 1) << 16),
                       (GUI_TRAJ_CNTL, 3), (DST_Y_X, 0), (DST_HEIGHT_WIDTH, (width << 16) | height)):
        w.reg(off, value)


def surface_facts(data, pitch_px, bpp):
    """(crc32, non-zero pixels, bbox [x0, y0, x1, y1] inclusive or None) of a WIDTH x HEIGHT surface."""
    row_bytes = pitch_px * bpp
    typecode = {1: "B", 2: "H", 4: "I"}.get(bpp)
    nonzero, x0, y0, x1, y1 = 0, WIDTH, HEIGHT, -1, -1
    for y in range(HEIGHT):
        row = data[y * row_bytes:y * row_bytes + WIDTH * bpp]
        stripped = row.lstrip(b"\0")
        if not stripped:
            continue
        first = (len(row) - len(stripped)) // bpp
        last = (len(row.rstrip(b"\0")) - 1) // bpp
        if typecode:
            px = array.array(typecode, row)
            nonzero += len(px) - px.count(0)
        else:
            nonzero += sum(1 for x in range(WIDTH) if row[x * bpp:(x + 1) * bpp].strip(b"\0"))
        x0, x1 = min(x0, first), max(x1, last)
        y0, y1 = min(y0, y), y
    return zlib.crc32(data), nonzero, ([x0, y0, x1, y1] if nonzero else None)


# ------------------------------------------------------------------ data

_cache = {}


def _load(group):
    if group not in _cache:
        with gzip.open(os.path.join(DATA, group + ".jsonl.gz"), "rt") as f:
            cases = [json.loads(line) for line in f]
        _cache[group] = {c["id"].split("/", 2)[-1]: c for c in cases}
    return _cache[group]


def _groups():
    try:
        with open(os.path.join(DATA, "index.json")) as f:
            return list(json.load(f)["groups"])
    except OSError:
        return []


# ------------------------------------------------------------------ tests

def setup(t):
    """Engine reset only (no VRAM access): also what the runner reruns after a hang."""
    init = t.boot.get(t.device.name, {}).get("gu_init") if t.device else None
    if init and init["ok"]:
        engine_reset(t, t.device.bar(0).start)


@test(requires=RAGE2)
def rage2_engine_fill(t):
    """One 64 x 16 solid fill at 32 bpp into VRAM at 3 MB, read back. The first time the card's
    drawing engine runs; logged, not judged."""
    ap = _card(t)
    offset, pitch, w_px, h = 3 << 20, 64, 64, 16
    with t.rig.batch() as b:
        w = Writer(b, ap)
        fill32(w, offset, pitch, w_px, h, 0x00000000)
        w.idle()
        fill32(w, offset, pitch, 32, 8, 0x12345678)
        w.idle()
        fifo = b.read(ap + REGS + FIFO_STAT, 4)
        gui = b.read(ap + REGS + GUI_STAT, 4)
    data = t.rig.read_block(ap + offset, pitch * 4 * h, 4)
    words = struct.unpack(f"<{pitch * h}I", data)
    inside = sum(1 for y in range(8) for x in range(32) if words[y * pitch + x] == 0x12345678)
    outside = sum(1 for y in range(h) for x in range(pitch)
                  if not (y < 8 and x < 32) and words[y * pitch + x] != 0)
    t.result("fill 32x8 of 0x12345678 inside a cleared 64x16", {"inside_matching": inside, "of": 256,
                                                                 "outside_nonzero": outside})
    t.result("FIFO_STAT", fifo.value)
    t.result("GUI_STAT", gui.value)
    t.save("fill.bin", data)


def _read_dac(t, ap):
    with t.rig.batch() as b:
        cntl = b.read(ap + REGS + DAC_CNTL, 4)
        b.write(ap + REGS + DAC_R_INDEX, 0, 1)
        pal = [b.read(ap + REGS + DAC_DATA, 1) for _ in range(768)]
    return cntl.value, [p.value for p in pal]


def _dac(t, ap):
    """MACRUN_DAC (see the module docstring). Returns (DAC_CNTL, palette) to put back, or None."""
    if not DAC_MODE:
        return None
    cntl, pal = _read_dac(t, ap)
    t.result("DAC before", {"DAC_CNTL": cntl, "palette": pal})
    if DAC_MODE == "read":
        return None
    rgb = int(DAC_MODE, 16)
    with t.rig.batch() as b:
        b.write(ap + REGS + DAC_CNTL, (cntl | DAC_8BIT) & ~DAC_CL8_INDEX, 4)
        b.write(ap + REGS + DAC_W_INDEX, 0, 1)
        for _ in range(256):
            for shift in (16, 8, 0):
                b.write(ap + REGS + DAC_DATA, (rgb >> shift) & 0xFF, 1)
        b.write(ap + REGS + DAC_CNTL, cntl, 4)
    after_cntl, after = _read_dac(t, ap)
    t.result("DAC loaded", {"colour": rgb, "DAC_CNTL": after_cntl, "entries_0_1_209": [after[0:3], after[3:6],
                                                                                        after[627:630]]})
    return cntl, pal


def _put_dac_back(t, ap, saved):
    cntl, pal = saved
    with t.rig.batch() as b:
        b.write(ap + REGS + DAC_CNTL, cntl, 4)
        b.write(ap + REGS + DAC_W_INDEX, 0, 1)
        for v in pal:
            b.write(ap + REGS + DAC_DATA, v, 1)


def _replay(t, group, case):
    ap = _card(t)
    c = _load(group)[case]
    engine_reset(t, ap)
    saved_dac = _dac(t, ap)
    ops = bytes.fromhex(c["ops"])
    n = len(ops) // 6
    first_pix = next((struct.unpack_from("<I", ops, 6 * i + 2)[0] for i in range(n)
                      if struct.unpack_from("<H", ops, 6 * i)[0] & 0x3FC == DP_PIX_WIDTH), 0x3)
    chain = 0x8080 if first_pix & 0xF == 6 else 0x4210
    # The 3D extension does HW_DEBUG |= 0xB at TtRegister (a read-modify-write); macrun's fake chip read
    # 0, so the streams hold a plain write of 0x0000000B. Replayed as the driver does it: OR'd into what
    # _boot.py left (on a PC RAGE IIC with SDRAM, clearing bit 18 corrupts the high 32 bits of every
    # 64-bit VRAM word).
    keep = t.boot.get(t.device.name, {}).get("gu_init", {}).get("regs", {}).get("HW_DEBUG")
    if keep is None:
        keep = t.rig.read32(ap + REGS + HW_DEBUG)
    vram = {}
    for index, off, hexdata in c["vram"]:
        vram.setdefault(index, []).append((off, bytes.fromhex(hexdata)))

    with t.rig.batch() as b:
        w = Writer(b, ap)
        fill32(w, 0, 1024, 1024, CLEAR_BYTES // 4096, 0)
        w.idle()
        for off in ZERO_REGS:
            w.reg(off, 0)
        for off, value in ((SRC_CNTL, 0), (HOST_CNTL, 0), (PAT_CNTL, 0), (DP_CHAIN_MASK, chain)):
            w.reg(off, value)
        i = 0
        while i < n:
            for off, data in vram.get(i, ()):
                b.write_block(ap + off, data, 1)
            tag, value = struct.unpack_from("<HI", ops, 6 * i)
            reg = tag & 0x3FC
            if tag & 0x2000:                                   # burst: collect the run
                values = [value]
                while i + 1 < n and len(values) < 8:
                    tag2, value2 = struct.unpack_from("<HI", ops, 6 * (i + 1))
                    if not tag2 & 0x2000 or (tag2 & 0x3FC) != reg + 4 * len(values):
                        break
                    values.append(value2)
                    i += 1
                w.burst(reg, values)
            elif tag & 0x1000:
                lane = (tag >> 10) & 3
                if reg == HW_DEBUG:
                    value |= keep >> (8 * lane)
                w.reg(reg, value & 0xFF, 1, lane)
            else:
                if reg == HW_DEBUG:
                    value |= keep
                w.reg(reg, value)
                if IDLE_EACH_DRAW and reg == DST_BRES_LNTH:
                    w.idle()
            i += 1
        w.idle()
        fifo = b.read(ap + REGS + FIFO_STAT, 4)
        gui = b.read(ap + REGS + GUI_STAT, 4)

    t.result("stream", {"writes": n, "phases": len(c["phases"]), "relocated": c["relocated"],
                        "skipped": c["skipped"], "desc": c["desc"], "hw_debug_boot": keep,
                        "idle_each_draw": IDLE_EACH_DRAW})
    t.result("FIFO_STAT", fifo.value, overflow=bool(fifo.value >> 31))
    t.result("GUI_STAT", gui.value)
    surfaces = c["surfaces"]
    if os.environ.get("MACRUN_SURFACES") == "front":
        surfaces = [s for s in surfaces if s[0] == 0x1000]
    for offset, pitch_px, code in surfaces:
        bpp = BYTES_PER_PIXEL.get(code, 4)
        data = t.rig.read_block(ap + offset, pitch_px * bpp * HEIGHT, 4)
        crc, nonzero, bbox = surface_facts(data, pitch_px, bpp)
        t.result(f"surface {offset:#x}", {"pitch_px": pitch_px, "bytes_per_pixel": bpp, "dp_pix_width": code,
                                          "crc32": crc, "nonzero_pixels": nonzero, "bbox": bbox})
        if bbox:
            x0, y0, x1, y1 = bbox
            row = pitch_px * bpp
            crop = b"".join(data[y * row + x0 * bpp:y * row + (x1 + 1) * bpp] for y in range(y0, y1 + 1))
            t.save(f"{offset:06x}_{x0}_{y0}_{x1 - x0 + 1}x{y1 - y0 + 1}_{bpp}.zlib", zlib.compress(crop, 6))
    if saved_dac:
        _put_dac_back(t, ap, saved_dac)


def _make(group):
    def cases(t):
        return list(_load(group))

    def run(t, case):
        _replay(t, group, case)
    run.__doc__ = f"macrun group {group}: replay each case's stream, log what it draws"
    test(run, cases=cases, requires=RAGE2, name=f"macrun_{group}")


for _group in _groups():
    _make(_group)
