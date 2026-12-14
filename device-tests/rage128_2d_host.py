"""Rage 128 GL 2D engine, engine probe plan step 1d: host data.

Rectangles whose source is host data (DP_SRC_SOURCE 3, or 4 = byte-aligned),
fed through HOST_DATA0-7 and HOST_DATA_LAST by direct register writes, read
back and compared with HostModel: MAME's host_data_w()/host_pixel()
(yosemite-slop rage128.cpp at 998f9ac5747) as corrected by the card.

Found on the card (run 20261209-125506), all as MAME has it unless noted:
  - the data is one stream for the whole rectangle, rows not padded: colour
    pixels packed little-endian (8 bpp: 4 per dword, 16 bpp: 2, 24 bpp: a byte
    stream, 32 bpp: 1); mono data is a byte stream in memory order, each byte
    MSB first (LSB first with BYTE_PIX_ORDER), with DP_SRC_SOURCE 4 starting
    every row on a fresh byte; every HOST_DATAn register feeds the same
    stream; data beyond the rectangle is dropped;
  - HOST_BIG_ENDIAN_EN swaps colour data per pixel (16 bpp: the bytes of each
    half, 32 bpp: all four), nothing at 8 bpp, never mono data; a GMC write
    keeps the bit;
  - mono SRC_DATATYPE 0 draws clear bits in DP_SRC_BKGD_CLR, 1 leaves them
    alone; the ROP sees the expanded colour as S; scissor, ROPs, write mask
    and 24 bpp (pitch in 8-byte units) all match;
  - DST_X and DST_Y are left alone, as by fills and blits (MAME moved DST_Y
    past the last row);
  - bottom to top works, right to left doesn't: the engine writes aligned
    16-byte blocks right to left, the data left to right within each, with
    stray values in between. Undefined here (drivers send host data left to
    right): only the pixels outside the rectangle are checked;
  - the engine keeps host data in an 8-dword buffer ("the ring"), filled from
    slot 0 by every transfer and kept between transfers. HOST_DATA_LAST
    doesn't cut a short transfer off: the engine finishes the rectangle by
    going round the ring (MAME stopped). With fewer than 8 dwords sent, slots
    from an earlier transfer come round; colour dwords replayed in an
    MSB-first mono transfer come out with each byte's bits reversed, in an
    LSB-first one they don't: the bit order is applied as data goes in
    (confirmed by r128_host_stream's stale cases, run 20261209-131049);
  - without HOST_DATA_LAST the engine draws host data in whole 4-dword units,
    colour and mono alike (runs 20261209-125506, -131049, -131705): data that
    ends partway through a unit leaves the engine waiting for the rest, even
    when the rectangle has all the pixels it needs (4, 12, 16, 48, 52 and 104
    dwords completed; 5, 6, 9, 21, 39 and 65 hung). Mono data starts drawing
    only once 8 dwords (the ring) are in or all of the rectangle's data is: a
    mono transfer of 6 of its 12 dwords drew nothing at all (three times),
    where 9 of 9 drew 8. Colour data doesn't wait: 6 of 20 dwords drew the
    first 4 (run 20261214-135247), 6 of 6 drew 4;
  - a GUI soft reset clears a waiting engine. When the engine had stopped
    partway through a row it loses the aligned 16-byte block of VRAM holding
    the last pixel drawn (a pixel cache line not yet written back,
    apparently); stopped at the end of a row, it loses nothing (all 7 stuck
    cases of those runs). HostModel.soft_reset() models that.

Every case sets its own state on a 64x64-pixel surface at VRAM offset 0. Host
data goes in after the rectangle starts, waiting for an empty FIFO (not for
idle: the engine is busy until the data is in) before every group of 48
writes. A transfer that leaves the engine waiting shows up as a timed-out
idle wait. Nothing may touch VRAM then: on run 20261209-125506 a pixel cache
flush never finished in that state and the next VRAM write hung the rig's
bus. unstick() tries a GUI soft reset (no pixel cache flush first), then one
dword to HOST_DATA_LAST, and reboots the rig if neither works; which one
cleared it is checked (expected: the soft reset) and printed.

  r128_host_color   colour data at 8/15/16/32 bpp: widths that do and don't
                    fill whole dwords, which HOST_DATAn registers carry it,
                    DP_SRC_SOURCE 4 with colour data
  r128_host_mono    mono expansion: FG/BG and leave-alone, MSB/LSB first,
                    packed and byte-aligned rows, 32 and 8 bpp
  r128_host_endian  HOST_BIG_ENDIAN_EN at every depth and for mono data, and
                    whether a GMC write keeps the bit
  r128_host_misc    directions, scissor, ROPs using D or ignoring S, write mask
  r128_host_stream  how a transfer ends: whole and partial 4-dword units
                    without HOST_DATA_LAST, extra data, short data finished
                    from the ring, the ring's leftovers from an earlier
                    transfer
  r128_host_24bpp   24 bpp (destination datatype 5) fills and colour host data
"""
import importlib.util
import os

from pcipoke import AgentError, RigLost
from pcipoke.testing import test


def _sibling(name):
    path = os.path.join(os.path.dirname(os.path.abspath(__file__)), name + ".py")
    spec = importlib.util.spec_from_file_location(f"pcipoke_dt_{name}", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


R = _sibling("_rage128")

RAGE128_GL = dict(vendor=0x1002, device=0x5245)
PITCH_PX = 64
ROWS = 64
LTR, TTB = R.DST_X_LEFT_TO_RIGHT, R.DST_Y_TOP_TO_BOTTOM
IDLE_TIMEOUT_US = 100_000


def setup(t):
    if R.init_ok(t):
        R.Rage128(t.rig, t.device).engine_reset()


# ------------------------------------------------------------ the model

def host_dwords_needed(w, h, bpp, mono, byte_aligned):
    """How many dwords MAME's host_data_w() takes for a w x h rectangle."""
    if not mono:
        return (w * h * bpp + 3) // 4
    if byte_aligned:
        return (((w + 7) // 8) * h + 3) // 4
    return (w * h + 31) // 32


def bitrev_bytes(value):
    """Each byte's bits reversed."""
    out = 0
    for i in range(4):
        b = (value >> (8 * i)) & 0xFF
        out |= int(f"{b:08b}"[::-1], 2) << (8 * i)
    return out


class HostRing:
    """The engine's 8-dword host data buffer: each transfer fills it from slot
    0, and it keeps its contents between transfers (run 20261209-125506).
    Entries are kept in the form the guess says the card stores them: an
    MSB-first mono transfer stores each byte bit-reversed. None = unknown."""

    def __init__(self):
        self.slots = [None] * 8


class HostModel:
    """The card's host data walker on a Surface. feed() takes one dword, end()
    is HOST_DATA_LAST. Drawing goes in whole 4-dword units (counted from the
    transfer's start; mono data only once 8 dwords or all the rectangle's
    data are in, colour at once); HOST_DATA_LAST draws whatever is waiting,
    then goes round the ring until the rectangle is done. After the data, busy tells
    whether the engine is still waiting (data left over in a partial unit, or
    the rectangle not done); soft_reset() is what a GUI soft reset then
    loses. dst_y is DST_Y (never moves)."""

    def __init__(self, surface, x, y, w, h, direction=LTR | TTB, rop=R.ROP_SRCCOPY, pat=0,
                 mono=False, transparent=False, lsb_first=False, byte_aligned=False, swap=False,
                 fg=0xFFFFFFFF, bg=0, clip=None, write_mask=0xFFFFFFFF, ring=None, swap_mode=None):
        self.s = surface
        self.x0, self.y0, self.w, self.h = x, y, w, h
        self.xs = 1 if direction & LTR else -1
        self.ys = 1 if direction & TTB else -1
        self.rop, self.pat, self.mono, self.transparent = rop, pat, mono, transparent
        self.lsb, self.byte_aligned, self.swap, self.fg, self.bg = lsb_first, byte_aligned, swap, fg, bg
        self.swap_mode = swap_mode      # aperture_swap() mode for swap; None: by depth
        self.clip = clip or (0, 0, 0x1FFF, 0x1FFF)       # left, top, right, bottom, inclusive
        self.wmask = write_mask
        self.ring = ring if ring is not None else HostRing()
        self.col = self.row = 0
        self.active = True
        self.dst_y = y
        self.acc, self.count = 0, 0
        self.pos = 0
        self.pending = []
        self.started = False
        self.need = host_dwords_needed(w, h, surface.bpp, mono, byte_aligned)
        self.old = {}               # byte address -> value before this transfer
        self.last_addr = None       # byte address of the last pixel drawn

    @property
    def busy(self):
        return self.active or bool(self.pending)

    def soft_reset(self):
        """A GUI soft reset while the engine waits: the data not yet drawn is
        dropped, and if the engine had stopped partway through a row, the
        pixels of this transfer in the aligned 16-byte block holding the last
        pixel drawn are lost (runs 20261209-131049, -131705)."""
        if self.last_addr is not None and self.col != 0:
            block = self.last_addr // 16
            for addr, value in self.old.items():
                if addr // 16 == block:
                    o = addr
                    self.s.data[o:o + self.s.bpp] = value
        self.pending = []
        self.active = False

    def _stored(self, data):
        return bitrev_bytes(data) if self.mono and not self.lsb else data

    def _pixel(self, src, draw=True):
        if not self.active:
            return
        x, y = self.x0 + self.col * self.xs, self.y0 + self.row * self.ys
        l, t, r, b = self.clip
        if draw and l <= x <= r and t <= y <= b and 0 <= x < self.s.pitch // self.s.bpp and \
                0 <= y * self.s.pitch < len(self.s.data):
            d = self.s.get(x, y)
            res = R.rop3(self.rop, self.pat, src, d, 32)
            addr = y * self.s.pitch + x * self.s.bpp
            self.old.setdefault(addr, bytes(self.s.data[addr:addr + self.s.bpp]))
            self.last_addr = addr
            self.s.set(x, y, (res & self.wmask) | (d & ~self.wmask))
        self.col += 1
        if self.col >= self.w:
            self.col = 0
            self.row += 1
            if self.row >= self.h:
                self.active = False

    def feed(self, data):
        if not self.active:
            return
        self.ring.slots[self.pos & 7] = self._stored(data)
        self.pos += 1
        self.pending.append(data)
        if not self.started and (not self.mono or self.pos >= 8 or self.pos >= self.need):
            self.started = True                         # see the module docstring
        while self.started and len(self.pending) >= 4:
            for d in self.pending[:4]:
                self._decode(d)
            del self.pending[:4]

    def end(self):
        for d in self.pending:
            self._decode(d)
        self.pending = []
        while self.active:
            e = self.ring.slots[self.pos & 7]
            if e is None:
                raise ValueError("the ring slot HOST_DATA_LAST would replay isn't known")
            self.pos += 1
            self._decode(self._stored(e))

    def _decode(self, data):
        if not self.active:
            return
        bpp = self.s.bpp
        if self.mono:
            for byte in range(4):
                b = (data >> (8 * byte)) & 0xFF
                for i in range(8):
                    if not self.active:
                        return
                    bit = (b >> i) & 1 if self.lsb else (b >> (7 - i)) & 1
                    row = self.row
                    self._pixel(self.fg if bit else self.bg, bool(bit) or not self.transparent)
                    if self.byte_aligned and self.row != row:
                        break
            return
        if self.swap:
            mode = {2: 1, 4: 2}.get(bpp, 0) if self.swap_mode is None else self.swap_mode
            data = R.aperture_swap(data, mode)
        if bpp == 1:
            for i in range(4):
                self._pixel((data >> (8 * i)) & 0xFF)
        elif bpp == 2:
            self._pixel(data & 0xFFFF)
            self._pixel(data >> 16)
        elif bpp == 3:
            for i in range(4):
                self.acc |= ((data >> (8 * i)) & 0xFF) << (8 * self.count)
                self.count += 1
                if self.count == 3:
                    self._pixel(self.acc)
                    self.acc, self.count = 0, 0
        else:
            self._pixel(data)


# ------------------------------------------------------------ driving the card

def host_writes(dtype, x, y, w, h, source=R.SRC_SOURCE_HOST_DATA, src_datatype=R.SRC_DATATYPE_COLOR,
                rop=R.ROP_SRCCOPY, pat=0, gmc_flags=R.GMC_DEFAULT_FLAGS, after_gmc=(), dp_datatype_bits=None,
                fg=0xFFFFFFFF, bg=0, direction=LTR | TTB, write_mask=0xFFFFFFFF):
    """(register, value) writes that start a host data rectangle, as XFree86's
    r128 does for its colour-expand and image-write paths: GMC (solid brush,
    the source and its datatype, the ROP), after_gmc, DP_DATATYPE again with
    extra bits (HOST_BIG_ENDIAN_EN) if dp_datatype_bits is given, source and
    brush colours, write mask, direction, DST_Y_X and DST_WIDTH_HEIGHT, which
    starts it."""
    writes = [(R.DP_GUI_MASTER_CNTL, R.gmc(dtype, src_datatype=src_datatype, rop=rop, source=source,
                                           flags=gmc_flags))]
    writes += list(after_gmc)
    if dp_datatype_bits is not None:
        lsb = R.GMC_BYTE_PIX_ORDER if gmc_flags & R.GMC_BYTE_PIX_ORDER else 0
        writes.append((R.DP_DATATYPE, R.dp_datatype(dtype, src_datatype=src_datatype) | (lsb << 16)
                       | dp_datatype_bits))
    writes += [
        (R.DP_SRC_FRGD_CLR, fg),
        (R.DP_SRC_BKGD_CLR, bg),
        (R.DP_BRUSH_FRGD_CLR, pat),
        (R.DP_WRITE_MASK, write_mask),
        (R.DP_CNTL, direction),
        (R.DST_Y_X, (y & 0xFFFF) << 16 | (x & 0xFFFF)),
        (R.DST_WIDTH_HEIGHT, w << 16 | h),
    ]
    return writes


def data_registers(n, regs, last):
    """Which register each of n dwords goes to: "data0" all HOST_DATA0,
    "data7" all HOST_DATA7, "cycle" HOST_DATA0-7 in turn (XFree86); the
    final one to HOST_DATA_LAST if last."""
    out = []
    for i in range(n):
        if last and i == n - 1:
            out.append(R.HOST_DATA_LAST)
        elif regs == "cycle":
            out.append(R.HOST_DATA0 + 4 * (i % 8))
        elif regs == "data7":
            out.append(R.HOST_DATA7)
        else:
            out.append(R.HOST_DATA0)
    return out


def _idle(card, timeout_us=IDLE_TIMEOUT_US):
    """GUI_STAT once the engine is idle, or None if it stays busy."""
    try:
        with card.rig.batch() as b:
            stat = card.wait_idle(b, timeout_us)
        return stat.value
    except AgentError as e:
        if e.name != "TIMEOUT":
            raise
        return None


def unstick(t, card, gui_stat):
    """Bring back an engine left waiting for host data, touching nothing but
    registers until it is idle (on run 20261209-125506 a pixel cache flush
    never finished in that state, and the next VRAM write hung the rig's bus):
    a GUI soft reset first, then one dword to HOST_DATA_LAST, then, if it is
    still busy, a reboot of the rig (raised as RigLost, so the runner reruns
    _boot.py and setup()). Returns what cleared it ("soft reset" or
    "HOST_DATA_LAST")."""
    print(f"      {t.case}: engine still busy after the data (GUI_STAT {gui_stat:#010x})", end="")
    try:
        card.engine_reset()
        print("; the soft reset cleared it")
        return "soft reset"
    except AgentError as e:
        if e.name != "TIMEOUT":
            raise
    card.w(R.HOST_DATA_LAST, 0)
    if _idle(card) is not None:
        print("; the soft reset didn't, HOST_DATA_LAST did")
        return "HOST_DATA_LAST"
    print("; neither a soft reset nor HOST_DATA_LAST cleared it: rebooting the rig")
    t.note(f"engine stuck after the data (GUI_STAT {gui_stat:#010x}); soft reset and HOST_DATA_LAST "
           "didn't clear it; rig rebooted")
    t.rig.reboot()
    raise RigLost("rebooted the rig: the engine stayed busy after a soft reset and HOST_DATA_LAST")


def host_draw(t, card, dtype, pitch_units, prefill, transfers, image=None):
    """Write prefill at offset 0, set the default state (pitch_units in the
    DEFAULT_PITCH register's units), then run transfers, each (writes, dwords,
    regs, last): writes start a rectangle, dwords go in as its host data (see
    data_registers()). Then wait for idle. Returns (pixels read back, GUI_STAT
    if the idle wait timed out else None, DST_X, DST_Y, what cleared a stuck
    engine or None). A stuck engine goes through unstick() before anything
    reads VRAM. Every transfer but the last must leave the engine idle."""
    t.rig.write_block(card.vram, prefill, 4)
    state = card.default_state(dtype, 8, 0)
    state = [(reg, pitch_units if reg == R.DEFAULT_PITCH else v) for reg, v in state]
    for n, (writes, dwords, regs, last) in enumerate(transfers):
        with t.rig.batch() as b:
            card.queue_writes(b, (state if n == 0 else []) + writes)
            for i, (reg, value) in enumerate(zip(data_registers(len(dwords), regs, last), dwords)):
                if i % R.FIFO_GROUP == 0:
                    card.wait_fifo_empty(b)
                b.write32(card.regs + reg, value)
    stuck = cleared = None
    try:
        with t.rig.batch() as b:
            card.wait_idle(b, IDLE_TIMEOUT_US)
    except AgentError as e:
        if e.name != "TIMEOUT":
            raise
        stuck = e.detail
        cleared = unstick(t, card, stuck)
    dst_x, dst_y = card.r(R.DST_X), card.r(R.DST_Y)
    card.finish()
    if image:
        t.stream_note("image", **image)
    return t.rig.read_block(card.vram, len(prefill), 4), stuck, dst_x, dst_y, cleared


def check_end(t, model, stuck, dst_x, dst_y, x, inputs, cleared=None, expect_busy=None):
    """The engine's state after a transfer: busy (as the model says) or idle,
    DST_X and DST_Y (left alone), and for a stuck engine whether the soft
    reset cleared it (expected: a GUI soft reset is how drivers recover)."""
    expect_busy = model.busy if expect_busy is None else expect_busy
    t.check("engine busy waiting for data", expected=expect_busy, actual=stuck is not None, inputs=inputs)
    if stuck is not None:
        t.check("a soft reset ends the waiting transfer", expected="soft reset", actual=cleared, inputs=inputs)
    t.check("DST_X", expected=x & 0x3FFF, actual=dst_x, mask=0x3FFF, inputs=inputs)
    t.check("DST_Y", expected=model.dst_y & 0x3FFF, actual=dst_y, mask=0x3FFF, inputs=inputs)


def _prefill(rng, bpp, rows=ROWS, pitch_bytes=PITCH_PX * 4):
    return bytes(rng.getrandbits(8) for _ in range(pitch_bytes * rows))


def _random_rect(rng, w, h):
    return rng.randrange(0, PITCH_PX - w + 1), rng.randrange(0, ROWS - h + 1)


def _run(t, card, name, rect, model_kw, writes_kw, ndwords=None, regs="data0", last=True, extra=0,
         primer=None):
    """One host data case on the 64x64 surface: random prefill and data,
    the model, the card, and the checks. ndwords overrides how many dwords
    are sent (default: what the rectangle takes), extra adds more. primer =
    (rect, model_kw, writes_kw) runs a complete transfer first (sent with
    HOST_DATA_LAST), to fill the ring. A right-to-left rectangle is undefined
    on the card: only the pixels outside it are checked."""
    rng = t.rng
    dtype, bpp = R.DATATYPE_BY_NAME[name]
    prefill = _prefill(rng, bpp, pitch_bytes=PITCH_PX * bpp)
    surface = R.Surface(prefill, PITCH_PX * bpp, bpp)
    ring = HostRing()
    transfers = []
    model = None

    def plan(rect, mkw, wkw, n, regs, last, extra):
        x, y, w, h = rect
        mono = wkw.get("src_datatype", R.SRC_DATATYPE_COLOR) != R.SRC_DATATYPE_COLOR
        aligned = wkw.get("source") == R.SRC_SOURCE_HOST_DATA_BYTE_ALIGNED
        need = host_dwords_needed(w, h, bpp, mono, aligned)
        n = need if n is None else n
        dwords = [rng.getrandbits(32) for _ in range(n + extra)]
        m = HostModel(surface, x, y, w, h, mono=mono, byte_aligned=aligned, ring=ring, **mkw)
        for d in dwords:
            m.feed(d)
        if last:
            m.end()
        transfers.append((host_writes(R.DATATYPE_BY_NAME[name][0], x, y, w, h, **wkw), dwords, regs, last))
        return m, need, len(dwords)

    if primer:
        plan(primer[0], primer[1], primer[2], None, "data0", True, 0)
    model, need, sent = plan(rect, model_kw, writes_kw, ndwords, regs, last, extra)

    x, y, w, h = rect
    left = x if model.xs > 0 else x - w + 1
    top = y if model.ys > 0 else y - h + 1
    undefined = (left, top, w, h) if model.xs < 0 else None
    image = dict(format=name, pitch=PITCH_PX * bpp)
    if undefined:
        image["undefined"] = ",".join(str(v) for v in undefined)
    before = R.Surface(prefill, PITCH_PX * bpp, bpp)
    expect_busy = model.busy
    if expect_busy:
        model.soft_reset()                  # what unstick()'s soft reset loses
    actual, stuck, dst_x, dst_y, cleared = host_draw(t, card, dtype, PITCH_PX // 8, prefill, transfers, image)
    inputs = dict(rect=rect, dwords=sent, needed=need, regs=regs, last=last, primer=bool(primer))
    if undefined:
        a = R.Surface(actual, PITCH_PX * bpp, bpp)
        outside = [(px, py) for py in range(ROWS) for px in range(PITCH_PX)
                   if not (left <= px < left + w and top <= py < top + h)]
        t.check("outside the rectangle unchanged", expected=[before.get(*p) for p in outside],
                actual=[a.get(*p) for p in outside], inputs=inputs)
    else:
        R.check_pixels(t, surface, actual, inputs, (left, top, left + w - 1, top + h - 1))
    check_end(t, model, stuck, dst_x, dst_y, x, inputs, cleared, expect_busy)


# ------------------------------------------------------------ colour

COLOUR_DEPTHS = ("8bpp", "argb1555", "rgb565", "argb8888")


def _colour_cases(t):
    cases = []
    for name in COLOUR_DEPTHS:
        cases += [f"{name}-even", f"{name}-cycle", f"{name}-data7"]
        if name != "argb8888":
            cases += [f"{name}-odd", f"{name}-oddcycle"]
    cases += ["8bpp-1x1", "8bpp-byte", "argb8888-byte", "argb8888-1x1", "argb8888-row", "argb8888-column"]
    return cases


@test(requires=RAGE128_GL, cases=_colour_cases, seed=1)
def r128_host_color(t, case):
    """SRCCOPY from colour host data (DP_SRC_SOURCE 3, SRC_DATATYPE 3).
      even      a width whose rows fill whole dwords (a multiple of 4 / 2 / 1
                pixels), all data through HOST_DATA0
      odd       rows that end mid-dword (8 bpp: w % 4 != 0, 16 bpp: odd w):
                MAME packs the stream continuously, a card padding rows to
                dwords would show it here
      cycle     the data through HOST_DATA0-7 in turn (XFree86's r128)
      oddcycle  both
      data7     all through HOST_DATA7
      byte      DP_SRC_SOURCE 4 (byte-aligned) with colour data: MAME ignores
                the alignment for colour
      1x1, row, column  a single pixel, a 1-pixel-high row, a 1-wide column
    The last dword always goes to HOST_DATA_LAST."""
    card = R.card_for(t)
    rng = t.rng
    name, kind = case.split("-")
    bpp = R.DATATYPE_BY_NAME[name][1]
    per = 4 // bpp
    if kind in ("odd", "oddcycle"):
        w = rng.randrange(1, 10) * per + rng.randrange(1, per)
    elif kind == "1x1":
        w = 1
    elif kind == "row":
        w = rng.randrange(20, 50)
    elif kind == "column":
        w = 1
    else:
        w = rng.randrange(2, 12) * per
    h = 1 if kind in ("1x1", "row") else rng.randrange(20, 40) if kind == "column" else rng.randrange(3, 12)
    x, y = _random_rect(rng, w, h)
    regs = "cycle" if "cycle" in kind else "data7" if kind == "data7" else "data0"
    source = R.SRC_SOURCE_HOST_DATA_BYTE_ALIGNED if kind == "byte" else R.SRC_SOURCE_HOST_DATA
    _run(t, card, name, (x, y, w, h), {}, dict(source=source), regs=regs)


# ------------------------------------------------------------ mono

def _mono_cases(t):
    cases = [f"argb8888-{kind}-{order}-{align}-w{w}" for kind in ("fgbg", "fgla") for order in ("msb", "lsb")
             for align in ("packed", "byte") for w in (13, 37)]
    cases += ["argb8888-fgbg-msb-packed-w32", "argb8888-fgbg-msb-byte-w32", "argb8888-fgbg-msb-byte-w8",
              "8bpp-fgbg-msb-packed-w13", "8bpp-fgla-lsb-byte-w5", "rgb565-fgbg-msb-byte-w21"]
    return cases


@test(requires=RAGE128_GL, cases=_mono_cases, seed=1)
def r128_host_mono(t, case):
    """Mono expansion from host data: SRC_DATATYPE 0 ("fgbg": set bits draw
    DP_SRC_FRGD_CLR, clear bits DP_SRC_BKGD_CLR) or 1 ("fgla": clear bits
    leave the pixel alone), MSB or LSB first within each byte (GMC
    BYTE_PIX_ORDER), DP_SRC_SOURCE 3 ("packed": one bit stream for the whole
    rectangle, MAME) or 4 ("byte": each row starts on a fresh byte), width wN.
    Widths 13 and 37 don't fill a byte or a dword per row, so packed and
    byte-aligned rows come apart, as would rows padded to dwords."""
    card = R.card_for(t)
    rng = t.rng
    name, kind, order, align, wtxt = case.split("-")
    bpp = R.DATATYPE_BY_NAME[name][1]
    w = int(wtxt[1:])
    h = rng.randrange(4, 12)
    x, y = _random_rect(rng, w, h)
    fg, bg = R.random_colour(rng, bpp), R.random_colour(rng, bpp)
    src_datatype = R.SRC_DATATYPE_MONO_FG_BG if kind == "fgbg" else R.SRC_DATATYPE_MONO_FG_LA
    flags = R.GMC_DEFAULT_FLAGS | (R.GMC_BYTE_PIX_ORDER if order == "lsb" else 0)
    source = R.SRC_SOURCE_HOST_DATA_BYTE_ALIGNED if align == "byte" else R.SRC_SOURCE_HOST_DATA
    _run(t, card, name, (x, y, w, h),
         dict(transparent=kind == "fgla", lsb_first=order == "lsb", fg=fg, bg=bg),
         dict(source=source, src_datatype=src_datatype, gmc_flags=flags, fg=fg, bg=bg))


# ------------------------------------------------------------ HOST_BIG_ENDIAN_EN

def _endian_cases(t):
    return [f"{name}-colour" for name in COLOUR_DEPTHS] + \
           ["argb8888-mono-msb", "argb8888-mono-lsb", "8bpp-mono-msb", "rgb565-mono-msb", "gmc-keeps-bit"]


@test(requires=RAGE128_GL, cases=_endian_cases, seed=1)
def r128_host_endian(t, case):
    """HOST_BIG_ENDIAN_EN (DP_DATATYPE bit 29), written to DP_DATATYPE after
    the GMC. Expected: MAME (colour swapped per pixel at 16 and 32 bpp, nothing
    at 8 bpp, mono data never swapped; taken from what Mac OS 9's driver needs).
    A card swapping whole dwords at 16 bpp would also swap the two pixels; one
    swapping mono data would show bytes in reverse order.
      gmc-keeps-bit  no drawing: DP_DATATYPE with bit 29 set, then a GMC write,
                     then DP_DATATYPE read back (MAME keeps the bit; the GMC
                     has no field for it)"""
    card = R.card_for(t)
    rng = t.rng
    if case == "gmc-keeps-bit":
        dtype = R.DATATYPE_BY_NAME["argb8888"][0]
        with t.rig.batch() as b:
            card.queue_writes(b, card.default_state(dtype, PITCH_PX, 0) + [
                (R.DP_DATATYPE, R.dp_datatype(dtype) | R.HOST_BIG_ENDIAN_EN),
                (R.DP_GUI_MASTER_CNTL, R.gmc(dtype, source=R.SRC_SOURCE_HOST_DATA)),
            ])
            card.wait_idle(b)
        value = card.r(R.DP_DATATYPE)
        t.check("DP_DATATYPE bit 29 after a GMC write", expected=1, actual=(value >> 29) & 1,
                inputs=dict(dp_datatype=value))
        card.w(R.DP_DATATYPE, R.dp_datatype(dtype))
        return
    parts = case.split("-")
    name, kind = parts[0], parts[1]
    bpp = R.DATATYPE_BY_NAME[name][1]
    if kind == "colour":
        per = 4 // bpp
        w = rng.randrange(2, 10) * per + (1 if per > 1 else 0)
        h = rng.randrange(3, 10)
        x, y = _random_rect(rng, w, h)
        _run(t, card, name, (x, y, w, h), dict(swap=True), dict(dp_datatype_bits=R.HOST_BIG_ENDIAN_EN))
        return
    lsb = parts[2] == "lsb"
    w, h = 21, rng.randrange(4, 10)
    x, y = _random_rect(rng, w, h)
    fg, bg = R.random_colour(rng, bpp), R.random_colour(rng, bpp)
    flags = R.GMC_DEFAULT_FLAGS | (R.GMC_BYTE_PIX_ORDER if lsb else 0)
    _run(t, card, name, (x, y, w, h), dict(lsb_first=lsb, fg=fg, bg=bg),
         dict(src_datatype=R.SRC_DATATYPE_MONO_FG_BG, gmc_flags=flags, fg=fg, bg=bg,
              dp_datatype_bits=R.HOST_BIG_ENDIAN_EN))


# ------------------------------------------------------------ direction, scissor, ROPs, mask

def _misc_cases(t):
    return [f"dir{d}" for d in range(4)] + ["8bpp-dir0", "8bpp-dir1", "mono-dir2",
                                            "clip", "mono-clip", "rop66", "rop88", "ropf0", "ropaa",
                                            "mono-rop66", "mask"]


@test(requires=RAGE128_GL, cases=_misc_cases, seed=1)
def r128_host_misc(t, case):
    """32 bpp colour host data (8 bpp where named, mono where named) with:
      dirN      DP_CNTL direction N (bit 0 left to right, bit 1 top to bottom),
                starting at DST_Y_X: bottom to top as MAME; right to left
                (dir0, dir2) scrambles the data on the card (run
                20261209-125506), so only the outside is checked there
      clip      the main scissor (GMC DST_CLIPPING set, SC_TOP_LEFT/
                SC_BOTTOM_RIGHT) cutting the rectangle on all sides: clipped
                pixels still use up data
      ropNN     ROP 0x66 (S xor D), 0x88 (S and D), 0xF0 (PATCOPY: S ignored,
                the data is still taken), 0xAA (D: nothing changes)
      mask      DP_WRITE_MASK"""
    card = R.card_for(t)
    rng = t.rng
    name = "8bpp" if case.startswith("8bpp") else "argb8888"
    bpp = R.DATATYPE_BY_NAME[name][1]
    mono = case.startswith("mono")
    kind = case.split("-")[-1]
    w, h = rng.randrange(5, 20), rng.randrange(4, 12)
    left, top = rng.randrange(1, PITCH_PX - w), rng.randrange(1, ROWS - h)
    direction = LTR | TTB
    model_kw, writes_kw = {}, {}
    if mono:
        fg, bg = R.random_colour(rng, bpp), R.random_colour(rng, bpp)
        model_kw.update(fg=fg, bg=bg)
        writes_kw.update(src_datatype=R.SRC_DATATYPE_MONO_FG_BG, fg=fg, bg=bg)
    if kind.startswith("dir"):
        direction = int(kind[3:])
    elif kind == "clip":
        clip = (left + rng.randrange(1, 3), top + 1, left + w - 1 - rng.randrange(1, 3), top + h - 2)
        model_kw["clip"] = clip
        writes_kw.update(gmc_flags=R.GMC_DEFAULT_FLAGS | R.GMC_DST_CLIPPING,
                         after_gmc=[(R.SC_TOP_LEFT, clip[1] << 16 | clip[0]),
                                    (R.SC_BOTTOM_RIGHT, clip[3] << 16 | clip[2])])
    elif kind.startswith("rop"):
        rop = int(kind[3:], 16)
        pat = R.random_colour(rng, bpp)
        model_kw.update(rop=rop, pat=pat)
        writes_kw.update(rop=rop, pat=pat)
    elif kind == "mask":
        mask = rng.getrandbits(32)
        model_kw["write_mask"] = mask
        writes_kw.update(write_mask=mask, gmc_flags=R.GMC_DEFAULT_FLAGS & ~R.GMC_WR_MSK_DIS)
    model_kw["direction"] = direction
    writes_kw["direction"] = direction
    x = left if direction & LTR else left + w - 1
    y = top if direction & TTB else top + h - 1
    _run(t, card, name, (x, y, w, h), model_kw, writes_kw)


# ------------------------------------------------------------ how a transfer ends

def _stream_cases(t):
    # the ones expected to leave the engine waiting go last
    return ["argb8888-nolast-0", "8bpp-nolast-0", "mono-nolast-d8", "argb8888-extra", "mono-extra",
            "argb8888-start-6of20", "mono-start-6of12", "argb8888-start-8of20", "mono-start-5of5",
            "argb8888-short-last", "8bpp-short-last", "mono-short-last",
            "mono-stale-same", "mono-stale-cross", "monolsb-stale-cross",
            "argb8888-nolast-1", "argb8888-nolast-4", "argb8888-nolast-7",
            "mono-nolast-d4", "mono-nolast-d9", "mono-nolast-d12", "8bpp-nolast-d5", "rgb565-nolast-d6",
            "argb8888-short-nolast", "mono-short-nolast"]


# 32 bpp rectangles 13 pixels wide needing 8k + N dwords: 13 * h = N (mod 8)
NOLAST_HEIGHT = {0: 8, 1: 5, 4: 4, 7: 3}


@test(requires=RAGE128_GL, cases=_stream_cases, seed=1)
def r128_host_stream(t, case):
    """How a host data transfer ends (32 or 8 bpp colour, or 32 bpp mono, MSB
    first unless "monolsb"):
      nolast-N    exactly the data needed, the last dword to HOST_DATA0, the
                  count 8k + N dwords: completes when the count is a multiple
                  of 4 (N = 0, 4), otherwise leaves the engine waiting for the
                  rest of the 4-dword unit (runs 20261209-125506, -131049);
                  the soft reset then loses the 16-byte block holding the last
                  pixel drawn
      nolast-dN   the same with N dwords in all: mono 32 pixels wide, one
                  dword a row (4, 8, 12 complete; 9 hangs), 8 bpp 4x5 and 16
                  bpp 4x3 (5 and 6 dwords hang: the unit counts dwords)
      start-MofN  M of a rectangle's N dwords, no HOST_DATA_LAST (32 bpp: 4
                  pixels wide, or N wide for N not a multiple of 4; mono: 32
                  wide): mono starts only with 8 dwords in or all N (6of12
                  draws nothing, 5of5 draws 4 and waits), colour at once in
                  4-dword units (6of20 draws 4 and waits, 8of20 draws 8)
      extra       the data needed, 3 more dwords, then HOST_DATA_LAST: the
                  extra is dropped, nothing outside the rectangle changes
      short-last  about half the data (at least 8 dwords), the last to
                  HOST_DATA_LAST: the engine finishes the rectangle by going
                  round its 8-dword ring
      stale-same  a complete mono transfer, then a mono one of 3 dwords and
                  HOST_DATA_LAST: the rest comes round the ring, slots 3-7
                  still holding the first transfer's data
      stale-cross the same with a 32 bpp colour transfer first: the guess is
                  that the ring holds data as it was stored, so in an MSB-first
                  mono transfer those slots come out bit-reversed, and in an
                  LSB-first one ("monolsb") they don't
      short-nolast  about half the data and no HOST_DATA_LAST: the engine
                  waits for the rest; the case soft-resets it (same loss)."""
    card = R.card_for(t)
    rng = t.rng
    parts = case.split("-")
    mono = parts[0].startswith("mono")
    lsb = parts[0] == "monolsb"
    name = "argb8888" if mono else parts[0]
    kind = "-".join(parts[1:])
    bpp = R.DATATYPE_BY_NAME[name][1]
    if kind.startswith("start-"):
        m, n = (int(v) for v in kind[6:].split("of"))
        w, h = (32, n) if mono else ((4, n // 4) if n % 4 == 0 else (n, 1))
        x, y = _random_rect(rng, w, h)
        model_kw, writes_kw = {}, {}
        if mono:
            fg, bg = R.random_colour(rng, bpp), R.random_colour(rng, bpp)
            model_kw.update(fg=fg, bg=bg)
            writes_kw.update(src_datatype=R.SRC_DATATYPE_MONO_FG_BG, fg=fg, bg=bg)
        assert host_dwords_needed(w, h, bpp, mono, False) == n
        _run(t, card, name, (x, y, w, h), model_kw, writes_kw, ndwords=m, last=False)
        return
    if kind.startswith("nolast-d"):
        n = int(kind.split("-d")[1])
        w, h = {"argb8888": (32, n), "8bpp": (4, n), "rgb565": (4, n // 2)}[name]
        if not mono:
            assert host_dwords_needed(w, h, bpp, False, False) == n
    elif kind.startswith("nolast"):
        n = int(kind.split("-")[1])
        if bpp == 4:
            w, h = 13, NOLAST_HEIGHT[n]
        else:
            w, h = 32, 2                            # 64 bytes, 16 dwords
    elif mono:
        w, h = rng.randrange(36, 41), rng.randrange(10, 13)   # at least 12 dwords
    elif bpp == 1:
        w, h = rng.randrange(8, 12) * 4 + 1, rng.randrange(6, 12)
    else:
        w, h = rng.randrange(6, 20), rng.randrange(6, 12)
    x, y = _random_rect(rng, w, h)
    model_kw, writes_kw = {}, {}
    if mono:
        fg, bg = R.random_colour(rng, bpp), R.random_colour(rng, bpp)
        flags = R.GMC_DEFAULT_FLAGS | (R.GMC_BYTE_PIX_ORDER if lsb else 0)
        model_kw.update(fg=fg, bg=bg, lsb_first=lsb)
        writes_kw.update(src_datatype=R.SRC_DATATYPE_MONO_FG_BG, fg=fg, bg=bg, gmc_flags=flags)
    need = host_dwords_needed(w, h, bpp, mono, False)
    if kind.startswith("nolast"):
        _run(t, card, name, (x, y, w, h), model_kw, writes_kw, last=False)
    elif kind == "extra":
        _run(t, card, name, (x, y, w, h), model_kw, writes_kw, extra=3)
    elif kind == "short-last":
        _run(t, card, name, (x, y, w, h), model_kw, writes_kw, ndwords=max(8, need // 2))
    elif kind.startswith("stale"):
        # the primer: a complete transfer at the top of the surface, the
        # short one below it
        pw, ph = rng.randrange(20, 41), 16             # mono: at least 10 dwords
        if kind == "stale-same":
            primer = ((rng.randrange(0, PITCH_PX - pw + 1), 0, pw, ph), dict(model_kw), dict(writes_kw))
        else:
            primer = ((rng.randrange(0, PITCH_PX - pw + 1), 0, pw, ph), {}, {})
        y = rng.randrange(ph + 1, ROWS - h + 1)
        _run(t, card, name, (x, y, w, h), model_kw, writes_kw, ndwords=3, primer=primer)
    else:
        _run(t, card, name, (x, y, w, h), model_kw, writes_kw, ndwords=max(1, need // 2), last=False)


# ------------------------------------------------------------ 24 bpp

PITCH_24_UNITS = 24                     # 8-byte units: 192 bytes, 64 pixels


def _cases_24(t):
    return ["fill-0", "fill-1", "host-even", "host-odd", "host-1x1", "host-endian", "mono-msb", "mono-lsb-la"]


@test(requires=RAGE128_GL, cases=_cases_24, seed=1)
def r128_host_24bpp(t, case):
    """Destination datatype 5 (24 bpp), pitch 24 units taken as 8-byte units
    (192 bytes, 64 pixels: MAME, after XFree86's r128), a 64x64 surface.
    Characterisation, expected MAME's: pixels 3 bytes, little-endian.
      fill-N    a PATCOPY solid fill (the colour's low 3 bytes)
      host-*    SRCCOPY from colour host data as a byte stream, 3 bytes a
                pixel, a width of 4 pixels (3 dwords a row) or an odd one, or
                one pixel. A card taking 24 bpp host data as 4 bytes a pixel
                would want more data: the idle wait then times out.
      host-endian  colour host data with HOST_BIG_ENDIAN_EN (DP_DATATYPE bit
                29): MAME does nothing at 24 bpp (untested; 16 and 32 bpp
                swap within each pixel); "fits" logs none / halfword swap /
                whole-dword reversal
      mono-*    mono host data expanded at 24 bpp: MSB first FG/BG, or LSB
                first leave-alone (step 1g follow-up, 2026-12-14)"""
    card = R.card_for(t)
    rng = t.rng
    dtype, bpp = R.DATATYPE_RGB888, 3
    pitch = PITCH_24_UNITS * 8
    prefill = _prefill(rng, bpp, pitch_bytes=pitch)
    surface = R.Surface(prefill, pitch, bpp)
    image = dict(format="rgb888", pitch=pitch)
    kind = case.split("-")
    if kind[0] == "fill":
        w, h = rng.randrange(3, 30), rng.randrange(3, 20)
        x, y = _random_rect(rng, w, h)
        colour = rng.getrandbits(32)
        t.rig.write_block(card.vram, prefill, 4)
        state = [(reg, PITCH_24_UNITS if reg == R.DEFAULT_PITCH else v)
                 for reg, v in card.default_state(dtype, 8, 0)]
        with t.rig.batch() as b:
            card.queue_writes(b, state + card.solid_fill(dtype, x, y, w, h, colour))
        card.finish()
        t.stream_note("image", **image)
        actual = t.rig.read_block(card.vram, len(prefill), 4)
        for yy in range(y, y + h):
            for xx in range(x, x + w):
                surface.set(xx, yy, colour)
        R.check_pixels(t, surface, actual, dict(rect=(x, y, w, h), colour=colour), (x, y, x + w - 1, y + h - 1))
        return
    if kind[0] == "mono":
        lsb, la = "lsb" in kind, "la" in kind
        w, h = rng.randrange(20, 50), rng.randrange(3, 10)
        x, y = _random_rect(rng, w, h)
        fg, bg = R.random_colour(rng, bpp), R.random_colour(rng, bpp)
        sdt = R.SRC_DATATYPE_MONO_FG_LA if la else R.SRC_DATATYPE_MONO_FG_BG
        need = host_dwords_needed(w, h, bpp, True, False)
        dwords = [rng.getrandbits(32) for _ in range(need)]
        model = HostModel(surface, x, y, w, h, mono=True, transparent=la, lsb_first=lsb, fg=fg, bg=bg)
        for d in dwords:
            model.feed(d)
        model.end()
        flags = R.GMC_DEFAULT_FLAGS | (R.GMC_BYTE_PIX_ORDER if lsb else 0)
        writes = host_writes(dtype, x, y, w, h, src_datatype=sdt, gmc_flags=flags, fg=fg, bg=bg)
        actual, stuck, dst_x, dst_y, cleared = host_draw(t, card, dtype, PITCH_24_UNITS, prefill,
                                                         [(writes, dwords, "data0", True)], image=image)
        inputs = dict(rect=(x, y, w, h), dwords=need, lsb=lsb, la=la)
        R.check_pixels(t, surface, actual, inputs, (x, y, x + w - 1, y + h - 1))
        check_end(t, model, stuck, dst_x, dst_y, x, inputs, cleared=cleared)
        return
    endian = kind[1] == "endian"
    w = 1 if kind[1] == "1x1" else rng.randrange(2, 8) * 4 if kind[1] in ("even", "endian") else \
        rng.randrange(2, 12) * 4 + 1
    h = 1 if kind[1] == "1x1" else rng.randrange(3, 10)
    x, y = _random_rect(rng, w, h)
    need = host_dwords_needed(w, h, bpp, False, False)
    dwords = [rng.getrandbits(32) for _ in range(need)]

    def run_model(s, mode):
        m = HostModel(s, x, y, w, h, swap=endian, swap_mode=mode)
        for d in dwords:
            m.feed(d)
        m.end()
        return m

    model = run_model(surface, 0)
    extra = dict(dp_datatype_bits=R.HOST_BIG_ENDIAN_EN) if endian else {}
    actual, stuck, dst_x, dst_y, cleared = host_draw(t, card, dtype, PITCH_24_UNITS, prefill,
                                                     [(host_writes(dtype, x, y, w, h, **extra), dwords, "data0",
                                                       True)], image=image)
    if endian:
        fits = []
        for name, mode in (("none", 0), ("halfword swap", 1), ("dword reversal", 2)):
            s = R.Surface(prefill, pitch, bpp)
            run_model(s, mode)
            if bytes(s.data) == actual:
                fits.append(name)
        t.result("fits", fits)
    inputs = dict(rect=(x, y, w, h), dwords=need, endian=endian)
    R.check_pixels(t, surface, actual, inputs, (x, y, x + w - 1, y + h - 1))
    check_end(t, model, stuck, dst_x, dst_y, x, inputs, cleared=cleared)
