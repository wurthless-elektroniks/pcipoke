"""Rage 128 GL CCE in PIO mode: microcode, FIFO modes and starting it.

The CCE is the card's microcoded command processor. Bus mastering stays off:
everything here goes through registers. It needs ATI's microcode, which isn't in
the repository; get it out of a driver you have with

    tools/r128_ucode.py DRIVER -o device-tests/data/rage128_cce.bin

--opt ucode=NAME picks data/rage128_cce_NAME.bin instead, or any file by its path.
Without an image only r128_cce_poweron runs. Results hold for the image that was loaded, whose SHA-1 is logged.

Sources: register names, the modes and the start order are the Linux r128
DRM's and ATI's Software Development Guide's. ATI starts the CCE by loading the
microcode, resetting the engine, writing PM4_BUFFER_CNTL (the mode) and then
setting FREERUN in PM4_MICRO_CNTL. Mac OS 9 never writes PM4_MICRO_CNTL (seen in
MAME), so whether FREERUN matters in PIO mode is one of the questions.

Commands are mostly Type 0 packets writing GUI_SCRATCH_REG0-5, six registers
that do nothing, so a packet's effect can be read back without drawing.

Checked: the microcode reads back, packets reach their registers in every PIO
mode, and a PAINT_MULTI packet draws. The rest is log-only (t.result). In order:

  r128_cce_poweron   rig rebooted first; every PM4 register and the microcode
                     store as they are before anything touches them
  r128_cce_untouched rig rebooted first; as Mac OS 9 does it: microcode, mode,
                     packets, and PM4_MICRO_CNTL never written (modes 7, 15, 1)
  r128_cce_ucode     image: write and read back; pattern: random dwords, which
                     bits each half keeps; address: what moves the read and
                     write addresses; reset: does a GUI soft reset keep it
  r128_cce_idle      status registers in each mode with nothing queued, FREERUN
                     clear and set (PIO modes), and PM4_FIFO_FREE after writing 0
  r128_cce_packets   Type 0 (burst, one register), Type 1, Type 2 and NOP in each
                     PIO mode; and an odd number of dwords, before and after its
                     Type 2 padding
  r128_cce_freerun   packets sent with FREERUN clear, then setting it; and
                     clearing it once the CCE has run
  r128_cce_fifo      the FIFO filled in steps of 8 dwords with FREERUN clear, the
                     free counts after each, then drained by setting it. Stops 8
                     entries short of full: what an overflow does is unknown
  r128_cce_paint     CNTL_PAINT_MULTI in modes 1, 7 and 15 against a pixel model
  r128_cce_window    which addresses in 0x1000-0x13ff take packets. Late,
                     because an address that takes none could stall the bus
  r128_cce_order     a packet's dwords written to the wrong halves of the window. The
                     CCE then runs whatever was in the FIFO before, which can write
                     any register, so it's last and reboots the rig when it's done

Run 20261227-085106 (Mac image, all 97 cases pass): FREERUN is needed, but is
already set after power-up (PM4_MICRO_CNTL 0x400010a1), so Mac OS 9's way works.
PM4_STAT 11:0 counts free entries (192, 128 or 64 by mode); PM4_FIFO_FREE doesn't,
whatever Mac OS 9 does with it. The window is 0x1000-0x12ff, and address bit 2 must
match the dword's place in the stream; 0x1300 and up leaves the CCE busy until a soft
reset. Padding isn't needed. The microcode store keeps 5 + 32 bits a word, with one
address for reads and writes. Written up in yosemite-slop rage128/cce-pm4.md.

A CCE left with half a packet or a full FIFO goes through stop(): FREERUN and the
mode off, then a GUI soft reset, and a reboot of the rig if that doesn't bring the
engine to idle. VRAM is only touched once the engine is idle: touching it while the
engine waits for data can hang the bus (rage128_2d_host.py).
"""
import importlib.util
import os

from pcipoke.testing import test


def _sibling(name):
    path = os.path.join(os.path.dirname(os.path.abspath(__file__)), name + ".py")
    spec = importlib.util.spec_from_file_location(f"pcipoke_dt_{name}", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


C = _sibling("_rage128_cce")
R = C.R
REGISTER_NAMES = R.REGISTER_NAMES       # for tools/compare.py
RAGE128_GL = C.RAGE128_GL


def fresh(t, mode, freerun=True):
    """The card, stopped, with the microcode loaded, the engine reset (ATI's
    order) and the scratch registers known, then started. Returns (card, scratch
    values)."""
    words = C.need_image(t)
    card = R.card_for(t)
    C.stop(t, card)
    C.write_ucode(card, words)
    card.engine_reset()
    before = C.clear_scratch(card)
    C.start(card, mode, freerun)
    return card, before


def setup(t):
    """Nothing: the first tests need the card as the reboot left it, and every
    other case starts from stop()."""


# ------------------------------------------------------------ tests

@test(requires=RAGE128_GL, reboot="test", seed=1)
def r128_cce_poweron(t):
    """The PM4 registers and the microcode store before anything touches them."""
    card = R.card_for(t)
    with t.rig.batch() as b:
        got = {name: b.read32(card.regs + reg) for name, reg in C.PM4_REGISTERS.items()}
    t.result("registers", {name: r.value for name, r in got.items()})
    words = C.read_ucode(card)
    image, _ = C.load_image(t)
    t.result("microcode store", [list(w) for w in words], distinct=len(set(words)),
             same_as_image=None if image is None else sum(a == b for a, b in zip(words, image)))


@test(requires=RAGE128_GL, reboot="test", cases=[7, 15, 1], seed=1)
def r128_cce_untouched(t, mode):
    """Mac OS 9's way: PM4_MICRO_CNTL never written since the reboot. The CCE is put
    back in mode 0 between cases without writing it either."""
    words = C.need_image(t)
    card = R.card_for(t)
    C.write_ucode(card, words)
    card.engine_reset()                         # doesn't write C.PM4_MICRO_CNTL
    before = C.clear_scratch(card)
    values = C.randoms(t, 6)
    C.start(card, mode, freerun=None)
    t.result("idle", C.status(card))
    C.send(card, C.padded(C.type0(C.SCRATCH[0], values)))
    stat, got = C.settle(card)
    ran = got == values
    t.result("after a Type 0 packet", stat, scratch=got, sent=values, before=before, ran=ran)
    if not ran or C.busy(stat):
        C.stop(t, card)                           # writes C.PM4_MICRO_CNTL: the later cases say so
        t.result("stopped with PM4_MICRO_CNTL = 0, so the next cases aren't untouched", True)
        return
    card.w(C.PM4_BUFFER_CNTL, C.NOUPDATE)


@test(requires=RAGE128_GL, cases=["image", "pattern", "address", "reset"], seed=1)
def r128_cce_ucode(t, case):
    """The microcode store. The image is back in it afterwards."""
    words = C.need_image(t)
    card = R.card_for(t)
    C.stop(t, card)
    try:
        if case == "image":
            C.write_ucode(card, words)
            addr = card.r(C.PM4_MICROCODE_ADDR)
            back = C.read_ucode(card)
            t.result("addresses after 256 words", {"write": addr, "read": card.r(C.PM4_MICROCODE_RADDR)})
            t.check("microcode", C.pack(words), C.pack(back))
        elif case == "pattern":
            sent = [tuple(C.randoms(t, 2)) for _ in range(C.WORDS)]
            C.write_ucode(card, sent)
            back = C.read_ucode(card)
            for half, name in enumerate(("DATAH", "DATAL")):
                kept = ones = 0xFFFFFFFF
                for s, g in zip(sent, back):
                    kept &= ~(s[half] ^ g[half]) & 0xFFFFFFFF
                    ones &= g[half]
                seen = 0
                for g in back:
                    seen |= g[half]
                t.result(f"{name} bits", {"stored": kept, "always 0": ~seen & 0xFFFFFFFF, "always 1": ones})
            t.result("first words", [list(w) for w in back[:8]], sent=[list(w) for w in sent[:8]])
        elif case == "address":
            C.write_ucode(card, words)
            log = []

            def step(what, reg=None, value=None):
                with t.rig.batch() as b:
                    r = None
                    if value is not None:
                        b.write32(card.regs + reg, value)
                    elif reg is not None:
                        r = b.read32(card.regs + reg)
                    w, rd = b.read32(card.regs + C.PM4_MICROCODE_ADDR), b.read32(card.regs + C.PM4_MICROCODE_RADDR)
                log.append({"step": what, "value": r.value if r else value, "write address": w.value,
                            "read address": rd.value})

            step("write address = 0x10", C.PM4_MICROCODE_ADDR, 0x10)
            step("read address = 0x20", C.PM4_MICROCODE_RADDR, 0x20)
            step("DATAL write alone", C.PM4_MICROCODE_DATAL, 0x11111111)
            step("DATAL write again", C.PM4_MICROCODE_DATAL, 0x22222222)
            step("DATAH write", C.PM4_MICROCODE_DATAH, 0x01)
            step("DATAH write again", C.PM4_MICROCODE_DATAH, 0x02)
            step("DATAL write after it", C.PM4_MICROCODE_DATAL, 0x33333333)
            step("DATAH read", C.PM4_MICROCODE_DATAH)
            step("DATAH read again", C.PM4_MICROCODE_DATAH)
            step("DATAL read", C.PM4_MICROCODE_DATAL)
            step("DATAL read again", C.PM4_MICROCODE_DATAL)
            step("write address = 0x1ff", C.PM4_MICROCODE_ADDR, 0x1FF)
            t.result("steps", log)
            back = C.read_ucode(card)
            t.result("words changed", {f"{i:#04x}": list(g) for i, (g, w) in enumerate(zip(back, words)) if g != w},
                     image={f"{i:#04x}": list(words[i]) for i in range(0x0F, 0x14)})
        else:
            C.write_ucode(card, words)
            card.engine_reset()
            t.check("microcode after a GUI soft reset", C.pack(words), C.pack(C.read_ucode(card)))
    finally:
        C.write_ucode(card, words)


@test(requires=RAGE128_GL, cases=[f"{m}-{f}" for m in range(9) for f in ("off", "on") if f == "off" or m in C.PIO_MODES]
      + ["15-off", "15-on"], seed=1)
def r128_cce_idle(t, case):
    """Status with nothing queued. The bus-master modes only with FREERUN clear:
    their ring is empty, but nothing says a running CCE wouldn't fetch from it."""
    mode, freerun = case.split("-")
    mode = int(mode)
    card, _ = fresh(t, mode, freerun == "on")
    try:
        t.result("status", C.status(card), fifo=C.PIO_MODES.get(mode))
        card.w(C.PM4_FIFO_FREE, 0)
        t.result("PM4_FIFO_FREE after writing 0", card.r(C.PM4_FIFO_FREE))
        t.result("a moment later", C.settle(card)[0])
    finally:
        C.stop(t, card)


def packet_cases():
    kinds = ("burst", "one-reg", "type1", "type2", "nop", "odd")
    return [f"{m}-{k}" for m in C.PIO_MODES for k in kinds]


@test(requires=RAGE128_GL, cases=packet_cases(), seed=1)
def r128_cce_packets(t, case):
    """Packets that end in the scratch registers, one mode and kind at a time."""
    mode, kind = case.split("-", 1)
    card, before = fresh(t, int(mode))
    v = C.randoms(t, 6)
    try:
        if kind == "odd":                       # three dwords, then the padding in a second go
            packet = C.type0(C.SCRATCH[1], v[:2])
            C.send(card, packet)
            stat, got = C.settle(card)
            t.result("three dwords", stat, scratch=got, sent=v[:2], ran=got[1:3] == v[:2])
            C.send(card, C.type2(), first=len(packet))
            stat, got = C.settle(card)
            t.result("after the padding", stat, scratch=got)
            t.check("scratch registers after the padding", before[:1] + v[:2] + before[3:], got)
            return
        packet, want = {
            "burst": (C.type0(C.SCRATCH[0], v), v),
            "one-reg": (C.type0(C.SCRATCH[2], v[:4], one_reg=True), before[:2] + [v[3]] + before[3:]),
            "type1": (C.type1(C.SCRATCH[4], v[0], C.SCRATCH[1], v[1]),
                      [before[0], v[1], before[2], before[3], v[0], before[5]]),
            "type2": (C.type2() * 3 + C.type0(C.SCRATCH[0], v[:2]), v[:2] + before[2:]),
            # the payload would be a Type 0 packet to the last register if NOP didn't skip it
            "nop": (C.type3(0x10, C.type0(C.SCRATCH[5], v[:1])) + C.type0(C.SCRATCH[0], v[1:2]), v[1:2] + before[1:]),
        }[kind]
        C.send(card, C.padded(packet))
        stat, got = C.settle(card)
        t.result("status", stat, busy=C.busy(stat))
        t.check("scratch registers", want, got, inputs={"packet": packet})
    finally:
        C.stop(t, card)


@test(requires=RAGE128_GL, cases=[f"{m}-{k}" for m in C.PIO_MODES for k in ("clear", "cleared-later")], seed=1)
def r128_cce_freerun(t, case):
    """What FREERUN does in a PIO mode."""
    mode, kind = case.split("-", 1)
    card, before = fresh(t, int(mode), freerun=kind != "clear")
    try:
        if kind == "cleared-later":
            v = C.randoms(t, 6)
            C.send(card, C.padded(C.type0(C.SCRATCH[0], v)))
            stat, got = C.settle(card)
            t.result("FREERUN set", stat, scratch=got, sent=v, ran=got == v)
            card.w(C.PM4_MICRO_CNTL, 0)
            t.result("FREERUN cleared", C.settle(card)[0])
        v = C.randoms(t, 6)
        C.send(card, C.padded(C.type0(C.SCRATCH[0], v)))
        stat, got = C.settle(card)
        t.result("packet sent with it clear", stat, scratch=got, sent=v, before=before, ran=got == v)
        card.w(C.PM4_MICRO_CNTL, C.FREERUN)
        stat, got = C.settle(card)
        t.result("then set", stat, scratch=got, ran=got == v)
    finally:
        C.stop(t, card)


@test(requires=RAGE128_GL, cases=list(C.PIO_MODES), seed=1)
def r128_cce_fifo(t, mode):
    """Free counts as the FIFO fills. Only means something if a CCE with FREERUN
    clear leaves packets in it (r128_cce_freerun)."""
    card, _ = fresh(t, mode, freerun=False)
    try:
        steps = [C.status(card)]
        sent, last = 0, None
        while sent + 16 <= C.PIO_MODES[mode] and steps[-1]["PM4_STAT"] & 0xFFF >= 16:
            last = C.randoms(t, 6)
            C.send(card, C.padded(C.type0(C.SCRATCH[0], last)))
            sent += 8
            steps.append(C.status(card))
        t.result("free entries",
                 [[8 * i, s["PM4_STAT"] & 0xFFF, s["PM4_FIFO_FREE"] & 0x1FF] for i, s in enumerate(steps)],
                 columns=["dwords sent", "PM4_STAT 11:0", "PM4_FIFO_FREE 8:0"])
        t.result("status when fullest", steps[-1])
        card.w(C.PM4_MICRO_CNTL, C.FREERUN)
        stat, got = C.settle(card)
        t.result("after setting FREERUN", stat, scratch=got, ran=got == last)
    finally:
        C.stop(t, card)


@test(requires=RAGE128_GL, cases=[1, 7, 15], seed=1)
def r128_cce_paint(t, mode):
    """Two solid rectangles from one CNTL_PAINT_MULTI packet, as Mac OS 9 sends it:
    GMC, brush colour, then x << 16 | y and w << 16 | h for each."""
    words = C.need_image(t)
    card = R.card_for(t)
    C.stop(t, card)
    C.write_ucode(card, words)
    card.engine_reset()
    pitch, rows, bpp = 64, 64, 4
    prefill = bytes(t.rng.getrandbits(8) for _ in range(pitch * rows * bpp))
    colour = R.random_colour(t.rng, bpp)
    rects = [(5, 3, 17, 9), (30, 20, 11, 26)]
    t.rig.write_block(card.vram, prefill, 4)
    with t.rig.batch() as b:
        card.queue_writes(b, card.default_state(6, pitch, 0))
        card.wait_idle(b)
    C.start(card, mode)
    try:
        payload = [R.gmc(6), colour]
        for x, y, w, h in rects:
            payload += [x << 16 | y, w << 16 | h]
        C.send(card, C.padded(C.type3(0x9A, payload)))
        stat, _ = C.settle(card)
        t.result("status", stat, busy=C.busy(stat))
    finally:
        C.stop(t, card)                           # idle and flushed, or the rig is rebooted
    want = bytearray(prefill)
    for x, y, w, h in rects:
        R.model_fill(want, 0, pitch * bpp, bpp, x, y, w, h, colour)
    t.stream_note("image", format="argb8888", pitch=pitch * bpp)
    got = t.rig.read_block(card.vram, len(prefill), 4)
    t.check("pixels", bytes(want), got, inputs={"colour": colour, "rects": rects})


def window_cases():
    """Pairs of addresses for a packet's even and odd dwords."""
    pairs = [f"{m}-{a:04x}" for m in (7, 15) for a in (0x1008, 0x1010, 0x1040, 0x1080, 0x10F8, 0x1100, 0x11F8,
                                                       0x1200, 0x12F8, 0x1300, 0x13F8)]
    return ["7-ascending"] + pairs


def write_at(t, where, mode):
    """A Type 0 packet to the scratch registers, its dwords written where says; logs what came of it."""
    card, before = fresh(t, mode)
    values = C.randoms(t, 5)
    packet = C.padded(C.type0(C.SCRATCH[0], values))
    n = range(len(packet))
    offsets = {
        "ascending": [C.FIFO_WINDOW + 4 * i for i in n],        # as Mac OS 9 does
        "even-only": [C.FIFO_WINDOW for _ in n],
        "odd-only": [C.FIFO_WINDOW + 4 for _ in n],
        "odd-first": [C.FIFO_WINDOW + 4 * (~i & 1) for i in n],
    }.get(where) or [int(where, 16) + 4 * (i & 1) for i in n]
    try:
        with t.rig.batch() as b:
            for reg, value in zip(offsets, packet):
                b.write32(card.regs + reg, value)
        stat, got = C.settle(card)
        t.result("after the packet", stat, scratch=got, sent=values, before=before, ran=got == values + before[5:],
                 busy=C.busy(stat))
    finally:
        C.stop(t, card)


@test(requires=RAGE128_GL, cases=window_cases(), seed=1)
def r128_cce_window(t, case):
    """A packet written somewhere other than 0x1000 and 0x1004 in turn."""
    mode, where = case.split("-", 1)
    write_at(t, where, int(mode))


ORDERS = ["even-only", "odd-only", "odd-first"]


@test(requires=RAGE128_GL, cases=ORDERS, seed=1)
def r128_cce_order(t, case):
    """A packet whose dwords don't alternate between the window's halves. Reboots the rig afterwards."""
    try:
        write_at(t, case, 7)
    finally:
        if case == ORDERS[-1]:
            t.rig.reboot()
