"""Rage 128 GL WAIT_UNTIL: what holds the command FIFO back, and until when.

Drivers queue WAIT_UNTIL before page flips and copies to the screen so that they
happen outside the visible part of the frame. Each case queues one, then a write to
GUI_SCRATCH_REG0, and times that write by the CRTC's own line counter (31.8 us a line
in the 640x480 mode the Open Firmware set-up leaves running). Nothing touches VRAM.

Two ways in: "cce", as packets with the CCE in mode 7, and "direct", as register
writes with the CCE off. Results hold for the microcode image loaded
(rage128_cce_pio.py says where it comes from).

Run 20261227-095257 (Mac image) answered all of it, and everything is checked against that since:

  - The conditions in one WAIT_UNTIL must all hold in the same line. So the window's start (2) with its
    end (4), or its end with being inside (8), never happens.
  - The window is entered when the raster reaches its first line and left after its last. One set around
    the current line isn't entered until the next frame; moved away, it stays entered until its new end.
  - Each edge ends one wait only; edges before the wait don't count.
  - CRTC_OFFSET takes effect in the frame's last line with OFFSET_FLIP_CNTL clear, at once with it set, and
    never with bit 31 set. Writing the offset it already has counts as a flip too.
  - Bit 10 waits until its count of entries is behind it. The other bits never stalled.

  r128_wait_raster   the line and frame counters over a frame, and where the frame
                     counter counts
  r128_wait_window   CRTC_GUI_TRIG_VLINE bit 31 against the line, for several windows
  r128_wait_window_move  what bit 31 does when the window is moved while the raster is in it
  r128_wait_event    bits 1-3 in every combination, queued before, in and after the window
  r128_wait_set      the window set in the same stream as the wait, as drivers do
  r128_wait_twice    several waits in a row: does one edge end more than one
  r128_flip          CRTC_OFFSET written with OFFSET_FLIP_CNTL clear and set: when bit 30
                     (flip pending) clears
  r128_wait_flip     the same with WAIT_UNTIL bit 0, and together with the raster events
  r128_wait_bits     every other bit by itself
  r128_wait_fifo     bit 10 with a count: how many more entries it takes to go on
  r128_wait_stall    a wait that can't end: what the FIFOs take meanwhile, and what ends it

The agent isn't alone on the rig: in run 20261227-093715 something else had the CPU for 4 ms (126 lines)
at a time, half the time, so 43 cases never saw the line they were to start at and others ended late. A
reading can be late but not early, so each one is repeated until the earliest has come up three times.

A wait that hasn't ended after three frames is logged as never. Each case puts the
CRTC registers back, which ends most waits, and stop() (_rage128_cce.py) resets the engine.
"""
import importlib.util
import os

from pcipoke import AgentError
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

CRTC_STATUS = 0x005C                    # bit 0: in vertical blank
CRTC_V_TOTAL_DISP = 0x0208
CRTC_VLINE_CRNT_VLINE = 0x0210          # the current line in 26:16
CRTC_CRNT_FRAME = 0x0214
CRTC_GUI_TRIG_VLINE = 0x0218            # start 10:0, end 26:16, read: bit 31 in range
CRTC_OFFSET = 0x0224                    # read: bit 30 flip pending; bit 31 lock
CRTC_OFFSET_CNTL = 0x0228
OFFSET_FLIP_CNTL = 1 << 16
WAIT_UNTIL = 0x1720
FLIP, RISE, FALL, INSIDE, CMDFIFO = 1, 2, 4, 8, 1 << 10
R.NAMES.update({CRTC_STATUS: "CRTC_STATUS", CRTC_VLINE_CRNT_VLINE: "CRTC_VLINE_CRNT_VLINE",
                CRTC_CRNT_FRAME: "CRTC_CRNT_FRAME", CRTC_GUI_TRIG_VLINE: "CRTC_GUI_TRIG_VLINE",
                CRTC_OFFSET: "CRTC_OFFSET", CRTC_OFFSET_CNTL: "CRTC_OFFSET_CNTL", WAIT_UNTIL: "WAIT_UNTIL"})

LINE_MASK = 0x07FF0000
FRAME_MASK = 0x1FFFFF
WINDOW = (200, 300)                     # the raster window most cases use
NOWHERE = (2000, 2001)                  # one the raster never enters
FRAMES = 3                              # how long a wait may take
FRAME_US = 17_000
START_US = 400_000                      # how long to look for a line: the pauses can hide it for several frames
TRIES = 60
AGREE = 3                               # tries that must give the earliest time: two late ones can agree by chance
SPREAD = {100: 90, 250: 45, 400: 90, 515: 30}   # by start line: how many lines earlier a try may start
CLOSE = 2                               # lines: how well a time has to match a reading
PATHS = ("cce", "direct")


def setup(t):
    """Nothing: every case starts from stop()."""


def window(start, end):
    return end << 16 | start


# ------------------------------------------------------------ the raster

class Raster:
    """Positions as lines since frame 0. The frame counter needn't count at line 0, so counts says where it does."""
    seen = {}                           # rig: where its frame counter counts

    def __init__(self, t, card):
        self.total = (card.r(CRTC_V_TOTAL_DISP) & 0x7FF) + 1
        if id(t.rig) not in self.seen:
            self.seen[id(t.rig)] = self.find(t, card)
        self.counts = self.seen[id(t.rig)]

    def find(self, t, card):
        """The line in two looks that agree: a pause on the rig makes one late by any number of lines."""
        lines = []
        for _ in range(TRIES):
            frame = card.r(CRTC_CRNT_FRAME) & FRAME_MASK
            try:
                with t.rig.batch() as b:
                    b.poll(card.regs + CRTC_CRNT_FRAME, FRAME_MASK, frame + 2 & FRAME_MASK, FRAMES * FRAME_US)
                    line = b.read32(card.regs + CRTC_VLINE_CRNT_VLINE)
            except AgentError as e:
                if e.name != "TIMEOUT":
                    raise
                if e.detail & FRAME_MASK == frame:
                    t.skip(f"the CRTC isn't counting frames (CRTC_CRNT_FRAME {e.detail:#x})")
                continue                # paused for longer than a frame
            lines.append(line.value >> 16 & 0x7FF)
            if lines.count(lines[-1]) > 1:
                return lines[-1]
        raise RuntimeError(f"no two looks at the frame counter agree: lines {lines}")

    def position(self, line, frame):
        return (frame & FRAME_MASK) * self.total + (line - self.counts) % self.total + self.counts

    def line(self, position):
        return position % self.total


class Stamp:
    """Queued reads of where the raster is. The frame is read on both sides of the line: if it changes, the
    line says which it belongs to."""

    def __init__(self, card, b):
        self.reads = [b.read32(card.regs + r) for r in (CRTC_CRNT_FRAME, CRTC_VLINE_CRNT_VLINE, CRTC_CRNT_FRAME)]

    done = property(lambda self: self.reads[-1].done)

    def at(self, raster):
        before, line, after = (r.value for r in self.reads)
        line = line >> 16 & 0x7FF
        early = (line - raster.counts) % raster.total < raster.total // 2
        return raster.position(line, after if early else before)


def predict(raster, start, value, win, flip_line=None, just_set=False):
    """The position where a wait queued at start ends, or None. flip_line: the line where a pending flip
    happens (None: nothing pending). just_set: the window wasn't there before."""
    inside = win[0] <= raster.line(start) <= win[1] and not just_set
    pending = flip_line is not None
    for at in range(start, start + FRAMES * raster.total):
        now, edges = raster.line(at), 0
        if at > start:
            if inside and raster.line(at - 1) == win[1]:
                inside, edges = False, FALL
            if now == win[0]:
                inside, edges = True, edges | RISE
        pending = pending and now != flip_line
        if not (value & (RISE | FALL) & ~edges or value & INSIDE and not inside or value & FLIP and pending):
            return at
    return None


# ------------------------------------------------------------ queuing and timing

class Queue:
    """Register writes in the order given, by either path. Every packet has two dwords, so the FIFO
    window's halves stay in step. win: what CRTC_GUI_TRIG_VLINE holds."""

    def __init__(self, t, path, win=WINDOW):
        self.t, self.path = t, path
        words = C.need_image(t) if path == "cce" else None
        self.card = card = R.card_for(t)
        C.stop(t, card)
        self.saved = [(reg, card.r(reg)) for reg in (CRTC_OFFSET_CNTL, CRTC_OFFSET, CRTC_GUI_TRIG_VLINE)]
        self.set_window(win)
        if words:
            C.write_ucode(card, words)
            card.engine_reset()
        C.clear_scratch(card)
        self.raster = Raster(t, card)
        if words:
            C.start(card, 7)

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        """The CRTC as it was, which ends most waits, and the engine reset."""
        self.card.w(CRTC_GUI_TRIG_VLINE, window(*WINDOW))
        for reg, value in self.saved[:2]:
            self.card.w(reg, value & ~(3 << 30) if reg == CRTC_OFFSET else value)
        self.t.rig.delay(2 * FRAME_US)
        C.stop(self.t, self.card)
        self.card.w(*self.saved[2])

    def set_window(self, win):
        """Through a window that's passed through once, so that nothing is left over from being inside the old one."""
        if win != WINDOW:
            self.card.w(CRTC_GUI_TRIG_VLINE, window(400, 401))
            self.t.rig.delay(2 * FRAME_US)
        self.card.w(CRTC_GUI_TRIG_VLINE, window(*win))

    def put(self, b, reg, value):
        if self.path == "cce":
            for i, v in enumerate(C.type0(reg, [value])):
                b.write32(self.card.regs + C.FIFO_WINDOW + 4 * i, v)
        else:
            b.write32(self.card.regs + reg, value)

    def free(self):
        """Free entries in the CCE's FIFO and in the command FIFO behind it."""
        with self.t.rig.batch() as b:
            pm4, gui = b.read32(self.card.regs + C.PM4_STAT), b.read32(self.card.regs + R.GUI_STAT)
        return [pm4.value & 0xFFF, gui.value & R.GUI_FIFOCNT]

    def time(self, line, writes, first=None, ends=None):
        """At the given line, queue writes: (register, value), or None for a time stamp. Returns the lines from
        there to each stamp, None for one not reached in FRAMES frames. ends: instead of stamps in writes,
        (register, mask, value) to wait for. first: called before each try, to undo the last.

        Each try starts up to SPREAD[line] lines early: always starting on the same line, an end an odd number
        of pauses later would always fall in one. A stamp that comes at once counts as 0."""
        tries = []
        for _ in range(TRIES):
            if first:
                first()
                self.t.rig.delay(2 * FRAME_US)
            self.t.rig.delay(self.t.rng.randrange(1, 8000))     # out of step with whatever has a period
            early = self.t.rng.randrange(SPREAD[line] + 1)
            got = self.once(line - early, writes, ends)
            if got is None:
                continue
            tries.append([None if a is None else 0 if a <= CLOSE else a - early for a in got])
            best = [None if None in col else min(col) for col in zip(*tries)]
            if None in best or all(sum(close(v, b) for v in col) >= AGREE for col, b in zip(zip(*tries), best)):
                self.t.result("tries", tries)
                return best
        self.t.result("tries", tries)
        if not tries:
            raise RuntimeError(f"line {line} never seen in {TRIES} tries")
        self.t.note("the earliest time came up too few times: it may be late")
        return best

    def once(self, line, writes, ends):
        """One try, or None if it didn't start at that line."""
        card, stamps, tokens = self.card, [], []
        try:
            with self.t.rig.batch() as b:
                b.poll(card.regs + CRTC_VLINE_CRNT_VLINE, LINE_MASK, line << 16, START_US)
                stamps.append(Stamp(card, b))
                for item in writes:
                    if item is None:
                        tokens.append((C.SCRATCH[len(tokens)], self.t.rng.getrandbits(32) | 1))
                        item = tokens[-1]
                    self.put(b, *item)
                for reg, mask, value in ends or [(reg, 0xFFFFFFFF, value) for reg, value in tokens]:
                    b.poll(card.regs + reg, mask, value, FRAMES * FRAME_US)
                    stamps.append(Stamp(card, b))
        except AgentError as e:
            if e.name != "TIMEOUT":
                raise
            if not stamps[0].done:
                return None
            self.t.result("status after a wait that didn't end", C.status(card))
        start, *after = [s.at(self.raster) if s.done else None for s in stamps]
        after += [None] * (len(ends or tokens) - len(after))
        return [None if a is None else a - start for a in after] if self.raster.line(start) == line else None

    def check(self, what, want, got):
        """want and got: lines from the start, None for never."""
        self.t.check(what, True, close(want, got), inputs={"expected": want, "card": got})

    def log(self, what, line, after):
        """Lines from the start to each end, and the line each came at."""
        self.t.result(what, [None if a is None else {"line": self.raster.line(line + a), "after": a} for a in after],
                      start=line)


def close(a, b):
    return a is b if a is None or b is None else abs(a - b) <= CLOSE


# ------------------------------------------------------------ the raster and its window

def lines_with(t, card, raster, reg):
    """{line: set of values of reg read during it}, until every line has been seen. Each read of reg is between two
    of the line, and counts if they agree."""
    seen = {}
    for _ in range(40):
        with t.rig.batch() as b:
            rows = [[b.read32(card.regs + r) for r in (CRTC_VLINE_CRNT_VLINE, reg, CRTC_VLINE_CRNT_VLINE)]
                    for _ in range(1500)]
        for before, value, after in rows:
            if before.value == after.value:
                seen.setdefault(before.value >> 16 & 0x7FF, set()).add(value.value)
        if set(range(raster.total)) <= set(seen):
            break
    return seen


def ranges(lines):
    out = []
    for v in sorted(lines):
        if out and v <= out[-1][1] + 1:
            out[-1][1] = v
        else:
            out.append([v, v])
    return out


@test(requires=RAGE128_GL, seed=1)
def r128_wait_raster(t):
    card = R.card_for(t)
    raster = Raster(t, card)
    seen = lines_with(t, card, raster, CRTC_STATUS)
    t.result("lines", {"total": raster.total, "seen": ranges(seen), "frame counts at": raster.counts})
    t.result("lines with CRTC_STATUS bit 0 set", ranges(n for n, v in seen.items() if any(x & 1 for x in v)),
             changes_during=sorted(n for n, v in seen.items() if len({x & 1 for x in v}) > 1))
    t.check("the frame counter counts in the last line", raster.total - 1, raster.counts)
    t.check("lines seen", [[0, raster.total - 1]], ranges(seen))


WINDOWS = {"middle": (200, 300), "one-line": (200, 200), "first-line": (0, 0), "last-line": (524, 524),
           "blank": (480, 524), "all": (0, 2047), "crossed": (300, 200), "outside": NOWHERE}


@test(requires=RAGE128_GL, cases=list(WINDOWS), seed=1)
def r128_wait_window(t, case):
    """The lines with bit 31 of CRTC_GUI_TRIG_VLINE set."""
    start, end = WINDOWS[case]
    with Queue(t, "direct", (start, end)) as q:
        t.rig.delay(2 * FRAME_US)
        raster = q.raster
        seen = lines_with(t, q.card, raster, CRTC_GUI_TRIG_VLINE)
    inside = {n for n, v in seen.items() if any(x >> 31 for x in v)}
    outside = {n for n, v in seen.items() if any(not x >> 31 for x in v)}
    t.result("in the window", ranges(inside), total=raster.total, both=sorted(inside & outside), seen=ranges(seen))
    t.result("reads back", sorted({x & 0x7FFFFFFF for v in seen.values() for x in v}))
    want = {n for n in range(raster.total) if (start <= n <= end if start <= end else not end < n < start)}
    t.check("lines in the window that shouldn't be", [], sorted(inside - want))
    t.check("lines missing from the window", [], sorted(want & outside))


@test(requires=RAGE128_GL, cases=["enter", "leave"], seed=1)
def r128_wait_window_move(t, case):
    """The window set around the current line (enter), or moved from around it to later in the frame (leave):
    lines until bit 31 follows. It only notices the line passing the window's ends."""
    with Queue(t, "direct") as q:
        if case == "enter":
            end, = q.time(250, [(CRTC_GUI_TRIG_VLINE, window(*WINDOW))], lambda: q.set_window(NOWHERE),
                          [(CRTC_GUI_TRIG_VLINE, 1 << 31, 1 << 31)])
        else:
            end, = q.time(250, [(CRTC_GUI_TRIG_VLINE, window(400, 410))], lambda: q.set_window(WINDOW),
                          [(CRTC_GUI_TRIG_VLINE, 1 << 31, 0)])
        q.log("bit 31 changed", 250, [end])
        q.check("bit 31 changes", (WINDOW[0] - 250) % q.raster.total if case == "enter" else 411 - 250, end)


# ------------------------------------------------------------ raster events

LINES = {"before": 100, "in": 250, "after": 400}


def timed_event(t, path, value, when, writes, win=WINDOW):
    """Time one wait on WINDOW, win being what the register holds before writes, against predict()."""
    with Queue(t, path, win) as q:
        line = LINES[when]
        end, = q.time(line, writes, None if win == WINDOW else lambda: q.set_window(win))
        q.log("wait ended", line, [end])
        want = predict(q.raster, line, value, WINDOW, just_set=win != WINDOW)
        q.check("the wait ends", None if want is None else want - line, end)


EVENTS = [f"{path}-{v:x}-{when}" for path in PATHS for v in range(2, 16, 2) for when in LINES]


@test(requires=RAGE128_GL, cases=EVENTS, seed=1)
def r128_wait_event(t, case):
    """The wait's value in hex: 2 the window starting, 4 it ending, 8 being in it."""
    path, value, when = case.split("-")
    timed_event(t, path, int(value, 16), when, [(WAIT_UNTIL, int(value, 16)), None])


@test(requires=RAGE128_GL, cases=[f"{path}-{v}-{when}" for path in PATHS for v in (2, 4, 8) for when in LINES], seed=1)
def r128_wait_set(t, case):
    """The window is nowhere until the write just before the wait sets it."""
    path, value, when = case.split("-")
    timed_event(t, path, int(value), when,
                [(CRTC_GUI_TRIG_VLINE, window(*WINDOW)), (WAIT_UNTIL, int(value)), None], win=NOWHERE)


SERIES = {"rise-rise": [2, 2], "fall-fall": [4, 4], "in-in": [8, 8], "rise-fall": [2, 4], "fall-rise": [4, 2],
          "rise-in": [2, 8], "in-fall": [8, 4], "in-rise": [8, 2]}


@test(requires=RAGE128_GL, cases=[f"{path}-{s}" for path in PATHS for s in SERIES], seed=1)
def r128_wait_twice(t, case):
    """Waits one after the other from before the window, with a time stamp after each."""
    path, series = case.split("-", 1)
    with Queue(t, path) as q:
        values = SERIES[series]
        line = at = LINES["before"]
        ends = q.time(line, [w for v in values for w in ((WAIT_UNTIL, v), None)])
        q.log("waits ended", line, ends)
        want = []
        for v in values:
            at = predict(q.raster, at, v, WINDOW)
            want.append(at - line)
        for i, (a, b) in enumerate(zip(want, ends)):
            q.check(f"wait {i} ends", a, b)


# ------------------------------------------------------------ flips

FLIP_LINES = {"visible": 100, "blank": 515}      # blank is 480 on
NEVER = -1                              # a line that never comes
FLIPS = [f"{cntl}-{when}-{what}" for cntl in (0, 1) for when in FLIP_LINES for what in ("new", "same", "locked")]
NEW_OFFSET = 0x1400                     # eight lines down


def no_flip(q, cntl):
    """Offset 0 being shown, and OFFSET_FLIP_CNTL as cntl says ("0" or "1")."""
    q.card.w(CRTC_OFFSET_CNTL, q.saved[0][1] & ~OFFSET_FLIP_CNTL | int(cntl) * OFFSET_FLIP_CNTL)
    q.card.w(CRTC_OFFSET, 0)


def flip_line(q, cntl, line, what):
    """The line where the flip happens, or None with nothing pending: for predict()."""
    if what == "none":
        return None
    return NEVER if what == "locked" else line if cntl == "1" else q.raster.total - 1


def flip_writes(what):
    """CRTC_OFFSET as each kind of case writes it."""
    values = {"new": NEW_OFFSET, "same": 0, "locked": 1 << 31 | NEW_OFFSET}
    return [(CRTC_OFFSET, values[what])] if what in values else []


@test(requires=RAGE128_GL, cases=FLIPS, seed=1)
def r128_flip(t, case):
    """No wait: CRTC_OFFSET written directly at a visible line or in vertical blank, then polled until bit
    30 clears. The case starts with OFFSET_FLIP_CNTL and ends with new: another offset, same: the one it has,
    or locked: another with bit 31."""
    cntl, when, what = case.split("-")
    with Queue(t, "direct") as q:
        line = FLIP_LINES[when]
        end, = q.time(line, flip_writes(what), lambda: no_flip(q, cntl), [(CRTC_OFFSET, 1 << 30, 0)])
        q.log("no longer pending", line, [end])
        want = predict(q.raster, line, FLIP, WINDOW, flip_line(q, cntl, line, what))
        q.check("no longer pending", None if want is None else want - line, end)
        t.result("CRTC_OFFSET after", q.card.r(CRTC_OFFSET))


WAIT_FLIPS = [f"{path}-{cntl}-{when}-{what}" for path in PATHS for cntl in (0, 1) for when in FLIP_LINES
              for what in ("new", "same", "none")] + [f"{path}-0-visible-locked" for path in PATHS] + \
             [f"{path}-{cntl}-visible-new-{v:x}" for path in PATHS for cntl in (0, 1) for v in (3, 5, 9)]


@test(requires=RAGE128_GL, cases=WAIT_FLIPS, seed=1)
def r128_wait_flip(t, case):
    """CRTC_OFFSET, then WAIT_UNTIL bit 0, in one stream. A number at the end is another value for the wait:
    3, 5 and 9 add the window starting, ending and being in it."""
    path, cntl, when, what, *value = case.split("-")
    value = int(value[0], 16) if value else FLIP
    with Queue(t, path) as q:
        line = FLIP_LINES[when]
        end, = q.time(line, flip_writes(what) + [(WAIT_UNTIL, value), None], lambda: no_flip(q, cntl))
        q.log("wait ended", line, [end])
        want = predict(q.raster, line, value, WINDOW, flip_line(q, cntl, line, what))
        q.check("the wait ends", None if want is None else want - line, end)
        t.result("CRTC_OFFSET after", q.card.r(CRTC_OFFSET))


# ------------------------------------------------------------ the other bits

@test(requires=RAGE128_GL, cases=[n for n in range(4, 32) if n != 10 and not 20 <= n <= 26] + ["none"], seed=1)
def r128_wait_bits(t, bit):
    """One bit nothing here is waiting for: bus master channels idle, the overlay's flip, and undocumented ones.
    None of them stalls, and those above 11 read back 0."""
    with Queue(t, "cce") as q:
        value = 0 if bit == "none" else 1 << bit
        end, = q.time(LINES["before"], [(WAIT_UNTIL, value), None])
        q.log("wait ended", LINES["before"], [end])
        q.check("no stall", 0, end)
        t.check("WAIT_UNTIL reads back", value & 0xFFF, q.card.r(WAIT_UNTIL))


COUNTS = [0, 1, 2, 3, 8, 16, 32, 48, 63, 64, 127]


@test(requires=RAGE128_GL, cases=[f"{path}-{n}" for path in PATHS for n in COUNTS], seed=1)
def r128_wait_fifo(t, case):
    """Bit 10 with a count in 26:20, then writes to GUI_SCRATCH_REG0-1 one at a time until the first
    has happened. Stops short of filling the FIFO, so the counts that need all of it, or more, never end."""
    path, count = case.split("-")
    with Queue(t, path) as q:
        token = t.rng.getrandbits(32) | 1
        with t.rig.batch() as b:
            q.put(b, WAIT_UNTIL, CMDFIFO | int(count) << 20)
            q.put(b, C.SCRATCH[0], token)
        steps, went_on = [], None
        for n in range(1, 130):
            t.rig.delay(50)
            steps.append(q.free())
            if q.card.r(C.SCRATCH[0]) == token:
                went_on = n
                break
            if steps[-1][0 if path == "cce" else 1] < 4:
                break
            with t.rig.batch() as b:
                q.put(b, C.SCRATCH[1], n)
        t.result("entries behind the wait when it ended", went_on, sent=len(steps), free=steps)
        most = 64 if path == "cce" else 61
        t.check("entries it wants", max(int(count), 1) if int(count) <= most else None, went_on)


@test(requires=RAGE128_GL, cases=[f"{path}-{end}" for path in PATHS for end in ("in", "rise", "fall", "reset")], seed=1)
def r128_wait_stall(t, case):
    """A wait on a window the raster never enters, then writes behind it until the FIFO is nearly full, with
    the free entries of both FIFOs after each. Then what ends it: the window set around every line (in), to a
    part of the frame (rise, fall), or only the reset (reset), which reboots the rig if it doesn't work."""
    path, how = case.split("-")
    with Queue(t, path, NOWHERE) as q:
        card = q.card
        with t.rig.batch() as b:
            q.put(b, WAIT_UNTIL, {"rise": RISE, "fall": FALL}.get(how, INSIDE))
        steps, sent = [], 0
        for sent in range(1, 130):
            t.rig.delay(20)
            steps.append(q.free())
            if steps[-1][0 if path == "cce" else 1] < 4:
                break
            with t.rig.batch() as b:
                q.put(b, C.SCRATCH[sent % 2], sent)
        t.result("free entries", steps, order=["CCE", "command FIFO"])
        t.result("status while waiting", C.status(card))
        t.rig.delay(2 * FRAME_US)
        before = [card.r(r) for r in C.SCRATCH[:2]]
        t.check("nothing written while waiting", False, any(v in before for v in range(1, sent)))
        if how == "reset":
            C.stop(t, card)
            t.check("lost in the reset", before, [card.r(r) for r in C.SCRATCH[:2]])
            return
        card.w(CRTC_GUI_TRIG_VLINE, window(0, 2047) if how == "in" else window(*WINDOW))
        t.rig.delay(2 * FRAME_US)
        t.check("all written once the window changes", [sent - 2, sent - 1], sorted(card.r(r) for r in C.SCRATCH[:2]))
        t.result("status then", C.status(card))
