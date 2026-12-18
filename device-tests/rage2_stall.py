"""RAGE II+DVD: the trapezoid stall in macrun's geom edge_cases, and two trapezoid leftovers.

Next RAGE II+DVD round, item 3. In the full macrun replay (run 20261210-135737) geom edge_cases and
edge_cases_tex hung: the engine stopped taking FIFO entries (GUI_STAT busy, FIFO full) and an engine reset
recovered it. The suspect, from reading the stream: the trapezoid of triangle (100,100)-(300,100)-(300,300),
DST_Y_X (100,100), lead ERR 0 / INC 0xC80 / DEC -0xC80 (exactly 45 degrees, so its error is 0 after
every step and BRES_SIGN decides each tie), trail ERR -1600 / INC 0 / DEC -3200 (vertical at X 300),
DST_BRES_LNTH 0x812C80C8 (200 rows: the lead reaches the trail on the last row), DST_CNTL 0xE823. Other
trapezoids with INC 0 completed. Log-only; tools/rage2_stall_report.py RUN makes the tables.

  rage2_stall_phase    edge_cases replayed as macrun does (rage2_macrun.py's preamble, the stream up to
                       its first DrawTriGouraud), then ONE triangle phase; one case per phase, plus "all"
                       (the whole stream, as the failing run). Which phase stalls on its own.
  rage2_stall_variant  the suspect phase (stream writes 410..432) with one thing changed: rows (1, 2,
                       10, 100, 150, 199, 201), BRES_SIGN clear, a 44-degree lead (INC 0xC7F: its error
                       never 0), lead ERR -1, trail INC 1, trail ERR +1600, trail X 299 / 301, Z off.
  rage2_trap_small     on the field-width suite's surface (ARGB1555, pitch 64): a 45-degree lead meeting a
                       vertical trail exactly on the last row (32 rows) and crossing it (33 rows), with
                       BRES_SIGN set and clear; lead = trail (an empty span every row); and item 1's open
                       set-up question, a trapezoid with only SRC_CNTL 0x1024 or only the source sizes 1.

Every case: engine reset, set-up, the draw, a wait for idle with a timeout. A stall is logged (GUI_STAT
and FIFO_STAT at the timeout), then an engine reset, before anything reads VRAM; then DST_X, DST_Y,
DST_BRES_LNTH and the edge errors are read (where the walker stopped, if reset keeps them) and the
triangle's rows read back: per row, the first and last drawn column.
"""
import gzip
import importlib.util
import json
import os
import struct
import zlib

from pcipoke import AgentError
from pcipoke.testing import test


def _sibling(name):
    path = os.path.join(os.path.dirname(os.path.abspath(__file__)), name + ".py")
    spec = importlib.util.spec_from_file_location(f"pcipoke_dt_{name}", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


M = _sibling("_mach64")
lr, tb, yx = M.lr, M.tb, M.yx

DATA = os.environ.get("MACRUN_DATA") or os.path.join(os.path.dirname(os.path.abspath(__file__)), "data", "macrun_iic")
CASE = "edge_cases"
BACK = 0x101000                     # the stream's back buffer (relocated), 640 px, ARGB1555
BACK_PITCH = 640
ROWS = (90, 310)                    # rows of the back buffer read back
SUSPECT = 410                       # stream index of the suspect phase's first write
IDLE_US = 300_000

AFTER = ("DST_X", "DST_Y", "DST_BRES_LNTH", "DST_BRES_ERR", "TRAIL_BRES_ERR", "GUI_STAT", "FIFO_STAT")


def setup(t):
    """Engine reset only (no VRAM access): also what the runner reruns after a hang."""
    init = t.boot.get(t.device.name, {}).get("gu_init") if t.device else None
    if init and init["ok"]:
        M.Card(t).engine_reset()


# ---------------------------------------------------------------- the stream

_stream = {}


def _load():
    if not _stream:
        with gzip.open(os.path.join(DATA, "geom.jsonl.gz"), "rt") as f:
            for line in f:
                c = json.loads(line)
                if c["id"].split("/", 2)[-1] == CASE:
                    ops = bytes.fromhex(c["ops"])
                    _stream["ops"] = [struct.unpack_from("<HI", ops, 6 * i) for i in range(len(ops) // 6)]
                    _stream["phases"] = c["phases"]
    return _stream


def _phases():
    """[(start, end)] of the DrawTriGouraud phases with writes, and the index of the first."""
    s = _load()
    starts = sorted({i for i, name in s["phases"] if name == "DrawTriGouraud"})
    bounds = sorted({i for i, _ in s["phases"]} | {len(s["ops"])})
    return [(a, next(b for b in bounds if b > a)) for a in starts], starts[0]


def _phase_cases(t=None):
    try:
        phases, _ = _phases()
    except OSError:
        return []
    return [f"p{a}" for a, b in phases if b > a] + ["all"]


HW_DEBUG = 0x07C


def _hw_debug(t, card):
    """HW_DEBUG as _boot.py left it (read from the card if the boot didn't record it)."""
    keep = t.boot.get(t.device.name, {}).get("gu_init", {}).get("regs", {}).get("HW_DEBUG")
    return card.r(HW_DEBUG) if keep is None else keep


def _write(w, tag, value, keep):
    """One stream write. HW_DEBUG writes are OR'd into keep, as in rage2_macrun.py: the stream's plain
    0x0000000B is the Mac 3D extension's HW_DEBUG |= 0xB seen through macrun's fake chip, and clearing
    bit 18 on a PC RAGE IIC with SDRAM corrupts the high 32 bits of every 64-bit VRAM word."""
    reg = tag & 0x3FC
    if tag & 0x1000:
        lane = (tag >> 10) & 3
        if reg == HW_DEBUG:
            value |= keep >> (8 * lane)
        w.reg(reg + lane, value & 0xFF, 1)
    else:
        if reg == HW_DEBUG:
            value |= keep
        w.reg(reg, value)


def _preamble(w):
    """As rage2_macrun.py: VRAM 0-3 MB cleared, the 3D side zeroed, the driver's inherited state."""
    M.base_state(w)
    M.clear(w, 0, 3 << 20)
    w.drain()
    for off in M.ZERO_REGS:
        w.reg(off, 0)
    w.regs_(((M.SRC_CNTL, 0), (M.HOST_CNTL, 0), (M.PAT_CNTL, 0), (M.DP_CHAIN_MASK, 0x4210)))


def _replay(t, writes, label):
    """Preamble, the stream before the first triangle, then writes; idle; log."""
    card = M.Card(t)
    card.engine_reset()
    keep = _hw_debug(t, card)
    s = _load()
    _, first = _phases()

    def build(w):
        _preamble(w)
        for tag, value in s["ops"][:first]:
            _write(w, tag, value, keep)
        w.drain(IDLE_US)
        out = w.b.read(card.regs + M.GUI_STAT)
        for tag, value in writes:
            _write(w, tag, value, keep)
        return out

    t.result("setup", dict(label=label, writes=[[tag & 0x3FC, v] for tag, v in writes][:200], n=len(writes)))
    _finish(t, card, card.run(build), BACK, BACK_PITCH, ROWS)


def _finish(t, card, ran, surf, pitch, rows):
    started, stuck = ran
    if stuck is None:
        stuck = card.settle(IDLE_US)
    if stuck is not None:
        try:
            t.result("FIFO_STAT after the reset", card.r(M.FIFO_STAT))
        except AgentError:
            pass
    regs, _ = card.run(lambda w: {n: w.b.read(card.regs + getattr(M, n)) for n in AFTER})
    t.result("registers after", {n: r.value for n, r in regs.items()}, stuck=stuck)
    y0, y1 = rows
    data = t.rig.read_block(card.ap + surf + y0 * pitch * 2, (y1 - y0) * pitch * 2, 4)
    px = struct.unpack(f"<{len(data) // 2}H", data)
    spans = {}
    for r in range(y1 - y0):
        row = px[r * pitch:(r + 1) * pitch]
        cols = [x for x, v in enumerate(row) if v]
        if cols:
            spans[str(y0 + r)] = [cols[0], cols[-1], len(cols)]
    t.result("drawn", {"rows": len(spans), "first_row": min(map(int, spans), default=None),
                       "last_row": max(map(int, spans), default=None), "spans": spans}, stuck=stuck)
    t.save("rows.zlib", zlib.compress(data, 6))


@test(requires=M.RAGE2, cases=_phase_cases)
def rage2_stall_phase(t, case):
    """One triangle phase of edge_cases after the stream's set-up (or the whole stream: "all")."""
    s = _load()
    phases, first = _phases()
    if case == "all":
        writes = s["ops"][first:]
    else:
        a = int(case[1:])
        b = dict(phases)[a]
        writes = s["ops"][a:b]
    _replay(t, writes, case)


# ---------------------------------------------------------------- variants of the suspect

def _lnth(rows=None, trail=None):
    def f(v):
        if rows is not None:
            v = (v & ~0x7FFF) | rows
        if trail is not None:
            v = (v & ~(0x7FFF << 16)) | (trail << 16)
        return v
    return f


VARIANTS = {
    "as_is": {},
    "rows1": {M.DST_BRES_LNTH: _lnth(rows=1)},
    "rows2": {M.DST_BRES_LNTH: _lnth(rows=2)},
    "rows10": {M.DST_BRES_LNTH: _lnth(rows=10)},
    "rows100": {M.DST_BRES_LNTH: _lnth(rows=100)},
    "rows150": {M.DST_BRES_LNTH: _lnth(rows=150)},
    "rows199": {M.DST_BRES_LNTH: _lnth(rows=199)},
    "rows201": {M.DST_BRES_LNTH: _lnth(rows=201)},
    "sign_clear": {M.DST_CNTL: lambda v: v & ~M.DST_BRES_SIGN},
    "trail_sign_clear": {M.DST_CNTL: lambda v: v & ~M.TRAIL_BRES_SIGN},
    "lead44": {M.DST_BRES_INC: lambda v: 0xC7F},
    "lead_err_m1": {M.DST_BRES_ERR: lambda v: 0xFFFFFFFF},
    "trail_inc1": {M.TRAIL_BRES_INC: lambda v: 1},
    "trail_err_pos": {M.TRAIL_BRES_ERR: lambda v: 1600},
    "trail299": {M.DST_BRES_LNTH: _lnth(trail=299)},
    "trail301": {M.DST_BRES_LNTH: _lnth(trail=301)},
    "z_off": {M.Z_CNTL: lambda v: 0},
}


def _suspect():
    phases, _ = _phases()
    return _load()["ops"][SUSPECT:dict(phases)[SUSPECT]]


@test(requires=M.RAGE2, cases=list(VARIANTS))
def rage2_stall_variant(t, case):
    """The suspect phase with one register's writes changed (Z_CNTL: written just before it)."""
    over = VARIANTS[case]
    writes = []
    if M.Z_CNTL in over:
        writes.append((M.Z_CNTL, over[M.Z_CNTL](0)))
    for tag, value in _suspect():
        f = over.get(tag & 0x3FC)
        writes.append((tag, f(value) if f else value))
    _replay(t, writes, case)


# ---------------------------------------------------------------- small trapezoids

SURF, PITCH = 0x200000, 64
TIE45 = (0, 2, -2)
VERT = (-1, 0, -2)
BASE_CNTL = M.DST_X_DIR | M.DST_Y_DIR | M.DST_LAST_PEL | M.TRAIL_X_DIR | M.TRAP_FILL_DIR
SIGN = M.DST_BRES_SIGN | M.TRAIL_BRES_SIGN

SMALL = {
    "meet_sign": dict(lead=TIE45, lead_x=8, trail_x=40, rows=32, cntl=BASE_CNTL | SIGN),
    "meet_nosign": dict(lead=TIE45, lead_x=8, trail_x=40, rows=32, cntl=BASE_CNTL),
    "cross_sign": dict(lead=TIE45, lead_x=8, trail_x=40, rows=40, cntl=BASE_CNTL | SIGN),
    "cross_nosign": dict(lead=TIE45, lead_x=8, trail_x=40, rows=40, cntl=BASE_CNTL),
    "lead_eq_trail": dict(lead=VERT, lead_x=20, trail_x=20, rows=4, cntl=BASE_CNTL),
    "src_cntl_only": dict(lead=VERT, lead_x=8, trail_x=24, rows=4, cntl=BASE_CNTL, sizes=0),
    "sizes_only": dict(lead=VERT, lead_x=8, trail_x=24, rows=4, cntl=BASE_CNTL, src_cntl=0),
    "both": dict(lead=VERT, lead_x=8, trail_x=24, rows=4, cntl=BASE_CNTL),
}


@test(requires=M.RAGE2, cases=list(SMALL))
def rage2_trap_small(t, case):
    """Small trapezoids on a 64-pixel ARGB1555 surface at 2 MB (rows 0..47 read back); lead at Y 2."""
    c = SMALL[case]
    card = M.Card(t)
    card.engine_reset()

    def build(w):
        M.base_state(w)
        M.clear(w, SURF, 48 * PITCH * 2)
        w.drain()
        M.trap_state(w, SURF, PITCH, lr(0, 63), tb(0, 47))
        sizes = c.get("sizes", 1)
        w.regs_(((M.SRC_WIDTH1, sizes), (M.SRC_HEIGHT1, sizes), (M.SRC_WIDTH2, sizes), (M.SRC_HEIGHT2, sizes),
                 (M.SRC_CNTL, c.get("src_cntl", M.SRC_CNTL_3D))))
        err, inc, dec = c["lead"]
        w.regs_(((M.DST_BRES_ERR, err), (M.DST_BRES_INC, inc), (M.DST_BRES_DEC, dec), (M.DST_CNTL, c["cntl"]),
                 (M.DST_Y_X_ALIAS, yx(c["lead_x"], 2)), (M.RED_START, 0x00FF0000), (M.GREEN_START, 0x00FF0000),
                 (M.BLUE_START, 0x00FF0000), (M.TRAIL_BRES_ERR, 0xFFFFFFFF), (M.TRAIL_BRES_INC, 0),
                 (M.TRAIL_BRES_DEC, 0xFFFFFFFE),
                 (M.DST_BRES_LNTH, M.LOAD_TRAIL | (c["trail_x"] << 16) | M.DRAW_TRAP | c["rows"])))
        return w.b.read(card.regs + M.GUI_STAT)

    t.result("setup", {k: (list(v) if isinstance(v, tuple) else v) for k, v in c.items()})
    _finish(t, card, card.run(build), SURF, PITCH, (0, 48))


# ---------------------------------------------------------------- slow or stuck?

STALL_PHASE = 383                   # run 20261216-095323: the only phase that stalled on its own
SAMPLES, SAMPLE_US = 600, 10_000    # GUI_STAT every 10 ms for 6 s, timed by the agent (DELAY)
PATIENCE_S = 60
WRAP = dict(lead=VERT, lead_x=41, trail_x=40, cntl=BASE_CNTL)     # crossed by one: 8191 pixels a row
PATIENCE = {
    "p383": None,
    "wrap_1000": dict(WRAP, rows=1000),
    "wrap_4000": dict(WRAP, rows=4000),
    "wide_1000": dict(lead=VERT, lead_x=-2048, trail_x=2047, rows=1000, cntl=BASE_CNTL),  # 4095 a row, scissored
    "narrow_4000": dict(lead=VERT, lead_x=8, trail_x=40, rows=4000, cntl=BASE_CNTL),      # 32 a row
}


def _small_writes(w, c):
    M.trap_state(w, SURF, PITCH, lr(0, 63), tb(0, 47))
    err, inc, dec = c["lead"]
    w.regs_(((M.DST_BRES_ERR, err), (M.DST_BRES_INC, inc), (M.DST_BRES_DEC, dec), (M.DST_CNTL, c["cntl"]),
             (M.DST_Y_X_ALIAS, yx(c["lead_x"], 2)), (M.RED_START, 0x00FF0000), (M.GREEN_START, 0x00FF0000),
             (M.BLUE_START, 0x00FF0000), (M.TRAIL_BRES_ERR, 0xFFFFFFFF), (M.TRAIL_BRES_INC, 0),
             (M.TRAIL_BRES_DEC, 0xFFFFFFFE),
             (M.DST_BRES_LNTH, M.LOAD_TRAIL | ((c["trail_x"] & 0x7FFF) << 16) | M.DRAW_TRAP | c["rows"])))


@test(requires=M.RAGE2, cases=list(PATIENCE))
def rage2_stall_patience(t, case):
    """Is the stall slow or stuck? The draw is started, then GUI_STAT is read every 10 ms for 6 s inside
    one batch (the agent's DELAY times it, not the network), then polled for up to 60 s more (wall time).
    Calibration cases time known pixel counts: a span crossed by one (8191 pixels a row, wrapping),
    4095 a row mostly outside the scissor, and 32 a row."""
    import time
    card = M.Card(t)
    card.engine_reset()
    keep = _hw_debug(t, card)
    c = PATIENCE[case]

    def build(w):
        if c is None:
            s = _load()
            phases, first = _phases()
            _preamble(w)
            for tag, value in s["ops"][:first]:
                _write(w, tag, value, keep)
            w.drain(IDLE_US)
            for tag, value in s["ops"][STALL_PHASE:dict(phases)[STALL_PHASE]]:
                _write(w, tag, value, keep)
        else:
            M.base_state(w)
            M.clear(w, SURF, 48 * PITCH * 2)
            w.drain()
            _small_writes(w, c)
        reads = []
        for _ in range(SAMPLES):
            w.b.delay(SAMPLE_US)
            reads.append(w.b.read(card.regs + M.GUI_STAT))
        return reads

    t.result("setup", dict(case=case, samples=SAMPLES, sample_us=SAMPLE_US, small=c and dict(c, lead=list(c["lead"]))))
    t0 = time.monotonic()
    reads, stuck = card.run(build)
    if stuck is not None:
        t.result("stuck while being set up", stuck)
        return
    series, last = [], None
    for i, r in enumerate(reads):
        if r.value != last:
            series.append([(i + 1) * SAMPLE_US // 1000, r.value])
            last = r.value
    t.result("GUI_STAT series (ms, value at change)", series, busy_at_6s=bool(last & 1))
    done_ms = next((ms for ms, v in series if not v & 1), None)
    waited = None
    if last & 1:
        t1 = time.monotonic()
        while time.monotonic() - t1 < PATIENCE_S:
            try:
                card.rig.poll(card.regs + M.GUI_STAT, M.GUI_ACTIVE, 0, 5_000_000)
                waited = time.monotonic() - t1
                break
            except AgentError as e:
                if e.name != "TIMEOUT":
                    raise
    t.result("idle", {"within_6s_ms": done_ms, "after_6s_s": waited, "wall_s": time.monotonic() - t0},
             gave_up=bool(last & 1) and waited is None)
    if last & 1 and waited is None:
        card._recover(card.r(M.GUI_STAT))
    regs, _ = card.run(lambda w: {n: w.b.read(card.regs + getattr(M, n)) for n in AFTER})
    t.result("registers after", {n: r.value for n, r in regs.items()})
