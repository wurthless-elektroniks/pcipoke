"""Rage 128 GL bus mastering: the PCI GART, indirect buffers, the ring, GUI DMA, and drawing from the PC's memory.

Mac OS X fetches indirect buffers through the PCI GART and copies VRAM to memory with GUI DMA. Linux runs the ring.

The card reads and writes the PC's memory by itself here, so everything stays in the memory the PC's kernel was told
to leave alone (memmap=, see SETUP.md); without it every test is skipped. All 8192 entries of the GART's table point into
it, those not in use at a page nobody reads. The pages in use are shuffled, always in the same way, so that an address
that isn't translated, or wrongly, gives something else. Bus mastering is only on during a case. A card that takes an
address for something other than it's meant as could still write elsewhere. r128_bm_ring:pointer-gart
and r128_bm_blit:probe, which ask, only write a zero, where the PC has a zero anyway.

It needs the CCE's microcode, see rage128_cce_pio.py. Checked where the drivers rely on it, otherwise log-only.

  r128_bm_config    the registers around it: which bits they keep, and what BUS_CNTL and the rest hold
  r128_bm_indirect  an indirect buffer fired by a Type 0 packet through the PIO FIFO, as Mac OS X does it.
                      offset, window   the address as an offset into the GART's window, and with 32 MB added
                      vram             another buffer in VRAM at the same offset: which one is fetched
                      force-*          BM_CHUNK_0_VAL's three force-to-PCI bits
                      off-*            the same with PCI_GART_PAGE bit 0 set, which turns the GART off
                      size-*, align-*  lengths up to 64 KB, odd ones too, and addresses off a page's start
                      order            a packet behind it in the FIFO: which comes first
                      direct           INDOFF and INDSIZE written as registers
                      mode-*           the other PIO modes
                      split            it ends inside a packet, and the FIFO has the rest
                      nested           one that fires another
                      disabled         fired with BUS_MASTER_DIS set, which is then cleared
  r128_bm_gart      translations the card keeps when their entry changes: how many (keeps-N), and what drops them
                    (drop-*); pages past 4 MB; entries with their low bits set
  r128_bm_ring      the ring in each of its modes; wrapping; an indirect buffer from it; and the read pointer the
                    card writes back: when, with different watermarks, and where to
  r128_bm_gui       GUI DMA: a table of descriptors, its address written to 0xa50.
                      osx              as Mac OS X does it, VRAM to memory
                      size-*, align-*  up to 2 MB in one descriptor, and addresses that aren't dword-aligned
                      list             several descriptors
                      bit-*            the command's bits 21-30, one by one, but for 28, which froze the rig's PCI bus
                                       (run 20261228-113931)
                      force            with BM_CHUNK_0_VAL's bits, as Mac OS X sets them
                      to-vram          0xa50's bit 0 clear, which should copy the other way
  r128_bm_blit      which memory a 2D copy from the GART's window reads, and where one pixel drawn there goes
  r128_bm_3d        which memory vertices and textures come from
  r128_bm_wait      WAIT_UNTIL bits 4-9 while GUI DMA goes on
  r128_bm_time      how long GUI DMA and an indirect buffer take, by the raster

Findings (runs 20261228-113931, -114726 and -115341):

  - The GART covers all 32 MB, whatever the force bits. The CCE keeps one page's translation: only another page drops it,
    not PCI_GART_PAGE, a soft reset or switching bus mastering off. So the pages mustn't change places between cases.
  - Indirect buffers: any length; address bit 2 is ignored; INDOFF bit 25 makes no difference. A packet can start in one
    and go on in the FIFO. The FIFO waits for the buffer. One fired from another runs after the end of that. Fired with
    BUS_MASTER_DIS set, it waits. INDOFF and INDSIZE written directly do nothing.
  - The ring runs in all four modes. The read pointer in memory follows at once, whatever PM4_BUFFER_WM_CNTL has, and goes
    to the address as it is, not through the GART. PM4_BUFFER_ADDR reads 0. PM4_BUFFER_OFFSET has no bit for the window.
    PM4_BUFFER_DL_RPTR can't be set to anything but 0 with the CCE off.
  - Going round the ring's end is broken: the first dwords after it come from behind the end, not from the start. Linux
    knows, and keeps a copy of the ring's first 32 dwords there.
  - GUI DMA: 0xa50's bit 0 set is VRAM to memory, clear the other way. Any alignment and length, up to 2 MB a descriptor;
    60 MB/s down, 76 up. BM_QUEUE_STATUS bit 27 is set meanwhile, and the end sets GEN_INT_STATUS bit 16. Of the
    command's bits only 30 changes anything: the same 16 bytes of VRAM over and over. Nothing is written back.
  - What waits for it is WAIT_UNTIL bit 7, the manual's BM_VIP3_IDLE, so 0xa50 is VIP channel 3 and not the GUI's.
  - 64 KB of indirect buffer take 890 us, 74 MB/s, NOPs or register writes.
  - Nothing else reaches the GART, whatever the force bits: 2D and vertices with an address of 32 MB and up use VRAM at
    that offset, and a texture there hangs the engine until the rig is reset.
  - In r128_bm_3d only the first vertex was right, the rest was 0: the packet's second dword, 6 here, seems to count
    dwords, not vertices. Not followed up.
  - AGP_APER_OFFSET always reads 0x02000000.

A case that hangs the engine ends in a soft reset, or a reboot of the rig if that doesn't help.
"""
import importlib.util
import os
import random
import struct

from pcipoke import AgentError, RigLost, pci
from pcipoke.testing import test


def _sibling(name):
    path = os.path.join(os.path.dirname(os.path.abspath(__file__)), name + ".py")
    spec = importlib.util.spec_from_file_location(f"pcipoke_dt_{name}", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


C = _sibling("_rage128_cce")
R = C.R
T = C.models_from("rage128_3d_tri")     # state and vertex packets
RAGE128_GL = C.RAGE128_GL

BUS_CNTL = 0x0030
BUS_MASTER_DIS = 1 << 6
GEN_INT_STATUS = 0x0044
AGP_BASE, AGP_CNTL, AGP_APER_OFFSET = 0x0170, 0x0174, 0x0178
PCI_GART_PAGE = 0x017C                  # table's address 31:12; bit 0 turns the GART off
CRTC_V_TOTAL_DISP, CRTC_VLINE_CRNT_VLINE, CRTC_CRNT_FRAME = 0x0208, 0x0210, 0x0214
PM4_BUFFER_OFFSET, PM4_BUFFER_WM_CNTL, PM4_BUFFER_DL_RPTR_ADDR = 0x0700, 0x0708, 0x070C
PM4_IW_INDOFF, PM4_IW_INDSIZE = 0x0738, 0x073C
BM_QUEUE_STATUS, BM_QUEUE_FREE_STATUS = 0x0A10, 0x0A14
BM_CHUNK_0_VAL = 0x0A18
BM_GUI_TABLE = 0x0A50
FORCE = {"none": 0, "pointer": 1 << 21, "pm4": 1 << 22, "global": 1 << 23, "all": 7 << 21}
R.NAMES.update({BUS_CNTL: "BUS_CNTL", GEN_INT_STATUS: "GEN_INT_STATUS", AGP_BASE: "AGP_BASE", AGP_CNTL: "AGP_CNTL",
                AGP_APER_OFFSET: "AGP_APER_OFFSET", PCI_GART_PAGE: "PCI_GART_PAGE", PM4_IW_INDOFF: "PM4_IW_INDOFF",
                PM4_IW_INDSIZE: "PM4_IW_INDSIZE", BM_QUEUE_STATUS: "BM_QUEUE_STATUS", BM_CHUNK_0_VAL: "BM_CHUNK_0_VAL",
                BM_GUI_TABLE: "BM_GUI_TABLE"})
REGISTER_NAMES = R.REGISTER_NAMES       # for tools/compare.py

BM_BUSY = 1 << 27                       # BM_QUEUE_STATUS, as Mac OS X polls it
BUSMASTER_EOL = 1 << 16                 # GEN_INT_STATUS
WINDOW = 0x0200_0000                    # where the GART's window is in the card's address space
PAGE = 0x1000
ENTRIES = 8192

# The reserved memory, by offset
TABLE = 0x000000                        # the GART's table, 32 KB
GUARD = 0x008000                        # the page unused entries point to
SPARE = 0x009000
DESCRIPTORS = 0x010000
POINTER = 0x020000                      # where the ring's read pointer goes
PLAIN = 0x100000                        # memory used by its own address: 3 MB
MAPPED = 0x400000                       # 1024 pages behind the GART
PAGES = 1024
NEEDED = 0x800000

FILLER = 2 << 30                        # a Type 2 packet
WATERMARKS = 2 << 24 | 2 << 16 | 2 << 8 | 4     # ATI's sample code: K = 128, N = 8, M = 8, L = 16


def setup(t):
    """Nothing: every case sets itself up and leaves bus mastering off."""


def dwords(values):
    return struct.pack(f"<{len(values)}I", *values)


# ------------------------------------------------------------ the memory

class Memory:
    """The reserved memory and the GART's table in it. Bus mastering is on inside the with block."""

    def __init__(self, t, force="pm4", gart=0):
        base, size = t.dma
        if size < NEEDED or base & 0x7FFF:
            t.skip(f"needs {NEEDED >> 20} MB of reserved memory, 32 KB aligned")
        self.t, self.rig, self.base = t, t.rig, base
        self.card = R.card_for(t)
        self.force, self.gart = FORCE[force], gart
        order = list(range(PAGES))
        random.Random(4).shuffle(order)         # the same in every case: see the findings above
        self.table = [base + MAPPED + PAGE * p for p in order] + [base + GUARD] * (ENTRIES - PAGES)

    def __enter__(self):
        card, rig = self.card, self.rig
        C.stop(self.t, card)
        rig.write_block(self.base + TABLE, dwords(self.table))
        rig.write_block(self.base + GUARD, dwords([FILLER] * (PAGE // 4)))
        self.saved = {reg: card.r(reg) for reg in (BUS_CNTL, PCI_GART_PAGE, BM_CHUNK_0_VAL, AGP_BASE)}
        card.w(AGP_BASE, self.base)
        card.w(PCI_GART_PAGE, self.base + TABLE | self.gart)
        card.w(BM_CHUNK_0_VAL, self.saved[BM_CHUNK_0_VAL] & ~FORCE["all"] | self.force)
        pci.set_command_bits(rig, self.t.device.bdf, pci.CMD_BUS_MASTER)
        card.w(BUS_CNTL, self.saved[BUS_CNTL] & ~BUS_MASTER_DIS)
        return self

    def __exit__(self, exc, *rest):
        if exc is not None and issubclass(exc, ConnectionError):
            return False                # the rig is gone, or has rebooted
        try:
            C.stop(self.t, self.card)
        except RigLost:
            raise                       # rebooted: everything is off
        self.card.w(BUS_CNTL, self.saved[BUS_CNTL] | BUS_MASTER_DIS)
        pci.set_command_bits(self.rig, self.t.device.bdf, 0, clear=pci.CMD_BUS_MASTER)
        self.card.w(BM_CHUNK_0_VAL, self.saved[BM_CHUNK_0_VAL])
        self.card.w(PCI_GART_PAGE, self.saved[PCI_GART_PAGE])
        self.card.w(AGP_BASE, self.saved[AGP_BASE])
        return False

    def entry(self, page, address):
        """Change one entry of the table."""
        self.rig.write32(self.base + TABLE + 4 * page, address)

    def write(self, offset, data):
        """Write through the PC's side what the card sees at offset in the GART's window."""
        while data:
            n = min(len(data), PAGE - offset % PAGE)
            self.rig.write_block(self.table[offset // PAGE] + offset % PAGE, data[:n])
            offset, data = offset + n, data[n:]

    def read(self, offset, length):
        """What write() wrote, or the card did."""
        out = b""
        while len(out) < length:
            n = min(length - len(out), PAGE - offset % PAGE)
            out += self.rig.read_block(self.table[offset // PAGE] + offset % PAGE, n)
            offset += n
        return out

    def plain(self, offset, length):
        return self.rig.read_block(self.base + offset, length)


def scratch_packet(first, values):
    return C.type0(C.SCRATCH[first], values)


def buffer_of(length, values):
    """length dwords that write values to the scratch registers last, fillers before that."""
    packet = scratch_packet(0, values[:max(0, min(length - 1, 6))]) if length > 1 else []
    return [FILLER] * (length - len(packet)) + packet


def fire(address, length):
    """The Type 0 packet that starts an indirect buffer, as Mac OS X sends it."""
    return C.type0(PM4_IW_INDOFF, [address, length])


def start(m, mode=7, words=None):
    """The CCE with the microcode, running. Returns what the scratch registers hold."""
    C.write_ucode(m.card, words or C.need_image(m.t))
    m.card.engine_reset()
    before = C.clear_scratch(m.card)
    C.start(m.card, mode)
    return before


def settle(card):
    """C.settle(), again for up to 50 ms while the CCE is busy."""
    for _ in range(25):
        stat, got = C.settle(card)
        if not C.busy(stat):
            break
    return stat, got


def log(t, m, what, **more):
    stat, got = settle(m.card)
    t.result(what, {**stat, "scratch": got}, busy=C.busy(stat), **more)
    return stat, got


# ------------------------------------------------------------ registers

@test(requires=RAGE128_GL, needs_dma=True, seed=1)
def r128_bm_config(t):
    """Written with bus mastering off in the card and in its PCI command register, then put back."""
    card = R.card_for(t)
    C.stop(t, card)
    kept = {}
    for name, reg in (("AGP_BASE", AGP_BASE), ("AGP_APER_OFFSET", AGP_APER_OFFSET), ("PCI_GART_PAGE", PCI_GART_PAGE),
                      ("BM_CHUNK_0_VAL", BM_CHUNK_0_VAL), ("PM4_BUFFER_OFFSET", PM4_BUFFER_OFFSET),
                      ("PM4_BUFFER_WM_CNTL", PM4_BUFFER_WM_CNTL), ("PM4_BUFFER_DL_RPTR_ADDR", PM4_BUFFER_DL_RPTR_ADDR),
                      ("PM4_BUFFER_DL_RPTR", C.PM4_BUFFER_DL_RPTR), ("PM4_BUFFER_DL_WPTR", C.PM4_BUFFER_DL_WPTR)):
        old = card.r(reg)
        got = {"before": old}
        for value in (0, 0xFFFFFFFF, t.rng.getrandbits(32)):
            card.w(reg, value)
            got[f"{value:#010x}"] = card.r(reg)
        card.w(reg, old if reg < PM4_BUFFER_OFFSET or reg == BM_CHUNK_0_VAL else 0)
        kept[name] = got
    t.result("kept", kept)
    names = {"BUS_CNTL": BUS_CNTL, "BUS_CNTL1": 0x34, "AGP_CNTL": AGP_CNTL, "BM_QUEUE_STATUS": BM_QUEUE_STATUS,
             "BM_QUEUE_FREE_STATUS": BM_QUEUE_FREE_STATUS}
    t.result("off", {name: card.r(reg) for name, reg in names.items()})
    with Memory(t):
        t.result("on", {name: card.r(reg) for name, reg in names.items()}, command=pci.command(t.rig, t.device.bdf))
        t.result("nothing sent", C.status(card))


# ------------------------------------------------------------ indirect buffers

INDIRECT = (["offset", "window", "vram"] + [f"force-{n}" for n in FORCE]
            + [f"size-{n}" for n in (1, 2, 3, 7, 1024, 1025, 16384)] + [f"align-{n}" for n in (4, 8, 16, 32, 64, 4088)]
            + ["order", "direct", "mode-3", "mode-5", "mode-15", "disabled", "split", "nested", "off-pm4", "off-all"])
SURE = {"offset", "window", "force-pm4", "size-2", "size-1024", "size-16384", "order"}    # what drivers do


@test(requires=RAGE128_GL, needs_dma=True, cases=INDIRECT, seed=1)
def r128_bm_indirect(t, case):
    kind, _, arg = case.partition("-")
    words = C.need_image(t)
    values, others = C.randoms(t, 6), C.randoms(t, 6)
    offset, length = 0x5000, 16
    if kind == "size":
        length = int(arg)
    elif kind == "align":
        offset += int(arg)
    elif kind == "off":
        offset = SPARE                          # where AGP_BASE leads, if it's used after all, is a buffer as well
    force = arg if kind in ("force", "off") else "pm4"
    with Memory(t, force, gart=int(kind == "off")) as m:
        card = m.card
        t.rig.write_block(m.base + SPARE, dwords(buffer_of(length, others)[:PAGE // 4]))
        address = offset | (WINDOW if case == "window" else 0)
        buffer = buffer_of(length, values)
        then = []
        expected = values[:max(0, min(length - 1, 6))]
        if case == "vram":
            t.rig.write_block(card.vram + offset, dwords(buffer_of(length, others)))
        elif case == "order":
            buffer = buffer_of(8192, values)
            length = len(buffer)
            then = scratch_packet(5, others[5:])
            expected = values[:5] + others[5:]
        elif case == "split":                   # the buffer has the header and three of the six
            buffer = scratch_packet(0, values)[:4]
            length = len(buffer)
            then = values[3:]
        elif case == "nested":
            # The inner one writes registers 2-5, the outer 0 before it and 1 and 2 after it
            m.write(0x9000, dwords(scratch_packet(2, others[2:]) + [FILLER]))
            buffer = scratch_packet(0, values[:1]) + fire(0x9000, 6) + scratch_packet(1, values[1:3]) + [FILLER] * 2
            length = len(buffer)
        m.write(offset, dwords(buffer))
        before = start(m, int(arg) if kind == "mode" else 7, words)
        if case == "disabled":
            card.w(BUS_CNTL, card.r(BUS_CNTL) | BUS_MASTER_DIS)
        if case == "direct":
            card.w(PM4_IW_INDOFF, address)
            card.w(PM4_IW_INDSIZE, length)
        else:
            C.send(card, C.padded(fire(address, length) + then))
        stat, got = log(t, m, "after", before=before, buffer=values, other=others)
        if case == "disabled":
            card.w(BUS_CNTL, card.r(BUS_CNTL) & ~BUS_MASTER_DIS)
            stat, got = log(t, m, "enabled")
        if case == "nested":
            t.result("the outer one went on", got[1] == values[1], last="inner" if got[2] == others[2] else "outer")
        ran = "buffer" if got[:len(expected)] == expected and expected else "other" if got == others else \
            "nothing" if got == before else "something"
        t.result("ran", ran)
        if case in SURE:
            t.check("scratch registers", expected + before[len(expected):], got)
            t.check("idle", False, C.busy(stat))


# ------------------------------------------------------------ the GART

DROPS = ["nothing", "same", "off-on", "other-table", "soft-reset", "bus-master-off", "page"]
GART = [f"keeps-{n}" for n in (1, 2, 3, 4, 6, 8, 16)] + [f"drop-{n}" for n in DROPS] + ["far", "low-bits"]


@test(requires=RAGE128_GL, needs_dma=True, cases=GART, seed=1)
def r128_bm_gart(t, case):
    """keeps-N: runs buffers from N pages, then changes the first one's entry and runs that again: "old" means it was
    still kept. drop-*: the same with one page and something done in between."""
    kind, _, arg = case.partition("-")
    words = C.need_image(t)
    with Memory(t) as m:
        card = m.card
        start(m, 7, words)

        def run(offset, length=8):
            """An indirect buffer's first scratch value."""
            C.send(card, C.padded(scratch_packet(0, [0]) + fire(offset, length)))
            stat, got = settle(card)
            if C.busy(stat):
                raise RuntimeError(f"the engine stayed busy: {stat}")
            return got[0]

        def page(address, value):
            t.rig.write_block(address, dwords(buffer_of(8, [value] + [0] * 5)))

        first, last = 200, 300                  # pages no other case uses
        page(m.table[last], 0x3333)
        run(last * PAGE)
        if kind == "low":
            page(m.table[first], 0x1111)
            m.entry(first, m.table[first] | 0xFFF)
            t.result("entry with its low 12 bits set", run(first * PAGE) == 0x1111)
        elif kind == "far":
            pages = (1023, 1024, 1025, 2047, 2048, 4095, 4096, 8191)
            for i, number in enumerate(pages):
                page(m.base + PLAIN + PAGE * i, 0x2000 + i)
                m.entry(number, m.base + PLAIN + PAGE * i)
            t.result("page reached", {str(number): run(number * PAGE) == 0x2000 + i for i, number in enumerate(pages)})
        else:
            page(m.table[first], 0x1111)
            page(m.base + SPARE, 0x2222)
            count = int(arg) if kind == "keeps" else 1
            for number in range(first, first + count):
                if number > first:
                    page(m.table[number], 0x4444)
                run(number * PAGE)
            m.entry(first, m.base + SPARE)
            here = m.base + TABLE
            if arg == "same":
                card.w(PCI_GART_PAGE, here)
            elif arg == "off-on":
                card.w(PCI_GART_PAGE, here | 1)
                card.r(PCI_GART_PAGE)
                card.w(PCI_GART_PAGE, here)
            elif arg == "other-table":          # a second copy, with the entry as it is now
                t.rig.write_block(m.base + PLAIN, m.plain(TABLE, 4 * ENTRIES))
                card.w(PCI_GART_PAGE, m.base + PLAIN)
            elif arg == "soft-reset":
                C.stop(t, card)
                C.start(card, 7)
            elif arg == "bus-master-off":
                card.w(BUS_CNTL, card.r(BUS_CNTL) | BUS_MASTER_DIS)
                card.w(BUS_CNTL, card.r(BUS_CNTL) & ~BUS_MASTER_DIS)
            elif arg == "page":
                run(last * PAGE)
            t.result("page used", {0x1111: "old", 0x2222: "new"}.get(run(first * PAGE)))
        run(last * PAGE)                        # leave no changed page behind


# ------------------------------------------------------------ the ring

def zero_in_both(t, m):
    """An offset in the GART's window which holds a zero as an address of the PC's, too: (that address, the offset)."""
    for number in range(16, 64):
        raw = WINDOW + number * PAGE
        if t.rig.read32(raw) == 0:
            return raw, number * PAGE
    t.skip("no zero in the PC's memory where one is needed")


RING = 0x40000                          # its offset in the GART's window
RING_CASES = ["mode-2", "mode-4", "mode-6", "mode-8", "plain-base", "no-update", "wrap", "wrap-copied", "indirect",
              "k-0", "k-1", "k-16", "pointer-plain", "pointer-gart"]


@test(requires=RAGE128_GL, needs_dma=True, cases=RING_CASES, seed=1)
def r128_bm_ring(t, case):
    """1024 dwords, each case with its packets at the start, or going round the end (wrap; wrap-copied has the ring's
    first 32 dwords behind its end as well). The pointer's place in memory holds a marker before."""
    kind, _, arg = case.partition("-")
    words = C.need_image(t)
    values = C.randoms(t, 6)
    mode, size = int(arg) if kind == "mode" else 8, 1024
    marker = 0xABCD1234
    with Memory(t, "none" if case.startswith("pointer") else "pointer") as m:
        card = m.card
        base = RING | (0 if case == "plain-base" else WINDOW)
        # Where the packets start. The read pointer can't be set, only run there
        first = size - 10 if case.startswith("wrap") or case == "pointer-gart" else 0
        pointer = m.base + POINTER
        if case == "pointer-gart":
            # As an address of the PC's this is ordinary memory: use a place that holds a zero, which is what gets written
            pointer, offset = zero_in_both(t, m)
            raw, where = pointer, m.table[offset // PAGE]
        else:
            where = pointer
        t.rig.write32(where, marker)
        packet = buffer_of(16, values)
        if case == "indirect":
            m.write(0x9000, dwords(packet))
            packet = fire(0x9000, 16) + [FILLER]
        elif case == "pointer-gart":
            packet = buffer_of(10, values)
        ring = [FILLER] * size
        for i, value in enumerate(packet):
            ring[(first + i) % size] = value
        m.write(RING, dwords([FILLER] * size if first else ring))

        C.write_ucode(card, words)
        card.engine_reset()
        before = C.clear_scratch(card)
        card.w(PM4_BUFFER_OFFSET, base)
        card.w(C.PM4_BUFFER_DL_WPTR, 0)
        card.w(C.PM4_BUFFER_DL_RPTR, 0)
        card.w(PM4_BUFFER_DL_RPTR_ADDR, pointer)
        card.w(PM4_BUFFER_WM_CNTL, WATERMARKS & 0xFFFFFF | (int(arg) << 24 if kind == "k" else WATERMARKS & 0xFF000000))
        card.w(C.PM4_BUFFER_CNTL, mode << 28 | (C.NOUPDATE if case == "no-update" else 0) | 9)
        started = {name: card.r(reg) for name, reg in (("PM4_BUFFER_ADDR", 0x07F0), ("RPTR", C.PM4_BUFFER_DL_RPTR),
                                                       ("WPTR", C.PM4_BUFFER_DL_WPTR))}
        card.w(C.PM4_MICRO_CNTL, C.FREERUN)
        t.result("started", started)

        def look(what):
            stat, got = settle(card)
            t.result(what, {**stat, "scratch": got, "RPTR": card.r(C.PM4_BUFFER_DL_RPTR), "PM4_BUFFER_ADDR": card.r(0x07F0),
                            "in memory": t.rig.read32(where)}, busy=C.busy(stat))
            return stat, got

        if kind == "k":      # fillers, a few dwords at a time: when the pointer is written back
            seen = []
            for end in list(range(2, 40, 2)) + list(range(40, 1000, 32)):
                card.w(C.PM4_BUFFER_DL_WPTR, end)
                t.rig.delay(300)
                seen.append([end, card.r(C.PM4_BUFFER_DL_RPTR), t.rig.read32(where)])
            t.result("write pointer, read pointer, in memory", seen)
            look("after")
            return
        if first:
            card.w(C.PM4_BUFFER_DL_WPTR, first)
            look("at the end")
            m.write(RING, dwords(ring))
            if case == "wrap-copied":           # what Linux does about it
                m.write(RING + 4 * size, dwords(ring[:32]))
        last = (first + len(packet)) % size
        card.w(C.PM4_BUFFER_DL_WPTR, last)
        stat, got = look("after")
        if case == "pointer-gart":
            stray = t.rig.read32(raw)
            t.result("the PC's own memory there", stray)
            if stray:
                t.rig.write32(raw, 0)
        if kind == "mode" or case in ("wrap-copied", "indirect"):
            t.check("scratch registers", values, got)
            t.check("read pointer in memory", last, t.rig.read32(where))
        t.result("ran", got == values, before=before, last=last)


# ------------------------------------------------------------ GUI DMA

GUI_COMMAND = 0x2800_0000               # what Mac OS X sets, with the byte count and the end of list
END = 1 << 31
SOURCE = 0x40_0000                      # VRAM
GUI = (["osx"] + [f"size-{n}" for n in (4, 64, 4092, 4096, 4100, 8192, 65536, 0x1FFFFC)]
       + ["align-1-0", "align-0-1", "align-1-1", "align-2-0", "align-3-1", "length-1", "length-5", "list", "force"]
       + ["bit-none"] + [f"bit-{n}" for n in range(21, 31) if n != 28] + ["to-vram", "to-vram-bits"])


def descriptors(m, entries):
    """(VRAM offset, the PC's address, command) each. The rest of the page ends the list too, should it be read on."""
    table = [d for e in entries for d in (*e, 0x5A5A5A5A)]
    spare = [SOURCE, m.base + PLAIN - 0x1000, GUI_COMMAND | END | 4, 0]
    m.rig.write_block(m.base + DESCRIPTORS, dwords(table + spare * (256 - len(entries))))


def random_bytes(t, n):
    return t.rng.getrandbits(8 * n).to_bytes(n, "little")


count_ends = set()                      # cases that showed that bits 21 and 22 aren't part of the count


def gui(t, m, trigger=1, settle_us=2000, timeout_us=300_000):
    """Start the table and wait. Returns the queue status on the way."""
    regs = m.card.regs
    looks = []
    try:
        with t.rig.batch() as b:
            b.write32(regs + GEN_INT_STATUS, BUSMASTER_EOL)
            looks.append(b.read32(regs + BM_QUEUE_STATUS))
            b.write32(regs + BM_GUI_TABLE, m.base + DESCRIPTORS | trigger)
            looks += [b.read32(regs + BM_QUEUE_STATUS) for _ in range(4)]
            looks.append(b.poll(regs + BM_QUEUE_STATUS, BM_BUSY, 0, timeout_us))
            b.delay(settle_us)
            looks.append(b.read32(regs + BM_QUEUE_STATUS))
            end = b.read32(regs + GEN_INT_STATUS)
            free = b.read32(regs + BM_QUEUE_FREE_STATUS)
    except AgentError as e:
        if e.name != "TIMEOUT":
            raise
        t.result("stayed busy", e.detail)
        t.rig.reboot()
        raise RigLost("rebooted the rig: GUI DMA never finished") from e
    t.result("BM_QUEUE_STATUS before, four times, idle, later", [r.value for r in looks],
             end_of_list=bool(end.value & BUSMASTER_EOL), free=free.value)


def compare(source, before, after):
    """What a copy did: the first and last byte changed, and whether that's the source and where from."""
    changed = [i for i in range(len(after)) if after[i] != before[i]]
    if not changed:
        return {"changed": 0}
    first, last = changed[0], changed[-1]
    data = after[first:last + 1]
    at = source.find(data[:16])
    same = at >= 0 and source[at:at + len(data)] == data
    return {"changed": len(changed), "first": first, "last": last, "from": at, "all of it": same}


@test(requires=RAGE128_GL, needs_dma=True, cases=GUI, seed=1)
def r128_bm_gui(t, case):
    """The table is read by its own address, not through the GART. Only the reserved memory is ever written: bits 23
    and up are left out unless 21 and 22 turned out not to make the count longer."""
    kind, _, arg = case.partition("-")
    count, down, up = 4096, 0, 0                # bytes, and what the two addresses are off by
    if kind in ("size", "length"):
        count = int(arg)
    elif kind == "align":
        down, up = map(int, arg.split("-"))
    bits = {"bit-none": 0}.get(case, 1 << int(arg) if kind == "bit" and arg != "none" else GUI_COMMAND)
    if case == "to-vram-bits":
        bits = 0
    if kind == "bit" and arg.isdigit() and int(arg) > 22 and not {"bit-21", "bit-22"} <= count_ends:
        t.skip("bits 21 and 22 haven't been shown to be no part of the count in this run")
    span = (count + 67) & ~3
    source = random_bytes(t, span)
    with Memory(t, "all" if case == "force" else "none") as m:
        card = m.card
        memory = m.base + PLAIN
        if kind == "to":                        # the other way round
            before = random_bytes(t, span)
            t.rig.write_block(memory, source)
            t.rig.write_block(card.vram + SOURCE, before)
            descriptors(m, [(SOURCE, memory, bits | END | count)])
            gui(t, m, trigger=0)
            into_vram = compare(source, before, t.rig.read_block(card.vram + SOURCE, span))
            t.result("VRAM", into_vram)
            t.result("memory", compare(before, source, t.rig.read_block(memory, span)))
            return
        t.rig.write_block(card.vram + SOURCE, source)
        before = bytes(span) if count > 1 << 16 else random_bytes(t, span)
        t.rig.write_block(memory, before)
        if case == "list":
            descriptors(m, [(SOURCE, memory, bits | 1024), (SOURCE + 1024, memory + 2048, bits | 1024),
                            (SOURCE + 2048, memory + 1024, bits | END | 512)])
            expected = source[:1024] + source[2048:2560] + before[1536:2048] + source[1024:2048] + before[3072:]
        else:
            descriptors(m, [(SOURCE + down, memory + up, bits | END | count)])
            expected = before[:up] + source[down:down + count] + before[up + count:]
        beyond = random_bytes(t, 4096)          # behind it, to see whether the count was taken as longer
        t.rig.write_block(memory + span, beyond)
        t.rig.write_block(card.vram + SOURCE + span, random_bytes(t, 4096))
        gui(t, m, settle_us=2000 + count // 10)
        after = t.rig.read_block(memory, span)
        if beyond == m.plain(PLAIN + span, 4096):
            count_ends.add(case)
        else:
            t.result("wrote more than the count's low 21 bits", True)
        t.result("memory", compare(source, before, after), as_asked=after == expected)
        if after != expected:
            t.result("source", source[:64], got=after[:64])
        t.result("descriptor", list(struct.unpack("<4I", m.plain(DESCRIPTORS, 16))))
        if case in ("osx", "list", "force") or kind == "size" and count % 4 == 0 and count <= 4096:
            t.check("memory", expected, after)


# ------------------------------------------------------------ drawing with the PC's memory

SIDE = T.SIZE                           # 64 pixels, 32 bpp, 256 bytes a row: four pages
BYTES = 4 * SIDE * SIDE
THERE = 0xC0000                         # in the GART's window, clear of the 3D suite's Z buffer in VRAM


def surface(offset, pitch=SIDE):
    """SRC/DST_PITCH_OFFSET."""
    return pitch // 8 << 21 | offset >> 5


def copy(source, target, w=SIDE, h=SIDE, pitch=SIDE):
    """Register writes for a 32 bpp copy from one card address to another."""
    flags = R.GMC_DEFAULT_FLAGS | R.GMC_SRC_PITCH_OFFSET_CNTL | R.GMC_DST_PITCH_OFFSET_CNTL
    return [(R.DP_GUI_MASTER_CNTL, R.gmc(6, brush=R.BRUSH_NONE, rop=R.ROP_SRCCOPY, flags=flags)),
            (R.SRC_PITCH_OFFSET, surface(source, pitch)), (R.DST_PITCH_OFFSET, surface(target, pitch)),
            (R.DP_CNTL, R.DST_X_LEFT_TO_RIGHT | R.DST_Y_TOP_TO_BOTTOM),
            (R.SRC_Y_X, 0), (R.DST_Y_X, 0), (R.DST_WIDTH_HEIGHT, w << 16 | h)]


def fill(address, w, h, colour):
    flags = R.GMC_DEFAULT_FLAGS | R.GMC_DST_PITCH_OFFSET_CNTL
    return [(R.DP_GUI_MASTER_CNTL, R.gmc(6, flags=flags)), (R.DST_PITCH_OFFSET, surface(address)),
            (R.DP_BRUSH_FRGD_CLR, colour), (R.DST_Y_X, 0), (R.DST_WIDTH_HEIGHT, w << 16 | h)]


PLACES = ("GART", "AGP_BASE", "VRAM")     # where something could be fetched from, for an offset in the GART's window


def put(m, offset, things):
    """A different thing in each of PLACES."""
    m.write(offset, things[0])
    m.rig.write_block(m.base + offset, things[1])
    m.rig.write_block(m.card.vram + offset, things[2])


def which(got, things):
    return next((place for place, x in zip(PLACES, things) if x == got), "none of them")


@test(requires=RAGE128_GL, needs_dma=True, cases=["probe"] + [f"from-{n}" for n in FORCE], seed=1)
def r128_bm_blit(t, case):
    """By register writes, the CCE off. from-*: which memory a copy from the GART's window reads, with each of the
    force-to-PCI bits."""
    kind, _, arg = case.partition("-")
    things = [random_bytes(t, BYTES) for _ in PLACES]
    with Memory(t, arg or "none") as m:
        card = m.card
        if case == "probe":
            _, offset = zero_in_both(t, m)
            m.write(offset, dwords([0xABCD1234, 0x5678ABCD]))
            t.rig.write_block(card.vram + offset, dwords([0xABCD1234, 0x5678ABCD]))
            writes = fill(WINDOW | offset, 1, 1, 0)
        else:
            put(m, THERE, things)
            t.rig.write_block(card.vram, random_bytes(t, BYTES))
            writes = copy(WINDOW | THERE, 0)
        with t.rig.batch() as b:
            card.queue_writes(b, card.default_state(6, SIDE))
            card.queue_writes(b, writes)
        card.finish()
        if case == "probe":
            t.result("the zero went to", [place for place, got in (("GART", m.read(offset, 4)),
                                                                   ("VRAM", t.rig.read_block(card.vram + offset, 4)))
                                          if got == bytes(4)])
        else:
            t.result("read from", which(t.rig.read_block(card.vram, BYTES), things))


def feed(t, card, packets):
    """A list of packets through mode 7's 64-entry FIFO, 32 dwords at a time."""
    stream = [d for p in packets for d in p]
    stream = C.padded(stream)
    for at in range(0, len(stream), 32):
        with t.rig.batch() as b:
            b.poll(card.regs + C.PM4_STAT, 0xFFF, 64, 200_000)
            for i, value in enumerate(stream[at:at + 32]):
                b.write32(card.regs + C.FIFO_WINDOW + 4 * (i & 1), value & 0xFFFFFFFF)


def indexed(address, fmt, count, walk, indices=(), size=None):
    """3D_RNDR_GEN_INDX_PRIM: a triangle list from a vertex buffer."""
    pairs = list(indices) + [0] * (len(indices) & 1)
    number = len(indices) if walk == 1 else count
    return C.type3(0x23, [address, count if size is None else size, fmt, number << 16 | walk << 4 | T.LIST]
                   + [a | b << 16 for a, b in zip(pairs[::2], pairs[1::2])])


@test(requires=RAGE128_GL, needs_dma=True, seed=1,
      cases=[f"{what}-{n}" for what in ("list", "low", "indexed") for n in FORCE] + ["texture-none"])
def r128_bm_3d(t, case):
    """Which memory vertices and textures come from, with each of the force-to-PCI bits. Each place has other triangles,
    or another texture; the picture is compared with the same drawn from the packet, or with the texture at the usual
    place in VRAM. low: the vertices' address without the 32 MB. No Mac driver does any of this with a PCI card.
    texture hangs the engine for good on the real card and ends in a reboot of the rig: --opt texture=1 to have it."""
    if case.startswith("texture") and not t.option("texture"):
        t.skip("hangs the engine: --opt texture=1")
    kind, _, force = case.partition("-")
    words = C.need_image(t)
    fmt = T.RHW | T.BGR | T.A | T.ST
    shapes = [T.LEFT + T.RIGHT, T.LEFT + T.LEFT, T.RIGHT + T.RIGHT]

    def triangles(shape):
        colour = [t.rng.random() for _ in range(3)]
        return [T.vertex(fmt, x, y, rhw=1.0, bgr=colour, a=1.0, st=((x + .25) / 64, (y + .25) / 64)) for x, y in shape]

    lists = [triangles(shape) for shape in shapes]
    textures = [random_bytes(t, BYTES) for _ in PLACES]
    before = random_bytes(t, BYTES)
    order = [4, 2, 0, 5, 1, 3]
    with Memory(t, force) as m:
        card = m.card
        start(m, 7, words)

        def picture(packet, **regs):
            t.rig.write_block(card.vram, before)
            feed(t, card, T.state(**regs) + [packet])
            card.finish()
            return t.rig.read_block(card.vram, BYTES)

        if kind == "texture":
            put(m, THERE, textures)
            pictures = []
            for texture in textures:
                t.rig.write_block(card.vram + T.SOURCE, texture)
                pictures.append(picture(T.draw(fmt, lists[0]), texture=T.texture(T.SOURCE)))
            got = picture(T.draw(fmt, lists[0]), texture=T.texture(WINDOW | THERE))
        else:
            pictures = [picture(T.draw(fmt, vertices)) for vertices in lists]
            data = []
            for vertices in lists:
                place = vertices
                if kind == "indexed":           # the buffer's in another order, and the indices undo it
                    place = [None] * 6
                    for i, at in enumerate(order):
                        place[at] = vertices[i]
                data.append(dwords([d for v in place for d in v]))
            put(m, THERE, data)
            address = THERE | (0 if kind == "low" else WINDOW)
            got = picture(indexed(address, fmt, 6, 1, order) if kind == "indexed" else indexed(address, fmt, 6, 2))
        t.check("the references differ", 4, len({before, *pictures}))
        t.save("picture", got)
        t.result("read from", which(got, pictures), untouched=got == before, busy=C.busy(C.status(card)))


# ------------------------------------------------------------ waiting and timing

WAIT_UNTIL = 0x1720


@test(requires=RAGE128_GL, needs_dma=True, cases=[0] + [1 << n for n in range(4, 10)], seed=1)
def r128_bm_wait(t, value):
    """WAIT_UNTIL and a scratch write behind it, sent while 256 KB of GUI DMA are on their way: is the DMA still going when
    the write gets through? The manual has bit 9 for GUI DMA, and 4-8 for the video port's and the capture's."""
    words = C.need_image(t)
    total = 0x40000
    with Memory(t, "none") as m:
        card = m.card
        descriptors(m, [(SOURCE, m.base + PLAIN, GUI_COMMAND | END | total)])
        start(m, 7, words)
        packets = C.padded(C.type0(WAIT_UNTIL, [value]) + scratch_packet(0, [0x600D]))
        with t.rig.batch() as b:
            b.write32(card.regs + BM_GUI_TABLE, m.base + DESCRIPTORS | 1)
            for i, d in enumerate(packets):
                b.write32(card.regs + C.FIFO_WINDOW + 4 * (i & 1), d)
            looks = []
            for _ in range(60):
                b.delay(100)
                looks.append((b.read32(card.regs + BM_QUEUE_STATUS), b.read32(card.regs + C.SCRATCH[0])))
        seen = [(bool(q.value & BM_BUSY), s.value == 0x600D) for q, s in looks]
        t.result("waits for GUI DMA", not any(busy and through for busy, through in seen),
                 busy_looks=sum(busy for busy, _ in seen), through_at=next((i for i, x in enumerate(seen) if x[1]), None))


def lines_taken(t, card, queue, times=12):
    """How many lines of 31.8 us what queue(b) sends takes, up to its last poll: every try."""
    lines = (card.r(CRTC_V_TOTAL_DISP) & 0x7FF) + 1
    took = []
    for _ in range(times):
        with t.rig.batch() as b:
            got = [b.read32(card.regs + r) for r in (CRTC_CRNT_FRAME, CRTC_VLINE_CRNT_VLINE)]
            queue(b)
            got += [b.read32(card.regs + r) for r in (CRTC_CRNT_FRAME, CRTC_VLINE_CRNT_VLINE)]
        at = [(got[i].value & 0x1FFFFF) * lines + ((got[i + 1].value >> 16 & 0x7FF) + 1) % lines for i in (0, 2)]
        took.append(at[1] - at[0])
    return took


TIMES = ["gui-4K", "gui-64K", "gui-1M", "gui-1M-in-4K", "gui-up-1M", "indirect-nop", "indirect-writes"]


@test(requires=RAGE128_GL, needs_dma=True, cases=TIMES, seed=1)
def r128_bm_time(t, case):
    """The shortest of twelve, as the rig's own pauses make some longer. Indirect buffers are 64 KB."""
    kind = case.split("-")[0]
    words = C.need_image(t) if kind == "indirect" else None
    with Memory(t, "none" if kind == "gui" else "all") as m:
        card, regs = m.card, m.card.regs
        scratch = regs + C.SCRATCH[0]
        if kind == "gui":
            total = {"gui-4K": 4096, "gui-64K": 65536}.get(case, 1 << 20)
            each = 4096 if case == "gui-1M-in-4K" else total
            descriptors(m, [(SOURCE + at, m.base + PLAIN + at, GUI_COMMAND | each | (END if at + each == total else 0))
                            for at in range(0, total, each)])

            def queue(b):
                b.write32(regs + BM_GUI_TABLE, m.base + DESCRIPTORS | (0 if "up" in case else 1))
                b.poll(regs + BM_QUEUE_STATUS, BM_BUSY, 0, 500_000)
        else:
            total = 65536
            body = [0] * 16381
            if case == "indirect-nop":
                buffer = C.type3(0x10, body) + scratch_packet(0, [0x600D])
            else:
                buffer = C.type0(C.SCRATCH[1], body, one_reg=True) + scratch_packet(0, [0x600D])
            m.write(THERE, dwords(buffer))
            start(m, 7, words)
            packets = C.padded(scratch_packet(0, [0]) + fire(THERE, len(buffer)))

            def queue(b):
                for i, d in enumerate(packets):
                    b.write32(regs + C.FIFO_WINDOW + 4 * (i & 1), d)
                b.delay(20)
                b.poll(scratch, 0xFFFFFFFF, 0x600D, 500_000)
        took = lines_taken(t, card, queue)
        best = min(took)
        t.result("lines", took, best_us=round(best * 31.777, 1), mb_per_s=round(total / best / 31.777, 1) if best else None)
