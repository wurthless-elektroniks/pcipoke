"""Rage 128 GL 2D engine, engine probe plan step 1f+: mono expansion from
VRAM (open question 18).

A screen-to-screen blit whose source datatype is mono (GMC SRC_DATATYPE 0,
foreground/background, or 1, foreground/leave alone) and whose source is
memory (DP_SRC_SOURCE 2). ATI's guide says the chip can't expand mono data
from the frame buffer, only host data; MAME's atirage128 does; 86Box has no
such path and copies colour pixels whatever SRC_DATATYPE says.

The card does expand it (run 20261214-085220). Expected values are the
card's clean reading, "card" below:
  - source row r starts at SRC_OFFSET + r * (SRC_PITCH rounded down to 16)
    bytes: SRC_PITCH counts bytes here (8 pixels per unit at 1 bpp), rounded
    as colour pitches are;
  - pixel x of the row is bit (SRC_X + x) counted from the row start, LSB
    first in each byte, whatever BYTE_PIX_ORDER says;
  - set bits draw DP_SRC_FRGD_CLR, clear bits DP_SRC_BKGD_CLR (datatype 0)
    or nothing (1); the colour goes through the ROP as S; a ROP without S is
    a fill.
On top of that the card has defects (runs -085220 and -085649), which
nothing is known to meet (the guide calls the feature unsupported) and which
are left undefined here: their pixels aren't checked, and the image note
marks them undefined for a MAME comparison (undefined_rect()):
  - a row that continues past its first aligned 16-byte destination block,
    with SRC_X = 0 or a destination row that doesn't start on a 16-byte
    boundary, gets only the last byte of that block (the last two at 8 bpp
    with one of the two conditions, one with both), the right value; the
    rest of the block is left alone. Later blocks are right. SRC_X 1-128 on
    an aligned row, and rows within one block, are fine.
  - a source scissor that clips the row garbles it: blocks before the last
    one inside the clip get only their first byte or two, the last one is
    partly wrong.
  - right to left scrambles the row.
Every case logs a map of each row's 16-byte blocks ("blocks" in
results.jsonl): o right, . untouched, l only the last byte right, ? other.

Every case also logs which readings reproduce the card's picture ("fits"):
  card          as above
  mame          MAME before this step: row r at SRC_OFFSET + r * SRC_PITCH * 8
                bytes, BYTE_PIX_ORDER respected
  bytes         as card, pitch not rounded, BYTE_PIX_ORDER respected
  colour        a colour copy at the destination depth (86Box)
  nothing       the destination left alone

The destination is a 64x64 surface at VRAM offset 0 (DEFAULT_OFFSET/PITCH,
loaded by the GMC); the source a 32 KiB block of random bytes at 0x10000,
addressed through SRC_PITCH_OFFSET (offset in 32-byte units, pitch in bits
30:21). Both are read back before the blit; the destination after it.

  r128_mono_blit   the first round: depths 8/16/32, FG/BG and leave-alone,
                   LSB first, source X off a byte boundary, pitches
                   1/3/5/8/16, the source scissor, reverse directions, ROPs
                   with and without S
  r128_mono_probe  the defect: source X 0-128, destination X off a 16-byte
                   boundary, widths 1-64, source scissor edges, 8 and 16 bpp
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


R = _sibling("_rage128")

RAGE128_GL = dict(vendor=0x1002, device=0x5245)
PITCH_PX = 64
ROWS = 64
SRC_BASE = 0x10000
SRC_SIZE = 0x8000


def setup(t):
    if R.init_ok(t):
        R.Rage128(t.rig, t.device).engine_reset()


class Blit:
    """One mono blit's parameters."""

    def __init__(self, **kw):
        self.name = "argb8888"
        self.sx, self.sy, self.dx, self.dy, self.w, self.h = 0, 0, 8, 8, 40, 24
        self.pitch = 16                     # SRC_PITCH units
        self.src_off = SRC_BASE
        self.dtype = R.SRC_DATATYPE_MONO_FG_BG
        self.lsb = False
        self.fg, self.bg = 0xFFFFFFFF, 0
        self.rop = R.ROP_SRCCOPY
        self.xdir, self.ydir = 1, 1
        self.src_clip = None                # (right, bottom) through GMC SRC_CLIPPING
        for k, v in kw.items():
            if not hasattr(self, k):
                raise AttributeError(k)
            setattr(self, k, v)

    @property
    def bpp(self):
        return R.DATATYPE_BY_NAME[self.name][1]

    def writes(self):
        dtype = R.DATATYPE_BY_NAME[self.name][0]
        flags = R.GMC_DEFAULT_FLAGS | R.GMC_SRC_PITCH_OFFSET_CNTL
        if self.lsb:
            flags |= R.GMC_BYTE_PIX_ORDER
        if self.src_clip:
            flags |= R.GMC_SRC_CLIPPING
        w = [(R.DP_GUI_MASTER_CNTL, R.gmc(dtype, src_datatype=self.dtype, rop=self.rop, flags=flags)),
             (R.SRC_PITCH_OFFSET, (self.pitch & 0x3FF) << 21 | (self.src_off >> 5))]
        if self.src_clip:
            w.append((R.SRC_SC_BOTTOM_RIGHT, self.src_clip[1] << 16 | self.src_clip[0]))
        dirs = (R.DST_X_LEFT_TO_RIGHT if self.xdir > 0 else 0) | (R.DST_Y_TOP_TO_BOTTOM if self.ydir > 0 else 0)
        w += [(R.DP_SRC_FRGD_CLR, self.fg), (R.DP_SRC_BKGD_CLR, self.bg), (R.DP_BRUSH_FRGD_CLR, 0x5A5A5A5A),
              (R.DP_CNTL, dirs), (R.SRC_Y_X, self.sy << 16 | self.sx), (R.DST_Y_X, self.dy << 16 | self.dx),
              (R.DST_WIDTH_HEIGHT, self.w << 16 | self.h)]
        return w

    def describe(self):
        return dict(sx=self.sx, sy=self.sy, dx=self.dx, dy=self.dy, w=self.w, h=self.h, pitch=self.pitch,
                    src_off=self.src_off, dtype=self.dtype, lsb=self.lsb, rop=self.rop, xdir=self.xdir,
                    ydir=self.ydir, src_clip=self.src_clip, depth=self.name)


READINGS = ("card", "mame", "bytes", "colour", "nothing")


def model(reading, b, src, dst):
    """Draw blit b into dst (a _rage128.Surface) by one reading. src is the
    bytes of VRAM from SRC_BASE."""
    if reading == "nothing":
        return
    bpp, pm = b.bpp, (1 << (8 * b.bpp)) - 1
    row_bytes = {"card": b.pitch & ~15, "mame": b.pitch * 8, "bytes": b.pitch,
                 "colour": R.pitch_bytes(b.pitch, bpp)}[reading]
    lsb = True if reading == "card" else b.lsb
    right, bottom = b.src_clip if b.src_clip else (0x1FFF, 0x1FFF)
    uses_s = any(((b.rop >> i) & 1) != ((b.rop >> (i ^ 2)) & 1) for i in range(8))
    for row in range(b.h):
        for col in range(b.w):
            x, y = b.dx + col * b.xdir, b.dy + row * b.ydir
            sx, sy = b.sx + col * b.xdir, b.sy + row * b.ydir
            if not (0 <= x < PITCH_PX and 0 <= y < ROWS):
                continue
            d = dst.get(x, y)
            s = 0
            if uses_s:
                if sx < 0 or sy < 0 or sx > right or sy > bottom:
                    continue
                if reading == "colour":
                    o = b.src_off - SRC_BASE + sy * row_bytes + sx * bpp
                    s = int.from_bytes(src[o:o + bpp], "little") if 0 <= o and o + bpp <= len(src) else None
                    if s is None:
                        raise ValueError("source outside the prefilled block")
                else:
                    bit_pos = sx
                    o = b.src_off - SRC_BASE + sy * row_bytes + (bit_pos >> 3)
                    if not 0 <= o < len(src):
                        raise ValueError("source outside the prefilled block")
                    byte = src[o]
                    bit = (byte >> (bit_pos & 7)) & 1 if lsb else (byte >> (7 - (bit_pos & 7))) & 1
                    if not bit and b.dtype == R.SRC_DATATYPE_MONO_FG_LA:
                        continue
                    s = b.fg if bit else b.bg
            v = R.rop3(b.rop, 0x5A5A5A5A & pm, s & pm, d, 8 * bpp)
            dst.set(x, y, v)


def _cases(t):
    cases = ["fgbg-32", "fgbg-16", "fgbg-8", "fgla-32", "fgla-8", "lsb-32", "lsb-fgla-32",
             "sx3-32", "sx13-32", "sx29-lsb-32"]
    cases += [f"pitch{p}-32" for p in (1, 3, 5, 8)]
    cases += ["scissor-32", "revx-32", "revy-32", "revxy-32", "rop-xor-32", "rop-pat-32", "sy40-32",
              "offset-32"]
    return cases


@test(requires=RAGE128_GL, cases=_cases, seed=1)
def r128_mono_blit(t, case):
    """A mono blit from VRAM: NAME-DEPTH. fgbg/fgla: SRC_DATATYPE 0 or 1;
    lsb: BYTE_PIX_ORDER; sxN: source X = N; pitchN: SRC_PITCH = N (else 16);
    scissor: SRC_SC_BOTTOM_RIGHT through the middle of the source; revx/
    revy/revxy: right to left and/or bottom to top (start at the far
    corner); rop-xor: 0x66 (S^D); rop-pat: PATCOPY (no S); sy40: source Y 40;
    offset: source block at 0x12340 (a 32-byte unit not on a 1 KiB boundary).
    Expected: the card reading outside undefined_rect(); "fits" logs which
    readings match."""
    card = R.card_for(t)
    rng = t.rng
    parts = case.split("-")
    depth = {"32": "argb8888", "16": "rgb565", "8": "8bpp"}[parts[-1]]
    bpp = R.DATATYPE_BY_NAME[depth][1]
    kw = dict(name=depth, fg=R.random_colour(rng, bpp), bg=R.random_colour(rng, bpp))
    kind = parts[0]
    if "fgla" in parts:
        kw["dtype"] = R.SRC_DATATYPE_MONO_FG_LA
    if "lsb" in parts:
        kw["lsb"] = True
    if kind.startswith("sx") and kind[2:].isdigit():
        kw["sx"] = int(kind[2:])
    if kind.startswith("sy") and kind[2:].isdigit():
        kw["sy"] = int(kind[2:])
    if kind.startswith("pitch"):
        kw["pitch"] = int(kind[5:])
        kw["w"] = 24 if kw["pitch"] < 3 else 40
    if kind == "scissor":
        kw["src_clip"] = (20, 12)
    if kind.startswith("rev"):
        kw["xdir"] = -1 if "x" in kind[3:] else 1
        kw["ydir"] = -1 if "y" in kind[3:] else 1
        kw["dx"] = 8 + 39 if kw["xdir"] < 0 else 8
        kw["dy"] = 8 + 23 if kw["ydir"] < 0 else 8
        kw["sx"] = 39 if kw["xdir"] < 0 else 0
        kw["sy"] = 23 if kw["ydir"] < 0 else 0
    if kind == "rop":
        kw["rop"] = 0x66 if parts[1] == "xor" else R.ROP_PATCOPY
    if kind == "offset":
        kw["src_off"] = 0x12340
    b = Blit(**kw)
    _run(t, card, b)


def block_map(b, prefill, actual, expected):
    """Each row's aligned 16-byte destination blocks: o every byte as
    expected, . untouched where something was expected, l only the last byte
    of the block's part of the row as expected (the rest untouched), ?
    anything else. Blocks are read left to right."""
    bpp, pitch = b.bpp, PITCH_PX * b.bpp
    x0, x1 = sorted((b.dx, b.dx + (b.w - 1) * b.xdir))
    out = []
    for row in range(b.h):
        y = b.dy + row * b.ydir
        lo, hi = y * pitch + x0 * bpp, y * pitch + (x1 + 1) * bpp
        line = ""
        for blk in range(lo & ~15, hi, 16):
            a, z = max(blk, lo), min(blk + 16, hi)
            act, pre, exp = actual[a:z], prefill[a:z], expected[a:z]
            if act == exp:
                line += "o"
            elif act == pre:
                line += "."
            elif act[:-1] == pre[:-1] and act[-1:] == exp[-1:]:
                line += "l"
            else:
                line += "?"
        out.append(line)
    return out


def uses_source(b):
    return any(((b.rop >> i) & 1) != ((b.rop >> (i ^ 2)) & 1) for i in range(8))


def undefined_rect(b):
    """(x, y, w, h) of the pixels the card's defects leave undefined, or None."""
    if not uses_source(b):
        return None
    top = min(b.dy, b.dy + (b.h - 1) * b.ydir)
    left = min(b.dx, b.dx + (b.w - 1) * b.xdir)
    if b.xdir < 0:
        return (left, top, b.w, b.h)
    if b.src_clip and (b.sx + b.w - 1 > b.src_clip[0] or max(b.sy, b.sy + (b.h - 1) * b.ydir) > b.src_clip[1]):
        return (left, top, b.w, b.h)
    lo, hi = b.dx * b.bpp, (b.dx + b.w) * b.bpp        # within the row (rows start 16-byte aligned)
    first_end = (lo & ~15) + 16
    if hi > first_end and (b.sx == 0 or lo % 16):
        return (b.dx, top, (first_end - lo + b.bpp - 1) // b.bpp, b.h)
    return None


def _run(t, card, b, check=True):
    """Prefill, blit, read back; log fits, rows and blocks; check against
    the card reading outside undefined_rect() (unless check is False)."""
    rng = t.rng
    bpp = b.bpp
    depth = b.name
    dst = bytes(rng.getrandbits(8) for _ in range(PITCH_PX * bpp * ROWS))
    src = bytes(rng.getrandbits(8) for _ in range(SRC_SIZE))
    t.rig.write_block(card.vram, dst, 4)
    t.rig.write_block(card.vram + SRC_BASE, src, 4)
    if t.rig.read_block(card.vram, len(dst), 4) != dst or t.rig.read_block(card.vram + SRC_BASE, SRC_SIZE, 4) != src:
        raise RuntimeError("VRAM didn't hold the prefill")
    with t.rig.batch() as bt:
        card.queue_writes(bt, card.default_state(R.DATATYPE_BY_NAME[depth][0], PITCH_PX, 0) + b.writes())
    card.finish()
    undef = undefined_rect(b)
    extra = {"undefined": ",".join(str(v) for v in undef)} if undef else {}
    t.stream_note("image", format=depth, pitch=PITCH_PX * bpp, **extra)
    actual = t.rig.read_block(card.vram, len(dst), 4)

    surfaces = {}
    for reading in READINGS:
        s = R.Surface(dst, PITCH_PX * bpp, bpp)
        try:
            model(reading, b, src, s)
        except ValueError:
            continue
        surfaces[reading] = s
    fits = [r for r, s in surfaces.items() if bytes(s.data) == bytes(actual)]
    before = R.Surface(dst, PITCH_PX * bpp, bpp)
    after = R.Surface(actual, PITCH_PX * bpp, bpp)
    pm = (1 << (8 * bpp)) - 1
    classes = []
    for row in range(b.h):
        line = ""
        for col in range(b.w):
            x, y = b.dx + col * b.xdir, b.dy + row * b.ydir
            v = after.get(x, y)
            line += ("." if v == before.get(x, y) else "F" if v == b.fg & pm else "B" if v == b.bg & pm else "?")
        classes.append(line)
    t.result("fits", fits)
    t.result("rows", classes, **b.describe())
    t.result("blocks", block_map(b, dst, actual, bytes(surfaces["card"].data)), **b.describe())
    if check:
        exp = R.Surface(surfaces["card"].data, PITCH_PX * bpp, bpp)
        if undef:
            ux, uy, uw, uh = undef
            for y in range(uy, uy + uh):
                o, z = y * PITCH_PX * bpp + ux * bpp, y * PITCH_PX * bpp + (ux + uw) * bpp
                exp.data[o:z] = actual[o:z]
        R.check_pixels(t, exp, actual, dict(b.describe(), undefined=undef))


# ------------------------------------------------------------ the defect

def _probe_cases(t):
    cases = [f"sx{n}" for n in (0, 1, 2, 4, 7, 8, 9, 15, 16, 24, 31, 32, 33, 40, 64, 128)]
    cases += [f"dx{d}-sx{n}" for d in (9, 10, 11, 12) for n in (0, 3)]
    cases += [f"w{n}-sx{s}" for n in (1, 3, 4, 5, 8, 16, 17, 32, 33, 64) for s in (0, 3)]
    cases += [f"sc{r}-sx{n}" for r, n in ((20, 3), (23, 0), (24, 0), (35, 0), (35, 3), (500, 0), (8, 0))]
    cases += ["d8-sx8", "d8-sx0-dx16", "d16-sx8", "d16-sx16", "sy5-sx0", "fgla-sx0", "fgla-sx8"]
    return cases


@test(requires=RAGE128_GL, cases=_probe_cases, seed=1)
def r128_mono_probe(t, case):
    """Where the defect strikes. Defaults: 32 bpp, source (0, 0), destination
    (8, 8), 40x12, pitch 16, FG/BG. sxN: source X = N; dxD-sxN: destination
    X = D (D * 4 bytes, off a 16-byte boundary for 9-11); wN-sxS: width N;
    scR-sxN: source scissor right = R (bottom 63); dDEPTH-...: 8 or 16 bpp;
    sy5: source Y 5; fgla: leave-alone. Expected: the card reading outside
    undefined_rect(); the "blocks" results map where the defects hit."""
    card = R.card_for(t)
    rng = t.rng
    parts = case.split("-")
    depth = "argb8888"
    kw = dict(w=40, h=12)
    for p in parts:
        if p.startswith("sx"):
            kw["sx"] = int(p[2:])
        elif p.startswith("sy"):
            kw["sy"] = int(p[2:])
        elif p.startswith("dx"):
            kw["dx"] = int(p[2:])
        elif p.startswith("w"):
            kw["w"] = int(p[1:])
        elif p.startswith("sc"):
            kw["src_clip"] = (int(p[2:]), 63)
        elif p.startswith("d") and p[1:].isdigit():
            depth = {"8": "8bpp", "16": "rgb565"}[p[1:]]
        elif p == "fgla":
            kw["dtype"] = R.SRC_DATATYPE_MONO_FG_LA
    if kw.get("dx", 8) + kw["w"] > PITCH_PX:
        kw["dx"] = PITCH_PX - kw["w"]
    bpp = R.DATATYPE_BY_NAME[depth][1]
    kw.update(name=depth, fg=R.random_colour(rng, bpp), bg=R.random_colour(rng, bpp))
    _run(t, card, Blit(**kw))
