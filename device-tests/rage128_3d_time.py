"""Rage 128 GL 3D: how long drawing takes.

  r128_time_clocks   the PLL registers and what they make the clocks, and how fast the CCE takes dwords
  r128_time_fill     pixels a second: 640x480 rectangles in the modes games use, one thing changed at a time
  r128_time_shape    what a triangle costs besides its pixels: strips of small ones
  r128_time_line     what lines and points cost
  r128_time_state    what a register write between two rectangles costs
  r128_time_change   the same for what Mac OS 9 writes before every draw, and to change the texture or the mode
  r128_time_2d       clears, copies and the scaler
  r128_time_scene    whole pictures that games drew in MAME (see rage128_scenes.py): --opt scenes=NAME,NAME, or the ones in SCENES

Everything is logged and nothing judged, except that something was drawn. tools/rage128_time_report.py RUN makes tables.

Found on a Mac Rage 128 GL (engine 90 MHz, memory 100 MHz): two pixels a clock, about one with a bilinear texture or with colour factors in the blending;
30 clocks a triangle at least, 67 with texture, Z and fog; 70 to 80 for a TEX_CNTL_C write, 230 for Mac OS 9's change of texture or mode.

The clock is the raster: 31.8 us a line in the 640x480 mode the Open Firmware set-up leaves running. The drawing is queued behind a
WAIT_UNTIL for a line and goes off when the raster gets there; the time is the lines from there until the engine is idle. The
agent isn't alone on the rig and loses the CPU for 4 ms at a time, which makes a reading late but never early, so
each one is repeated until the earliest has come up three times.

Two ways to get below a line: long jobs, drawn once and several times, whose difference leaves out what's only paid once; or, for
what has to fit in the FIFO (packets go in by PIO, which is slower than the engine), a rectangle in front that's
made longer in sixteen steps of 1/16 line. The mean of the sixteen readings then moves with the time, not in whole lines.

Packets go in in PIO mode 1, whose FIFO holds the most. The display takes some of the memory's time too, but at 8 bpp only 25 MB/s.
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


C = _sibling("_rage128_cce")
S = C.models_from("rage128_3d_tri")
W = C.models_from("rage128_wait_until")
G = C.models_from("rage128_scenes")
R, P = S.R, S.P
REGISTER_NAMES = S.REGISTER_NAMES       # for tools/compare.py
RAGE128_GL = C.RAGE128_GL

MODE, DEPTH = 1, 192
WIDTH, HEIGHT = 640, 480
COLOUR_AT, Z_AT, TEX_AT, TEX2_AT, SOURCE_AT = 0, 0x200000, 0x400000, 0x480000, 0x600000
START_LINE = 60                         # where the drawing goes off
ENOUGH = 400                            # lines a repeated job should take
MOST = 24                               # repeats
FEED = 128                              # dwords sent whenever that many entries are free
LIMIT_US = 400_000
TRIES, AGREE = 60, 3
PHASES = 16
TILED = 0xC0000000                      # texture offsets
CRYSTAL = 29.498                        # MHz
PIECES = 150                            # of a scene, at most
SCENES = ("nanosaur-0001", "nanosaur-0010", "nanosaur-0021", "unreal_nyleve_0005", "unreal_nyleve_0007", "unreal_vortex_0003", "unreal_flyby_0002",
          "unreal_flyby_0008", "unreal_flyby_0031")


def setup(t):
    """Nothing: every case starts from stop()."""


# ------------------------------------------------------------ the clock

class Timer:
    """The CCE started with the raster window set, and the time jobs take."""

    def __init__(self, t, memory=()):
        """memory: (address, bytes) to put into VRAM first."""
        self.t, self.sent = t, 0
        words = C.need_image(t)
        self.card = card = R.card_for(t)
        C.stop(t, card)
        self.saved = [(reg, card.r(reg)) for reg in (W.CRTC_GUI_TRIG_VLINE,)]
        C.write_ucode(card, words)
        card.engine_reset()
        for at, data in memory:
            t.rig.write_block(card.vram + at, data, 4)
        with t.rig.batch() as b:
            card.queue_writes(b, card.default_state(6, WIDTH, 0))
            card.wait_idle(b)
        card.w(W.CRTC_GUI_TRIG_VLINE, W.window(START_LINE, START_LINE + 4))
        self.raster = W.Raster(t, card)
        self.line_us = line_us(card)
        C.start(card, MODE)

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.t.rig.delay(2 * W.FRAME_US)                        # lets a wait end
        C.stop(self.t, self.card)
        self.card.w(*self.saved[0])
        if exc[0] is None:
            self.card.finish()

    def put(self, b, dwords):
        """The FIFO's window is as long as the FIFO, and any dword in it will do whose place is as even or odd as the stream's."""
        for at in range(0, len(dwords), FEED):
            part = dwords[at:at + FEED]
            b.write_block(self.card.regs + C.FIFO_WINDOW + 4 * (self.sent & 1), struct.pack(f"<{len(part)}I", *(v & 0xFFFFFFFF for v in part)), 4)
            self.sent += len(part)

    def feed(self, b, dwords):
        """Dwords as the FIFO has room: bit 7 of the free count is set from 128 entries up, all 192 included."""
        for at in range(0, len(dwords), FEED):
            b.poll(self.card.regs + C.PM4_STAT, 0x80, 0x80, LIMIT_US)
            self.put(b, dwords[at:at + FEED])

    def idle(self, b):
        b.poll(self.card.regs + C.PM4_STAT, C.PM4_BUSY_BITS | 0xFFF, DEPTH, LIMIT_US)
        self.card.wait_idle(b, LIMIT_US)

    def do(self, dwords):
        """Without a clock: state, or a first picture."""
        with self.t.rig.batch() as b:
            self.feed(b, dwords)
            b.delay(20)
            self.idle(b)

    def once(self, dwords):
        """Lines from START_LINE until the engine is idle again, or None if the raster got there before all that fits was in the FIFO."""
        stream = C.type0(W.WAIT_UNTIL, [W.RISE]) + list(dwords)
        with self.t.rig.batch() as b:
            b.delay(self.t.rng.randrange(1, 8000))              # out of step with the pauses
            first = W.Stamp(self.card, b)
            self.put(b, stream[:DEPTH])
            ready = W.Stamp(self.card, b)
            self.feed(b, stream[DEPTH:])
            self.idle(b)
            last = W.Stamp(self.card, b)
        first, ready, last = (s.at(self.raster) for s in (first, ready, last))
        start = first + (START_LINE - self.raster.line(first)) % self.raster.total
        return last - start if ready < start - 1 else None

    def lines(self, dwords, agree=AGREE, before=(), slack=1):
        """The earliest time that keeps coming up, to within slack lines. before: sent first each time, untimed."""
        seen = []
        for _ in range(TRIES):
            if before:
                self.do(before)
            got = self.once(dwords)
            if got is not None:
                seen.append(got)
                if sum(v <= min(seen) + slack for v in seen) >= agree:
                    return min(seen)
        if not seen:
            raise RuntimeError(f"the raster was never where it had to be in {TRIES} tries")
        self.t.note("the earliest time came up too few times: it may be late")
        return min(seen)

    def each(self, job):
        """Microseconds one more of a long job takes, and what that was worked out from."""
        one = self.lines(job)
        times = min(max(ENOUGH // max(one, 1) + 2, 3), MOST)
        many = self.lines(job * times)
        return (many - one) / (times - 1) * self.line_us, {"once": one, "times": times, "all": many}

    def fine(self, front, job, phases=PHASES):
        """Mean lines for something short, over that many lengths of the rectangle in front."""
        return sum(self.lines(front(i) + job, slack=0) for i in range(phases)) / phases


def line_us(card):
    """One raster line, from the pixel clock's PLL and the CRTC. The firmware uses divider 0."""
    div, ref = card.pll_r(4), card.pll_r(3) & 0x3FF
    post = {0: 1, 1: 2, 2: 4, 3: 8, 4: 3, 6: 6, 7: 12}[div >> 16 & 7]
    return ((card.r(0x0200) & 0x1FF) + 1) * 8 / (CRYSTAL * (div & 0x7FF) / ref / post)


# ------------------------------------------------------------ states

PLAIN = {"bpp": 16}
GAME = {"bpp": 16, "z": "write", "zbits": 16, "ztile": True, "tex": "linear", "ttile": True, "fog": True, "dither": True}   # Nanosaur's; Unreal's without fog
BLENDS = {"alpha": 0x54, "dst-src": 0x28, "one-invsrc": 0x31}
MODULATE = 0x0418D043


def vertex_format(o):
    return (S.BGR | S.A if o.get("shade", "gouraud") == "gouraud" else 0) | (S.RHW | S.ST if o.get("tex") else 0) | (S.SPEC_F if o.get("fog") else 0) \
        | (S.SPEC_BGR if o.get("specular") else 0) | (S.ST2 | S.RHW2 if o.get("tex2") else 0)


def state(o, constant=0xFF406080):
    """Type 0 packets for a mode: see FILL for the names."""
    bpp, tex = o["bpp"], o.get("tex")
    cntl = S.TEX_CNTL | {None: 0, "write": 3, "test": 1, "reject": 3, "always": 3}[o.get("z")] | (1 << 4 if tex else 0) | (1 << 5 if o.get("tex2") else 0)
    cntl |= (1 << 7 if o.get("fog") else 0) | (1 << 8 if o.get("dither") else 0) | (1 << 9 if o.get("blend") else 0) \
        | (1 << 11 if o.get("specular") else 0) | (1 << 13 if o.get("mask") else 0)
    regs = {
        "DST_PITCH_OFFSET_C": P.pitch_offset(COLOUR_AT, WIDTH) | (1 << 31 if o.get("ctile") else 0),
        "DP_GUI_MASTER_CNTL_C": S.GMC_3D & ~0xF00 | (6 if bpp == 32 else 3) << 8, "SC_BOTTOM_RIGHT_C": P.pair(HEIGHT - 1, WIDTH - 1),
        "Z_OFFSET_C": Z_AT, "Z_PITCH_C": WIDTH // 8 | (1 << 16 if o.get("ztile") else 0),
        "Z_STEN_CNTL_C": 7 << 12 | {"reject": 1, "always": 7}.get(o.get("z"), 2) << 4 | (1 << 1 if o.get("zbits") == 24 else 0),
        "TEX_CNTL_C": cntl, "MISC_3D": S.MISC & ~0xFF0000 | BLENDS.get(o.get("blend"), 1) << 16,
    }
    units = None
    if tex:
        fmt, size = {"1555": 3, "565": 4, "8888": 6, "4444": 15}[o.get("tfmt", "1555")], o.get("tsize", 8)
        mips = tex == "trilinear"
        filters = {"nearest": 0, "linear": 1 << 1 | 1 << 4, "trilinear": 5 << 1 | 1 << 4}[tex] | (0 if mips else 1 << 7)
        flag = TILED if o.get("ttile") else 0
        units = S.texture(TEX_AT | flag, size=size, least=0 if mips else size, datatype=fmt)
        units.update({S.PRIM_TEX_CNTL_C: fmt << 16 | filters, S.PRIM_TEXTURE_COMBINE_CNTL_C: MODULATE})
        if mips:                                                # largest first, one behind the other
            at = TEX_AT
            for slot in range(size, -1, -1):
                units[S.PRIM_TEX_0_OFFSET_C + 4 * slot] = at
                at += max((4 if fmt == 6 else 2) << 2 * slot, 64)
            regs["TEX_CNTL_C"] = cntl & 0xFFFFFF
        if o.get("tex2"):
            units.update({S.SEC_TEX_CNTL_C: fmt << 16 | filters | 1, S.SEC_TEX_COMBINE_CNTL_C: MODULATE})
            units.update({S.SEC_TEX_0_OFFSET_C + 4 * i: TEX2_AT | flag for i in range(11)})
    shade = {"gouraud": S.GOURAUD, "solid": S.SOLID}[o.get("shade", "gouraud")]
    return [d for p in S.state(shade, constant, units, **regs) for d in p]


def corner(o, x, y, z=.5):
    """A vertex of a picture that shows o["texels"] texels a pixel."""
    k = o.get("texels", 1) / (1 << o.get("tsize", 8))
    return S.vertex(vertex_format(o), x, y, z, rhw=1.0, bgr=(x / WIDTH, y / HEIGHT, .5), a=.7, spec_bgr=(.1, .1, .1), spec_f=.8, st=(x * k, y * k),
                    st2=(x * k, y * k), rhw2=1.0)


def rectangle(o, x=0, y=0, w=WIDTH, h=HEIGHT):
    return S.draw(vertex_format(o), [corner(o, x, y), corner(o, x + w, y), corner(o, x, y + h), corner(o, x + w, y + h)], S.STRIP)


def textures(t, o):
    """Random texels, all opaque, at both places."""
    if not o.get("tex"):
        return []
    size = (4 if o.get("tfmt") == "8888" else 2) << 2 * o.get("tsize", 8)
    data = bytearray(t.rng.randbytes(size * 2 if o["tex"] == "trilinear" else size))
    step = 4 if o.get("tfmt") == "8888" else 2
    for i in range(step - 1, len(data), step):
        data[i] |= 0x80
    return [(TEX_AT, bytes(data))] + ([(TEX2_AT, bytes(data))] if o.get("tex2") else [])


ROW = (0x5A5AA5A5).to_bytes(4, "little") * WIDTH


def rows(o):
    """Two rows of the picture whose change shows that something was drawn."""
    n = o["bpp"] // 8
    return [(COLOUR_AT + y * WIDTH * n, ROW[:WIDTH * n]) for y in (96, 400)]


def check_drawn(t, card, o):
    if not o.get("ctile"):
        for at, before in rows(o):
            now = t.rig.read_block(card.vram + at, len(before), 4)
            n = o["bpp"] // 8
            same = sum(now[i:i + n] == before[i:i + n] for i in range(0, len(before), n))
            t.check("the row was drawn", True, same < 10, inputs={"pixels left as they were": same})     # a random texel can be the same


# ------------------------------------------------------------ the tests

@test(requires=RAGE128_GL, reboot="test", cases=["pll", "nops", "registers"], seed=1)
def r128_time_clocks(t, case):
    """nops, registers: microseconds for each dword going in, type 2 packets and scratch register writes."""
    if case == "pll":
        card = R.card_for(t)
        pll = {f"{i:02x}": card.pll_r(i) for i in range(0x14)}
        t.result("PLL registers", pll)
        fb = pll["0a"]
        t.result("clocks, MHz", {"memory": round(2 * CRYSTAL * (fb >> 8 & 0xFF) / (fb & 0xFF) / 2, 2), "engine": round(2 * CRYSTAL * (fb >> 16 & 0xFF) / (fb & 0xFF) / 2, 2)},
                 note="if both are divided by 2, as PLL registers 0d and 0f are taken to say")
        t.result("line, us", line_us(card))
        t.result("memory registers", {f"{r:#06x}": card.r(r) for r in (0x0140, 0x0144, 0x0148, 0x0158, 0x02E0, 0x02E4)})
        return
    job = {"nops": C.type2() * 2000, "registers": C.type0(C.SCRATCH[1], [1]) * 1000}[case]
    with Timer(t) as timer:
        once, thrice = timer.lines(job), timer.lines(job * 3)
        t.result("time", {"us a dword": (thrice - once) * timer.line_us / 4000, "lines": [once, thrice]})


def changed(base, **options):
    return {**base, **options}


FILL = {
    # nothing but colour
    "plain-16": PLAIN, "plain-32": {"bpp": 32}, "solid-16": changed(PLAIN, shade="solid"), "solid-32": {"bpp": 32, "shade": "solid"}, "ctile-16": changed(PLAIN, ctile=True),
    "dither-16": changed(PLAIN, dither=True), "fog-16": changed(PLAIN, fog=True), "specular-16": changed(PLAIN, specular=True),
    # blending reads the picture
    **{f"blend-{b}-{n}": {"bpp": n, "blend": b} for b in BLENDS for n in (16, 32)},
    # depth
    **{f"z-{z}-{zb}-{n}": {"bpp": n, "z": z, "zbits": zb, "ztile": True} for z in ("write", "test", "reject", "always") for zb, n in ((16, 16), (24, 32))},
    "z-write-16-16-linear": changed(PLAIN, z="write", zbits=16), "z-write-24-16": changed(PLAIN, z="write", zbits=24, ztile=True),
    # texture: filter, format, layout and texels a pixel
    **{f"tex-{f}-16": changed(PLAIN, tex=f, ttile=True) for f in ("nearest", "linear")}, "tex-linear-32": {"bpp": 32, "tex": "linear", "ttile": True},
    "tex-linear-8888-32": {"bpp": 32, "tex": "linear", "ttile": True, "tfmt": "8888"}, "tex-linear-8888-16": changed(PLAIN, tex="linear", ttile=True, tfmt="8888"),
    "tex-linear-row-16": changed(PLAIN, tex="linear"),
    **{f"tex-linear-x{x}-16": changed(PLAIN, tex="linear", ttile=True, texels=k) for x, k in (("0.1", .1), ("0.5", .5), ("2", 2), ("4", 4), ("8", 8))},
    "tex-linear-32x32-16": changed(PLAIN, tex="linear", ttile=False, tsize=5), "tex-trilinear-x1.5-16": changed(PLAIN, tex="trilinear", texels=1.5),
    "tex-trilinear-x3-16": changed(PLAIN, tex="trilinear", texels=3), "tex2-linear-16": changed(PLAIN, tex="linear", ttile=True, tex2=True),
    "mask-linear-16": changed(PLAIN, tex="linear", ttile=True, mask=True),
    # what games draw with, and one thing changed
    "game": GAME, "game-no-fog": changed(GAME, fog=False), "game-no-dither": changed(GAME, dither=False), "game-no-z": changed(GAME, z=None),
    "game-reject": changed(GAME, z="reject"), "game-x0.1": changed(GAME, texels=.1), "game-x2": changed(GAME, texels=2),
    **{f"game-{b}": changed(GAME, blend=b, fog=False) for b in BLENDS}, "game-mask": changed(GAME, mask=True),
    "game-32": changed(GAME, bpp=32, zbits=24), "game-tex2": changed(GAME, tex2=True, fog=False),
    "chess": {"bpp": 32, "z": "write", "zbits": 24, "tex": "linear", "tfmt": "8888", "tsize": 7, "specular": True, "blend": "alpha"},
}


@test(requires=RAGE128_GL, cases=list(FILL), seed=1)
def r128_time_fill(t, case):
    """bpp: the picture's. z: write passes and writes, test only passes, always doesn't compare, reject fails. zbits, ztile, ttile, ctile: depth of Z,
    and what's tiled. tex: the filter; tfmt, tsize: format and log2 of the size; texels: how many a pixel moves along."""
    o = FILL[case]
    with Timer(t, textures(t, o) + rows(o)) as timer:
        if o.get("z"):
            timer.do(state(changed(o, z="always")) + rectangle(o))
        timer.do(state(o))
        us, how = timer.each(rectangle(o))
    t.result("time", {"us": us, "Mpixels/s": WIDTH * HEIGHT / us, **how})
    if o.get("z") != "reject":
        check_drawn(t, timer.card, o)


def front(o, us, line, phases=PHASES):
    """The rectangle in front: 64 rows of 32 pixels, and as many more as make 1/phases line each. us: a full picture's time; line: a line's."""
    return lambda i: rectangle(o, 0, 0, 32, 64 + round(i * line / phases / us * WIDTH * HEIGHT / 32))


MODES = {"solid": changed(PLAIN, shade="solid"), "gouraud": PLAIN, "game": GAME}
CELLS = [(1, 1), (2, 2), (4, 4), (8, 8), (16, 16), (32, 32), (32, 2), (2, 32), (8, 32), (32, 8)]


def strip(o, n, w, h):
    """n triangles of w x h / 2 pixels in one strip, along a row of cells."""
    points = [(40.25 + i // 2 * w, 40.25 + (i & 1) * h) for i in range(n + 2)]
    return S.draw(vertex_format(o), [corner(o, x, y) for x, y in points], S.STRIP)


def room(o):
    """Dwords a vertex takes, and those the FIFO has left behind the wait and the rectangle in front."""
    size = sum(n for i, n in enumerate((1, 3, 1, 1, 3, 1, 1, 2, 2, 1)) if vertex_format(o) >> i & 1) + 3
    return size, DEPTH - 2 - (3 + 4 * size)


@test(requires=RAGE128_GL, cases=[f"{m}-{w}x{h}" for m in MODES for w, h in CELLS], seed=1)
def r128_time_shape(t, case):
    """The case names the mode and the box around each triangle. The time for one more of them, from a short and a long strip."""
    mode, box = case.split("-")
    w, h = map(int, box.split("x"))
    o = MODES[mode]
    size, left = room(o)
    most = min((left - 3) // size - 2, (WIDTH - 80) // w * 2)
    few = max(most // 4, 1)
    with Timer(t, textures(t, o)) as timer:
        if o.get("z"):
            timer.do(state(changed(o, z="always")) + rectangle(o))
        timer.do(state(o))
        full, _ = timer.each(rectangle(o))
        lead = front(o, full, timer.line_us)
        short, long = (timer.fine(lead, strip(o, n, w, h)) for n in (few, most))
    us = (long - short) * timer.line_us / (most - few)
    t.result("time", {"us a triangle": us, "pixels": w * h / 2, "us for the pixels alone": w * h / 2 * full / WIDTH / HEIGHT,
                      "triangles": [few, most], "lines": [short, long]})


LINE_SHAPES = {"level-1": (1, 0), "level-8": (8, 0), "level-32": (32, 0), "level-128": (128, 0), "upright-8": (0, 8), "upright-32": (0, 32), "upright-128": (0, 128),
               "slanted-8": (8, 8), "slanted-32": (32, 32), "slanted-128": (128, 128), "point": None}


@test(requires=RAGE128_GL, cases=[f"{m}-{s}" for m in ("solid", "gouraud", "alpha") for s in LINE_SHAPES], seed=1)
def r128_time_line(t, case):
    """The case names the mode (alpha: Gouraud with source alpha blending, as for smooth lines) and the direction and length in pixels. The time for one more
    line or point, from a short and a long list."""
    mode, shape = case.split("-", 1)
    o = {"solid": MODES["solid"], "gouraud": PLAIN, "alpha": changed(PLAIN, blend="alpha")}[mode]
    size, left = room(o)
    far = LINE_SHAPES[shape]
    ends = [(0, 0)] if far is None else [(0, 0), far]
    most = (left - 3) // (size * len(ends))
    few = max(most // 4, 1)

    def job(n):
        return S.draw(vertex_format(o), [corner(o, 40.5 + 9 * (i % 40) + x, 40.5 + 3 * i + y) for i in range(n) for x, y in ends], 1 if far is None else 2)

    with Timer(t, textures(t, o)) as timer:
        timer.do(state(o))
        full, _ = timer.each(rectangle(o))
        lead = front(o, full, timer.line_us, 2 * PHASES)
        short, long = (timer.fine(lead, job(n), 2 * PHASES) for n in (few, most))
    t.result("time", {"us each": (long - short) * timer.line_us / (most - few), "pixels": max(far) if far else 1, "how many": [few, most], "lines": [short, long]})


BETWEEN = {
    "nothing": [], "scratch": C.type0(C.SCRATCH[1], [1]), "texture": C.type0(S.PRIM_TEX_0_OFFSET_C + 32, [TEX_AT | TILED]),
    "tex-cntl": "TEX_CNTL_C without the flush", "tex-cntl-flush": "with it", "blend": "MISC_3D_STATE_CNTL_REG", "z-func": "Z_STEN_CNTL_C",
    "solid-colour": C.type0(S.SOLID_COLOR, [0xFF123456]), "scissor": C.type0(S.SC_TOP_LEFT_C, [0]), "setup": C.type0(S.SETUP_CNTL, [S.SETUP | 4 << 3]),
    "gui-purge": C.type0(0x1748, [0x100]), "wait-idle": C.type0(0x171C, [0]),
}


@test(requires=RAGE128_GL, cases=[f"{m}-{b}" for m in ("solid", "textured") for b in BETWEEN], seed=1)
def r128_time_state(t, case):
    """A register written, with the value it has, before each of some small rectangles: the time for one more of both. gui-purge: PC_GUI_CTLSTAT as
    Mac OS 9 writes it before a context. wait-idle: FLUSH_7."""
    mode, between = case.split("-", 1)
    o = changed(PLAIN, shade="solid", **({"tex": "linear", "ttile": True, "z": "write", "zbits": 16, "ztile": True} if mode == "textured" else {}))
    regs = state(o)
    value = {}                                                  # what state() leaves in each register
    at = 0
    while at < len(regs):
        n = (regs[at] >> 16 & 0x3FFF) + 1
        value.update({((regs[at] & 0x7FF) + i) << 2: regs[at + 1 + i] for i in range(n)})
        at += n + 1
    extra = {"tex-cntl": C.type0(S.TEX_CNTL_C, [value[S.TEX_CNTL_C] & ~(1 << 23)]), "tex-cntl-flush": C.type0(S.TEX_CNTL_C, [value[S.TEX_CNTL_C] | 1 << 23]),
             "blend": C.type0(S.MISC_3D, [value[S.MISC_3D]]), "z-func": C.type0(S.Z_STEN_CNTL_C, [value[S.Z_STEN_CNTL_C]])}.get(between, BETWEEN[between])
    size, left = room(o)
    most = left // (3 + 4 * size + len(extra))
    few = max(most // 4, 1)
    with Timer(t, textures(t, o)) as timer:
        if o.get("z"):
            timer.do(state(changed(o, z="always")) + rectangle(o))
        timer.do(regs)
        full, _ = timer.each(rectangle(o))
        lead = front(o, full, timer.line_us)
        jobs = [[d for i in range(n) for d in list(extra) + rectangle(o, 40 + 40 * (i % 14), 60, 32, 16)] for n in (few, most)]
        short, long = (timer.fine(lead, job) for job in jobs)
    us = (long - short) * timer.line_us / (most - few)
    t.result("time", {"us each": us, "us for the pixels alone": 512 * full / WIDTH / HEIGHT, "rectangles": [few, most], "lines": [short, long]})


CHANGES = ["nothing", "draw", "draw-no-flush", "texture", "texture-no-purge", "texture-no-wait", "texture-neither"]


@test(requires=RAGE128_GL, cases=CHANGES, seed=1)
def r128_time_change(t, case):
    """Between textured triangles of 128 pixels. draw: TEX_CNTL_C with the texture cache flush, which Mac OS 9 writes before every draw. texture: the seven
    packets with 23 registers it sends for another texture or mode, taken from Unreal: PC_GUI_CTLSTAT (purge), FLUSH_7 (wait for idle), SCALE_3D_CNTL,
    the context from 0x1C80, the texture's offset, TEX_CNTL_C. Without the purge or the wait: which of them it is."""
    phases = 4 * PHASES
    o = changed(PLAIN, shade="solid", tex="linear", ttile=True, z="write", zbits=16, ztile=True)
    regs = state(o)
    value, at = {}, 0
    while at < len(regs):
        n = (regs[at] >> 16 & 0x3FFF) + 1
        value.update({((regs[at] & 0x7FF) + i) << 2: regs[at + 1 + i] for i in range(n)})
        at += n + 1
    value[S.SCALE_3D_CNTL] = S.SCALE & ~0xFF7000 | value[S.MISC_3D] & 0xFF7000
    kinds = case.split("-")
    if kinds[0] == "texture":
        extra = [] if case.endswith(("no-purge", "neither")) else C.type0(0x1748, [0x100])
        extra += [] if case.endswith(("no-wait", "neither")) else C.type0(0x171C, [0])
        extra += C.type0(S.SCALE_3D_CNTL, [value[S.SCALE_3D_CNTL]]) + C.type0(S.DST_PITCH_OFFSET_C, [value.get(S.DST_PITCH_OFFSET_C + 4 * i, 0) for i in range(15)])
        extra += C.type0(S.CONSTANT_COLOR_C, [0, 0, 0]) + C.type0(S.PRIM_TEX_0_OFFSET_C + 32, [TEX_AT | TILED]) + C.type0(S.TEX_CNTL_C, [value[S.TEX_CNTL_C] | 1 << 23])
    else:
        extra = {"nothing": [], "draw": C.type0(S.TEX_CNTL_C, [value[S.TEX_CNTL_C] | 1 << 23]),
                 "draw-no-flush": C.type0(S.TEX_CNTL_C, [value[S.TEX_CNTL_C] & ~(1 << 23)])}[case]
    size, left = room(o)
    most = left // (3 + 3 * size + len(extra))

    def triangles(n):
        return [d for i in range(n) for d in extra + S.draw(vertex_format(o), [corner(o, 40 + 40 * i + x, 60 + y) for x, y in ((0, 0), (16, 0), (0, 16))])]

    with Timer(t, textures(t, o)) as timer:
        timer.do(state(changed(o, z="always")) + rectangle(o))
        timer.do(regs)
        full, _ = timer.each(rectangle(o))
        lead = front(o, full, timer.line_us, phases)
        short, long = (timer.fine(lead, triangles(n), phases) for n in (1, most))
    t.result("time", {"us each": (long - short) * timer.line_us / (most - 1), "triangles": [1, most], "lines": [short, long]})


def job_2d(case):
    """(packet, pixels drawn, bytes a pixel)."""
    kind, depth, *more = case.split("-")
    n = int(depth) // 8
    dtype = 6 if n == 4 else 3
    tile = 1 << 31 if "tiled" in more else 0
    dst, src = P.pitch_offset(COLOUR_AT, WIDTH) | tile, P.pitch_offset(SOURCE_AT, WIDTH)
    whole = (0, 0, WIDTH - 1, HEIGHT - 1)
    if kind == "clear":
        return C.type3(0x9A, P.header(P.gmc_paint(dtype), dst=dst, sc=whole, brush=[0x12345678]) + [0, P.pair(WIDTH, HEIGHT)])
    if kind == "copy":
        return C.type3(0x9B, P.header(P.gmc_copy(dtype), src=src, dst=dst, sc=whole) + [0, 0, P.pair(WIDTH, HEIGHT)])
    step = 0x8000 if kind == "double" else 0x10000              # the scaler, from a quarter of the picture or all of it
    block = [0x100 if "filter" in more else 0x500, 0x00800000, 0x02180840, dtype, SOURCE_AT, WIDTH // 8, 0, step, step, 0, P.pair(HEIGHT, WIDTH)]
    return C.type3(0x96, P.header(P.gmc_copy(dtype), dst=dst, sc=whole) + block)


@test(requires=RAGE128_GL, cases=["clear-16", "clear-32", "clear-16-tiled", "clear-32-tiled", "copy-16", "copy-32", "scale-16", "scale-32", "double-16", "double-32",
                                  "double-16-filter", "double-32-filter"], seed=1)
def r128_time_2d(t, case):
    """640x480: PAINT_MULTI, BITBLT_MULTI and SCALING, one to one or doubled from 320x240."""
    o = {"bpp": int(case.split("-")[1]), "ctile": "tiled" in case}
    with Timer(t, rows(o) + [(SOURCE_AT, t.rng.randbytes(0x20000))]) as timer:
        us, how = timer.each(job_2d(case))
    t.result("time", {"us": us, "Mpixels/s": WIDTH * HEIGHT / us, **how})
    check_drawn(t, timer.card, o)


def pieces(stream):
    """The stream in pieces of whole packets that fit in the FIFO behind a wait, each with the registers written before it: [(state, dwords)].
    State is in the order of the last write to each, which keeps those that share fields right. Z LESS is made LESS or EQUAL, or nothing would be
    drawn when a piece is repeated."""
    out, piece, regs, start, at = [], [], {}, {}, 0
    while at < len(stream):
        head = stream[at]
        n = {0: (head >> 16 & 0x3FFF) + 1, 1: 2, 2: 0, 3: (head >> 16 & 0x3FFF) + 1}[head >> 30]
        packet = list(stream[at:at + n + 1])
        at += n + 1
        if piece and len(piece) + len(packet) > DEPTH - 2:
            out.append((G.writes(start.items()), piece))
            piece, start = [], dict(regs)
        if head >> 30 == 0 and not head & 0x8000:
            for i in range(n):
                reg = ((head & 0x7FF) + i) << 2
                if reg == S.Z_STEN_CNTL_C and packet[1 + i] >> 4 & 7 == 1:
                    packet[1 + i] ^= 3 << 4
                regs.pop(reg, None)
                regs[reg] = packet[1 + i]
        piece += packet
    return out + [(G.writes(start.items()), piece)]


@test(requires=RAGE128_GL, cases=G.NAMES or ["none"], seed=1)
def r128_time_scene(t, case):
    """The picture in pieces that fit in the FIFO, each timed by itself, so PIO plays no part. Of a long one only every so many are timed, and the
    first, which has the copy to the screen and the clears. "pieces": [number, lines]. Lines are whole ones, cut, so half a line is added for each in the
    sum. That is a little more than the picture takes in one go, since the engine runs empty after every piece."""
    asked = t.option("scenes")
    if not G.NAMES or not (case.startswith(tuple(asked.split(","))) if asked else case in SCENES):
        t.skip("not asked for")
    c = G.cap.Capture(os.path.join(G.SCENES, case + ".r128cap"))
    why = G.not_handled(c)
    if why:
        t.skip(why)
    swaps = G.cap.tile_swaps(c)
    todo = G.steps(c, swaps)
    if any(kind == "vram" for kind, _ in todo):
        t.skip("the CPU writes to VRAM in it")
    state_length = len(G.first_state(c))
    parts = pieces(todo[0][1][state_length:])
    step = -(-len(parts) // PIECES)
    with Timer(t, [(0, G.cap.swap_tiles(c.images[0], swaps))]) as timer:
        nothing = timer.lines(C.type2() * 2)
        timer.do(todo[0][1][:state_length])
        got = []
        for i, (regs, piece) in enumerate(parts):
            if i % step:
                timer.do(piece)
            else:
                got.append([i, timer.lines(piece, 2, before=regs)])
        us = timer.line_us
    rest = [n + .5 for _, n in got[1:]]
    lines = got[0][1] + .5 + sum(rest) * (len(parts) - 1) / max(len(rest), 1)
    t.result("time", {"ms": lines * us / 1000, "pieces timed": len(got), "of": len(parts), "nothing": nothing, "dwords": len(todo[0][1]) - state_length, "draws": c.draw_count})
    t.result("pieces", got)
