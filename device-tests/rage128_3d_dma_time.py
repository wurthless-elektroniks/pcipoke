"""Rage 128 GL: how long a game's whole picture takes when the card fetches it from the PC's memory by itself, as it does in a Mac.

r128_time_scene (rage128_3d_time.py) sends a picture through the FIFO by PIO, which makes texture uploads several times slower than
they are in a game. Here everything is in indirect buffers in the reserved memory, cut where the Mac's driver cut them, and all the PC
does is fire them. They're queued behind a WAIT_UNTIL for a raster line, so the PC has no part in the time at all.

  r128_time_dma     --opt scenes=NAME,NAME for captures whose names start with one of these, or the ones in SCENES. Four times for each:
                      whole            the picture as it is
                      no uploads       without its HOSTDATA_BLT packets
                      uploads          nothing but those
                      bus              as many dwords in buffers of the same sizes, but writes to a scratch register: the bus alone. NOPs won't do:
                                       they never get to the engine, so the wait doesn't hold them, and they're gone before the clock starts
                                       (run 20261231-084225)
  r128_dma_picture  the same picture drawn in different ways, each compared with MAME's and saved. Scenes: --opt scenes=, or PICTURES.
                      pio              as rage128_scenes.py does it: the FIFO, mode 1
                      pio-3            the same through mode 3's FIFO, bus mastering on
                      dma-3            as r128_time_dma: all the buffers queued at once
                      dma-3-each       a buffer at a time, the engine idle in between
                      dma-7-each       that in the Mac's mode
                      dma-3-in-order   dma-3 with the pages behind the GART in order, not shuffled

Findings (run 20261231-085438):

  - Uploads and the rest add up: the engine stands still until an upload's data is there. Uploads go at 77 to 83 MB/s, as fast as the bus alone.
  - State and vertices arrive while the engine draws. Vertices only show in small triangles, which take as long as their vertices do: 6 clocks a dword by PIO
    (rage128_3d_time.py, r128_time_shape), about 3 fetched. Best for five Nanosaur pictures: 3 to 3.5 (run 20261231-090321 has four of them).
  - All six ways give the same picture (run 20261231-084959): fetching changes nothing, nor does the CCE's mode or the order of the pages.
  - Run 20261231-084225 had all its pictures wrong, since VRAM didn't hold what was written to it on that boot (20261231-084909 is on the same one and
    says so). Hence the reboot first, and VRAM is read back before the pictures.

Logged, not judged, except that everything ran and that the picture is the one MAME drew. tools/rage128_time_report.py RUN makes a table.

How to read it: if the engine and the bus work side by side, "whole" is about the longer of "no uploads" and "bus"; if the engine stands
still during uploads, it's "no uploads" and "uploads" added up.

The rig's PCI runs at 33 MHz. So should a Mac's 66 MHz slot with this card in it, whose PCI status says it can't do 66 MHz.

It needs the reserved memory (memmap=, see SETUP.md), captures (rage128_scenes.py) and the CCE's microcode (rage128_cce_pio.py).
"""
import copy
import importlib.util
import os
import zlib

from pcipoke.testing import test


def _sibling(name):
    path = os.path.join(os.path.dirname(os.path.abspath(__file__)), name + ".py")
    spec = importlib.util.spec_from_file_location(f"pcipoke_dt_{name}", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


C = _sibling("_rage128_cce")
R = C.R
B = C.models_from("rage128_bm")         # the GART and indirect buffers
T = C.models_from("rage128_3d_time")    # the clock
G = T.G                                 # captures
cap = G.cap
REGISTER_NAMES = B.REGISTER_NAMES       # for tools/compare.py
RAGE128_GL = C.RAGE128_GL

# Mode 3 has the longest PIO FIFO of those that take indirect buffers: all of a picture's have to fit, or the PC would have to
# keep up. Mac OS 9 uses mode 7, with half of it. This copy of the module is ours alone.
T.MODE, T.DEPTH = 3, C.PIO_MODES[3]
FIRES = (T.DEPTH - 4) // 3              # three dwords each, behind the wait
LONGEST = 0x4000                        # dwords in a buffer: the Mac's driver never sends more
HOSTDATA = 0x14
CANARY, SPARE, RAN = C.SCRATCH[0], C.SCRATCH[1], 0x600D600D
STATE, PICTURE = 0, 0x10000             # where the registers from before the picture and its own buffers are, behind the GART
CLOSE = 2                               # levels a colour may be off, for the dithering: it can't be repeated
SAME = .8                               # of the pixels: captures from older MAMEs are up to 12% off by themselves (nanosaur-0015's far ground). With
                                        # nothing drawn it's under .001, with bad VRAM it was .1 to .3
SCENES = ("unreal_dig_passage_0006", "unreal_dig_passage_0007", "unreal_hudtext_0002", "unreal_nyleve_0000", "unreal_vortex_0003",
          "unreal_flyby_0031", "nanosaur-0010")
PICTURES = ("nanosaur-0010", "unreal_dig_passage_0006")         # without and with uploads
WAYS = ("pio", "pio-3", "dma-3", "dma-3-each", "dma-7-each", "dma-3-in-order")


def setup(t):
    """Nothing: every case sets itself up and leaves bus mastering off."""


# ------------------------------------------------------------ from a capture to buffers

def packets(stream):
    """Whole packets."""
    at = 0
    while at < len(stream):
        head = stream[at]
        n = 1 + {0: (head >> 16 & 0x3FFF) + 1, 1: 2, 2: 0, 3: (head >> 16 & 0x3FFF) + 1}[head >> 30]
        yield stream[at:at + n]
        at += n


def is_upload(packet):
    return packet[0] >> 30 == 3 and packet[0] >> 8 & 0x7F == HOSTDATA


def driver_buffers(c, swaps):
    """The picture as [[packet, ...], ...], a list for each buffer the driver fired. None if the CPU writes to VRAM in between."""
    parts = [[]]
    for r in c.records:
        if r[0] in (cap.REG, cap.CREG) and r[1] == B.PM4_IW_INDOFF:
            parts.append([])
        parts[-1].append(r)
    state, out = len(G.first_state(c)), []
    for records in parts:
        part = copy.copy(c)
        part.records = records
        todo = G.steps(part, swaps)
        if any(kind == "vram" for kind, _ in todo):
            return None
        out.append(list(packets(todo[0][1][state:])))
    return [p for p in out if p]


def fitted(buffers):
    """The same with none longer than LONGEST and no more than FIRES of them, joining neighbours, the shortest pair first."""
    out = []
    for buffer in buffers:
        out.append([])
        length = 0
        for p in buffer:
            if length + len(p) > LONGEST - 2 and out[-1]:       # a canary or a filler may follow
                out.append([])
                length = 0
            out[-1].append(p)
            length += len(p)
    sizes = [sum(map(len, b)) for b in out]
    while len(out) > FIRES:
        i = min(range(len(out) - 1), key=lambda k: sizes[k] + sizes[k + 1])
        if sizes[i] + sizes[i + 1] > LONGEST - 2:
            return None
        out[i:i + 2], sizes[i:i + 2] = [out[i] + out[i + 1]], [sizes[i] + sizes[i + 1]]
    return out


def idle_writes(length):
    """As many dwords that do nothing, but have to wait their turn in the engine's queue."""
    return C.type0(SPARE, [0] * (length - 1), one_reg=True) if length > 1 else C.type2() * length


def variants(buffers):
    """{name: [dwords of each buffer]}"""
    def flat(wanted):
        return [f for f in ([d for p in b if wanted(p) for d in p] for b in buffers) if f]

    whole = flat(lambda p: True)
    return {"whole": whole, "no uploads": flat(lambda p: not is_upload(p)), "uploads": flat(is_upload), "bus": [idle_writes(len(b)) for b in whole]}


# ------------------------------------------------------------ the card

class Timer(T.Timer):
    """Only the packets that fire indirect buffers go through the FIFO. Done is when the last one's canary is there and the engine is idle.
    state: fires the registers from before the picture, which are set each time."""
    expected, state = None, ()

    def feed(self, b, dwords):
        """Whole packets only: one that's cut would sit in the FIFO, and it would never be empty."""
        for at in range(0, len(dwords), T.DEPTH):
            b.poll(self.card.regs + C.PM4_STAT, 0xFFF, T.DEPTH, T.LIMIT_US)
            self.put(b, dwords[at:at + T.DEPTH])

    def idle(self, b):
        if self.expected is not None:
            b.poll(self.card.regs + CANARY, 0xFFFFFFFF, self.expected, T.LIMIT_US)
        super().idle(b)

    def cleared(self):
        self.expected = None
        self.do(C.type0(CANARY, [0]))
        self.expected = RAN

    def once(self, dwords):
        self.run(self.state)
        self.cleared()
        try:
            return super().once(dwords)
        finally:
            self.expected = None

    def run(self, dwords):
        """Without a clock."""
        self.cleared()
        try:
            self.do(dwords)
        finally:
            self.expected = None


def load(t, m, buffers, offset=PICTURE, each=False):
    """Put the buffers behind the GART, each at the start of a page, and return the packets that fire them. The last one ends with the canary, or
    each does."""
    fires = []
    buffers = [list(b) for b in buffers] or [[]]
    for buffer in buffers if each else buffers[-1:]:
        buffer += C.type0(CANARY, [RAN])
    for buffer in buffers:
        buffer = C.padded(buffer)
        data = B.dwords([d & 0xFFFFFFFF for d in buffer])
        if offset + len(data) > B.PAGES * B.PAGE:
            t.skip(f"it's longer than the {B.PAGES * B.PAGE >> 20} MB set aside for it")
        m.write(offset, data)
        fires += B.fire(offset, len(buffer))
        offset += -(-len(data) // B.PAGE) * B.PAGE
    return C.padded(fires)


def share_close(c, surface, rows, columns, got):
    """The share of a colour surface's pixels that are within CLOSE levels of MAME's."""
    offset, pitch, code, _ = surface
    size = cap.FORMATS[code][1]
    fields = {3: ((0, 31), (5, 31), (10, 31)), 4: ((0, 31), (5, 63), (11, 31)), 6: ((0, 255), (8, 255), (16, 255))}[code]
    close = 0
    for y in range(rows):
        at = y * pitch * size
        mine, card = c.images[cap.AT_END][offset + at:offset + at + columns * size], got[at:at + columns * size]
        if mine == card:
            close += columns
            continue
        for x in range(0, columns * size, size):
            a, b = (int.from_bytes(line[x:x + size], "little") for line in (mine, card))
            close += a == b or all(abs((a >> s & k) - (b >> s & k)) <= CLOSE for s, k in fields)
    return close / (rows * columns)


def scene(t, case):
    """(capture, tile swaps, the driver's buffers, the ones to send)."""
    c = cap.Capture(os.path.join(G.SCENES, case + ".r128cap"))
    why = G.not_handled(c)
    if why:
        t.skip(why)
    swaps = cap.tile_swaps(c)
    fired = driver_buffers(c, swaps)
    if fired is None:
        t.skip("the CPU writes to VRAM in it")
    buffers = fitted(fired)
    if buffers is None:
        t.skip(f"it doesn't fit in {FIRES} buffers")
    return c, swaps, fired, buffers


def fill(t, card, c, swaps):
    """VRAM as it was before the picture, but with the 3D surfaces inverted: the picture before is much the same, so one that never got drawn would
    look right. Read back, too."""
    G.held.clear()
    G.fill(t, card, cap.swap_tiles(cap.inverted(c), swaps))


def look(t, card, c):
    """Compare the picture with MAME's, and save it."""
    surface, rows, columns = next((s, h, w) for _, s, z, h, w in reversed(cap.surfaces(c)) if not z)
    if surface[3] or surface[2] not in (3, 4, 6):
        t.result("picture", "not compared: tiled, or a format that isn't handled")
        return
    got = t.rig.read_block(card.vram + surface[0], rows * surface[1] * cap.FORMATS[surface[2]][1], 4)
    share = share_close(c, surface, rows, columns, got)
    t.save("picture.zlib", zlib.compress(got, 3))
    t.result("picture", share)
    t.check("the picture is MAME's", True, share >= SAME, inputs={"share of pixels": share})


def picture_cases(t):
    asked = t.option("scenes")
    return [f"{n}-{way}" for n in G.NAMES if (n.startswith(tuple(asked.split(","))) if asked else n in PICTURES) for way in WAYS]


@test(requires=RAGE128_GL, needs_dma=True, cases=picture_cases, reboot="test", seed=1)
def r128_dma_picture(t, case):
    way = max((w for w in WAYS if case.endswith("-" + w)), key=len)
    name = case[:-len(way) - 1]
    c, swaps, _, buffers = scene(t, name)
    state = G.first_state(c)
    if way == "pio":
        G.held.clear()
        card = R.card_for(t)
        G.play(t, card, cap.swap_tiles(cap.inverted(c), swaps), G.steps(c, swaps))
        look(t, card, c)
        return
    m = B.Memory(t, "pm4")
    if way.endswith("in-order"):
        # The CCE keeps the last page's translation, which must not be the first one a case with another order fetches: that's always the state's
        m.table[:B.PAGES] = [m.base + B.MAPPED + B.PAGE * i for i in range(B.PAGES)]
    before = T.MODE, T.DEPTH, G.MODE
    with m:
        try:
            if way == "pio-3":
                G.MODE = 3
                G.play(t, m.card, cap.swap_tiles(cap.inverted(c), swaps), G.steps(c, swaps))
            else:
                T.MODE = int(way.split("-")[1])
                T.DEPTH = C.PIO_MODES[T.MODE]
                fill(t, m.card, c, swaps)
                set_up = load(t, m, [state], STATE)
                each = way.endswith("each")
                fires = load(t, m, variants(buffers)["whole"], each=each)
                with Timer(t) as timer:
                    timer.run(set_up)
                    for at in range(0, len(buffers) * 3, 3) if each else ():
                        timer.run(C.padded(fires[at:at + 3]))
                    if not each:
                        timer.run(fires)
        finally:
            T.MODE, T.DEPTH, G.MODE = before
        look(t, m.card, c)


@test(requires=RAGE128_GL, needs_dma=True, cases=G.NAMES or ["none"], reboot="test", seed=1)
def r128_time_dma(t, case):
    """First the picture once, and a look at it. Then the times, the registers from before the picture set each time.
    From the second go on, a texture that an upload replaced is the later one, which changes texels but not what there is to do."""
    asked = t.option("scenes")
    if not G.NAMES or not (case.startswith(tuple(asked.split(","))) if asked else case in SCENES):
        t.skip("not asked for")
    c, swaps, fired, buffers = scene(t, case)
    state, jobs = G.first_state(c), variants(buffers)
    uploads = [p for b in buffers for p in b if is_upload(p)]
    t.result("scene", {"draws": c.draw_count, "dwords": sum(map(len, jobs["whole"])), "uploads": len(uploads), "upload dwords": sum(map(len, uploads)),
                       "the driver's buffers": len(fired), "buffers": len(buffers)})
    with B.Memory(t, "pm4") as m:
        fill(t, m.card, c, swaps)
        set_up = load(t, m, [state], STATE)
        with Timer(t) as timer:
            timer.run(set_up)
            timer.run(load(t, m, jobs["whole"]))
        look(t, m.card, c)
        times = {}
        with Timer(t) as timer:
            timer.state = set_up
            for name, job in jobs.items():
                fires = load(t, m, job)
                lines = timer.lines(fires)
                size = sum(map(len, job))
                ms = (lines + .5) * timer.line_us / 1000
                times[name] = {"ms": ms, "lines": lines, "dwords": size, "buffers": len(job), "MB/s": size * 4 / ms / 1000}
        t.result("time", times)
