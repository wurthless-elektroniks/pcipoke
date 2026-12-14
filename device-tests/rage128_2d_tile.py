"""Rage 128 GL 2D engine, engine probe plan step 1g: tiled surfaces.

The 2D engine draws to and reads from tiled surfaces, and the host sees tiled
memory as linear through the SURFACE0-3 windows (0x0B00-0x0B3C).

Measured (runs 20261214-131454, -132447, -133029 and -133436; expected values
follow; one rule fits every case of all four runs):
  - pitches are rounded down to 16 bytes first, as everywhere in the 2D
    engine (only 8 bpp is affected); reg = the pitch register after that.
  - tiles are 64 bytes x 16 lines (1 KiB); byte xb of line y is at
    L = S * (y / 16) + 1024 * (xb / 64) + 64 * (y % 16) + xb % 64 from the
    base, where the tile-row stride S is 16 times the pitch with the
    register's bit 0 dropped: 16 * (reg & ~1) * 8 * bytes per pixel. For a
    pitch that is a multiple of 64 bytes that is just 16 * pitch (MAME's
    formula); otherwise tiles of neighbouring rows overlap or straddle
    1 KiB boundaries.
  - in the tile rows where y / 16 + (reg & 1) is odd, the ABSOLUTE address
    base + L is XORed with mask << 10, the mask set by how far
    floor(pitch / 64) and the base (in KiB) are both aligned: to 2 or 4 KiB
    -> 1, to 8 KiB or more -> 5, less (or a base off a 1 KiB boundary) ->
    0. Engine and windows alike; card_tile_offset().
  - the tile flag is DST_PITCH / SRC_PITCH bit 16 (loaded by
    DST/SRC_PITCH_OFFSET bit 31, reads back; a GMC default load copies
    DEFAULT_PITCH bit 16 into it). DST_PITCH bits 18:17 multiply the
    destination pitch: 1 -> x2, 2 -> x4, 3 -> x1 (tiled or not, 8/16/32
    bpp); they are sticky: neither DST_PITCH_OFFSET, a GMC load nor an
    engine soft reset touches them, only DST_PITCH writes (_rage128
    default_state() now writes DST_PITCH 0 first). SRC_PITCH keeps only
    bit 16. DP_CNTL bits 3/4 do nothing.
  - SURFACE_DELAY bit 8 (SURF_TRANSLATION_DIS) set turns every window off
    (the card came up with 0x131); MM_DATA accesses through the aperture
    bit ARE translated; the upper bound is exclusive. SURFACEn_LOWER/
    UPPER_BOUND keep bits 25:6, SURFACEn_INFO 4:0, SURFACE_DELAY 8:0.
  - not checked: 3D surfaces (colour, Z, textures), 24 bpp, scanout.

r128_tile_map writes a coordinate image (each dword = tag << 24 | its own
linear offset) through a window, or has the engine blit it into a tiled
destination, reads the raw block and checks every dword against
card_tile_offset(); "xor" logs, per tile row, each tile's XOR in 1 KiB units
against the unswizzled layout.

Engine cases use a destination at 0x20000 (+ a base offset) and a source at
0x10000, prefilled with random bytes and read back before drawing; "fits"
logs every unswizzled tile geometry ("WxH"), "card" and "linear" that
reproduce the card (at the unmultiplied pitch). Window cases work at 8 MiB.
Every window case, and setup(), turns all four windows off and puts
SURFACE_DELAY back to the value read at the start of the run.
"""
import collections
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

MM_INDEX = 0x0000
MM_DATA = 0x0004
MM_APER = 1 << 31
SURFACE_DELAY = 0x0B00
SURF_TRANSLATION_DIS = 1 << 8
SURFACE_LOWER = [0x0B04 + 0x10 * n for n in range(4)]
SURFACE_UPPER = [0x0B08 + 0x10 * n for n in range(4)]
SURFACE_INFO = [0x0B0C + 0x10 * n for n in range(4)]
SURFACE_NAMES = {SURFACE_DELAY: "SURFACE_DELAY"}
for _n in range(4):
    SURFACE_NAMES.update({SURFACE_LOWER[_n]: f"SURFACE{_n}_LOWER_BOUND", SURFACE_UPPER[_n]: f"SURFACE{_n}_UPPER_BOUND",
                          SURFACE_INFO[_n]: f"SURFACE{_n}_INFO"})
# what reads back (run 20261214-131454)
SURFACE_KEEP = {SURFACE_DELAY: 0x1FF}
for _n in range(4):
    SURFACE_KEEP.update({SURFACE_LOWER[_n]: 0x03FFFFC0, SURFACE_UPPER[_n]: 0x03FFFFC0, SURFACE_INFO[_n]: 0x1F})
# PITCHSEL -> bytes per line (the manual; 0 = no translation)
PITCHSEL = {1: 64, 2: 128, 3: 256, 4: 512, 5: 1024, 6: 2048, 7: 4096, 8: 640, 9: 1280, 10: 2560, 11: 5120,
            12: 1600, 13: 3200, 14: 6400, 15: 832, 16: 1664, 17: 3328, 18: 1920, 19: 3840}
CODE_OF = {v: k for k, v in PITCHSEL.items()}

DST_BASE = 0x20000
SRC_BASE = 0x10000
WIN_BASE = 0x800000
ROWS = 32                           # two 16-line tile rows

_STATE = {}                         # SURFACE_DELAY at the start of the run


def _surface_off_writes():
    w = []
    for n in range(4):
        w += [(SURFACE_INFO[n], 0), (SURFACE_LOWER[n], 0), (SURFACE_UPPER[n], 0)]
    return w


def _surfaces_off(t):
    """All four windows off, SURFACE_DELAY back to the run's first value."""
    card = R.Rage128(t.rig, t.device)
    with t.rig.batch() as b:
        for reg, v in _surface_off_writes():
            b.write32(card.regs + reg, v)
        if "delay" in _STATE:
            b.write32(card.regs + SURFACE_DELAY, _STATE["delay"])


def setup(t):
    if R.init_ok(t):
        card = R.Rage128(t.rig, t.device)
        if "delay" not in _STATE:
            _STATE["delay"] = card.r(SURFACE_DELAY)
        _surfaces_off(t)
        card.engine_reset()


# ------------------------------------------------------------ layouts

def tile_offset(xb, y, pitch, w=64, h=16):
    """Byte offset of byte xb of line y: W-byte x H-line tiles stored row by
    row, no swizzle (w=64, h=16 is MAME's / 86Box's layout)."""
    return h * pitch * (y // h) + w * h * (xb // w) + w * (y % h) + xb % w


def _tz(n):
    """Trailing zero bits; plenty for 0."""
    return (n & -n).bit_length() - 1 if n else 64


def swap_mask(pitch, base):
    """What the 1 KiB tile index of a swapped tile row is XORed with: set by
    how far both the pitch (in 64-byte tiles, rounded down) and the base (in
    KiB) are aligned: 2 KiB or 4 KiB -> 1, 8 KiB or more -> 5, less (or a
    base off a 1 KiB boundary) -> 0 (runs 20261214-131454, -132447)."""
    if base % 1024:
        return 0
    k = min(_tz(pitch // 64), _tz(base // 1024))
    return 0 if k == 0 else 1 if k < 3 else 5


def eff_pitch(pitch, bpp):
    """The byte pitch the card uses: rounded down to 16 bytes (only matters
    at 8 bpp)."""
    return pitch & ~15


def card_tile_offset(xb, y, pitch, base=0, bpp=4):
    """The card's offset (from base) of byte xb of line y in a tiled surface
    at base with a pitch of pitch bytes (already rounded) at bpp bytes per
    pixel; see the module docstring."""
    reg = pitch // (8 * bpp)
    tr = y // 16
    off = 16 * (reg & ~1) * 8 * bpp * tr + 1024 * (xb // 64) + 64 * (y % 16) + xb % 64
    if (tr + reg) & 1:
        off = ((base + off) ^ (swap_mask(pitch, base) << 10)) - base
    return off


# DST_PITCH bits 18:17: what the destination pitch is multiplied by (runs
# 20261214-132447 and -133029)
DST_PITCH_MUL = {0: 1, 1: 2, 2: 4, 3: 1}


GEOMETRIES = ["card"] + [(w, h) for w in (16, 32, 64, 128, 256) for h in (4, 8, 16, 32)]


def layout_offset(geom, xb, y, pitch, base=0, bpp=4):
    if geom == "linear":
        return y * pitch + xb
    if geom == "card":
        return card_tile_offset(xb, y, pitch, base, bpp)
    w, h = geom
    return tile_offset(xb, y, pitch, w, h)


def geom_name(geom):
    return geom if isinstance(geom, str) else f"{geom[0]}x{geom[1]}"


def card_geom(tiled, pitch):
    return "card" if tiled else "linear"


# ------------------------------------------------------------ register readback

READBACK_CASES = list(SURFACE_NAMES.values())
BY_NAME = {v: k for k, v in SURFACE_NAMES.items()}


@test(requires=RAGE128_GL, cases=READBACK_CASES, seed=1)
def r128_tile_readback(t, case):
    """Write values to one SURFACE register and read it back; every window is
    off again afterwards (INFO = 0) and SURFACE_DELAY back to its first
    value. SURFACE_DELAY gets 0, 0x1FF and 0x0A7 (no all-ones: its fields are
    delays); the window registers 0, all ones and two random values, with
    INFO written last as 0 so no window stays on. Nothing touches VRAM
    meanwhile. Expected: the card (bounds 25:6, INFO 4:0, DELAY 8:0)."""
    card = R.card_for(t)
    reg = BY_NAME[case]
    if reg == SURFACE_DELAY:
        values = [0, 0x1FF, 0x0A7]
    else:
        values = [0, 0xFFFFFFFF, t.rng.getrandbits(32), t.rng.getrandbits(32)]
    with t.rig.batch() as b:
        reads = []
        for v in values:
            b.write32(card.regs + reg, v)
            reads.append(b.read32(card.regs + reg))
        for r2, v in _surface_off_writes():
            b.write32(card.regs + r2, v)
        b.write32(card.regs + SURFACE_DELAY, _STATE.get("delay", 0))
    for v, r in zip(values, reads):
        t.check(f"{case} after writing {v:#010x}", expected=v & SURFACE_KEEP[reg], actual=r.value)
    t.result("read back", [r.value for r in reads], written=values, delay_at_start=_STATE.get("delay"))


# ------------------------------------------------------------ where the tile flag lives

FLAG_CASES = ["dst-tile", "dst-linear", "src-tile", "src-linear", "dst-pitch-hi", "default-bit16",
              "dst-pitch-clear", "src-pitch-clear", "src-pitch-hi", "dst-pitch-hi-po", "dst-pitch-hi-gmc",
              "dst-pitch-hi-reset"]


@test(requires=RAGE128_GL, cases=FLAG_CASES, seed=1)
def r128_tile_flags(t, case):
    """dst-tile / dst-linear: DST_PITCH_OFFSET with bit 31 set or clear, then
    DST_PITCH and DST_OFFSET read; src-*: the same for SRC. dst-pitch-hi /
    src-pitch-hi: DST_PITCH / SRC_PITCH written with bits 18:16 = 5, then
    read. default-bit16: DEFAULT_PITCH with bit 16, a GMC load, then
    DST_PITCH and SRC_PITCH read. *-pitch-clear: a tiled PITCH_OFFSET, then
    the PITCH written without bit 16 and read. dst-pitch-hi-po / -gmc:
    DST_PITCH bits 18:17 set, then a DST_PITCH_OFFSET write / a GMC default
    load, then DST_PITCH read; dst-pitch-hi-reset: DST_PITCH 18:16 set, an
    engine soft reset (engine_reset()), DST_PITCH read. Expected: the card
    (bit 16 = the tile flag; DST_PITCH keeps 18:16 and neither
    PITCH_OFFSET nor a GMC load touches 18:17; SRC_PITCH bit 16 only);
    guessed: the soft reset leaves DST_PITCH alone."""
    card = R.card_for(t)
    rng = t.rng
    pitch, offset = rng.randrange(1, 0x400), rng.randrange(0, 0x100000)
    po = pitch << 21 | offset
    if case in ("dst-tile", "dst-linear"):
        tile = case == "dst-tile"
        writes = [(R.DST_PITCH, 0), (R.DST_PITCH_OFFSET, po | (tile << 31))]
        exp = {R.DST_PITCH: pitch | tile << 16, R.DST_OFFSET: offset << 5}
    elif case in ("src-tile", "src-linear"):
        tile = case == "src-tile"
        writes = [(R.SRC_PITCH_OFFSET, po | (tile << 31))]
        exp = {R.SRC_PITCH: pitch | tile << 16, R.SRC_OFFSET: offset << 5}
    elif case == "dst-pitch-hi":
        writes = [(R.DST_PITCH, 5 << 16 | pitch)]
        exp = {R.DST_PITCH: 5 << 16 | pitch}
    elif case == "src-pitch-hi":
        writes = [(R.SRC_PITCH, 5 << 16 | pitch)]
        exp = {R.SRC_PITCH: 1 << 16 | pitch}
    elif case == "dst-pitch-hi-po":
        writes = [(R.DST_PITCH, 6 << 16 | pitch), (R.DST_PITCH_OFFSET, po | 1 << 31)]
        exp = {R.DST_PITCH: 7 << 16 | pitch}
    elif case == "dst-pitch-hi-gmc":
        writes = [(R.DST_PITCH, 7 << 16), (R.DEFAULT_PITCH, pitch), (R.DP_GUI_MASTER_CNTL, R.gmc(6))]
        exp = {R.DST_PITCH: 6 << 16 | pitch}
    elif case == "dst-pitch-hi-reset":
        card.w(R.DST_PITCH, 7 << 16 | pitch)
        card.engine_reset()
        writes = []
        exp = {R.DST_PITCH: 7 << 16 | pitch}
    elif case == "dst-pitch-clear":
        writes = [(R.DST_PITCH_OFFSET, po | 1 << 31), (R.DST_PITCH, pitch)]
        exp = {R.DST_PITCH: pitch}
    elif case == "src-pitch-clear":
        writes = [(R.SRC_PITCH_OFFSET, po | 1 << 31), (R.SRC_PITCH, pitch)]
        exp = {R.SRC_PITCH: pitch}
    else:
        writes = [(R.DST_PITCH, 0), (R.DEFAULT_PITCH, 1 << 16 | pitch), (R.DP_GUI_MASTER_CNTL, R.gmc(6))]
        exp = {R.DST_PITCH: 1 << 16 | pitch, R.SRC_PITCH: 1 << 16 | pitch, R.DEFAULT_PITCH: 1 << 16 | pitch}
    with t.rig.batch() as b:
        card.queue_writes(b, writes)
        card.wait_idle(b)
        got = {reg: b.read32(card.regs + reg) for reg in exp}
        card.queue_writes(b, card.default_state(6))
        card.wait_idle(b)
    for reg in exp:
        t.check(f"{R.NAMES[reg]}", expected=exp[reg], actual=got[reg].value, inputs=dict(written=writes))
    t.result("read", {R.NAMES[reg]: got[reg].value for reg in exp}, pitch=pitch, offset=offset)


# ------------------------------------------------------------ engine blits

class Job:
    """A blit (or fill) between a source at SRC_BASE and a destination at
    DST_BASE, each with its own pitch (bytes) and tile bit."""

    def __init__(self, **kw):
        self.name = "argb8888"
        self.pitch = 512                    # bytes, both surfaces
        self.dst_tile, self.src_tile = True, False
        self.dst_off, self.src_off = DST_BASE, SRC_BASE
        self.x, self.y, self.w, self.h = 3, 2, 40, 27
        self.sx, self.sy = 5, 1
        self.fill = None                    # a colour: a solid fill instead of a blit
        self.cntl_extra = 0                 # DP_CNTL bits besides the directions
        self.default_tile = False           # destination through the GMC default load, DEFAULT_PITCH bit 16
        self.dst_pitch_hi = None            # DST_PITCH bits 18:16 written after the PITCH_OFFSET
        self.src_pitch_hi = None            # SRC_PITCH bits 18:16 likewise
        self.undefined = False              # card behaviour not known: log only
        for k, v in kw.items():
            if not hasattr(self, k):
                raise AttributeError(k)
            setattr(self, k, v)

    @property
    def bpp(self):
        return R.DATATYPE_BY_NAME[self.name][1]

    @property
    def units(self):
        return self.pitch // (8 * self.bpp)

    @property
    def dst_tiled(self):
        """The card: DST_PITCH bit 16 at the time of the draw."""
        if self.dst_pitch_hi is not None:
            return bool(self.dst_pitch_hi & 1)
        return self.default_tile or self.dst_tile

    @property
    def dst_mul(self):
        """DST_PITCH bits 18:17 at the time of the draw: the pitch multiplier."""
        return DST_PITCH_MUL[(self.dst_pitch_hi or 0) >> 1]

    @property
    def src_tiled(self):
        if self.src_pitch_hi is not None:
            return bool(self.src_pitch_hi & 1)
        return self.src_tile

    def writes(self):
        dtype = R.DATATYPE_BY_NAME[self.name][0]
        flags = R.GMC_DEFAULT_FLAGS | R.GMC_SRC_PITCH_OFFSET_CNTL
        w = []
        if self.default_tile:
            w += [(R.DEFAULT_OFFSET, self.dst_off), (R.DEFAULT_PITCH, 1 << 16 | self.units)]
        else:
            flags |= R.GMC_DST_PITCH_OFFSET_CNTL
        rop = R.ROP_PATCOPY if self.fill is not None else R.ROP_SRCCOPY
        w.append((R.DP_GUI_MASTER_CNTL, R.gmc(dtype, rop=rop, flags=flags)))
        w.append((R.SRC_PITCH_OFFSET, self.src_tile << 31 | self.units << 21 | self.src_off >> 5))
        if not self.default_tile:
            w.append((R.DST_PITCH_OFFSET, self.dst_tile << 31 | self.units << 21 | self.dst_off >> 5))
        if self.dst_pitch_hi is not None:
            w.append((R.DST_PITCH, self.dst_pitch_hi << 16 | self.units))
        if self.src_pitch_hi is not None:
            w.append((R.SRC_PITCH, self.src_pitch_hi << 16 | self.units))
        w += [(R.DP_BRUSH_FRGD_CLR, self.fill or 0),
              (R.DP_CNTL, R.DST_X_LEFT_TO_RIGHT | R.DST_Y_TOP_TO_BOTTOM | self.cntl_extra),
              (R.SRC_Y_X, self.sy << 16 | self.sx), (R.DST_Y_X, self.y << 16 | self.x),
              (R.DST_WIDTH_HEIGHT, self.w << 16 | self.h)]
        return w

    def describe(self):
        return dict(depth=self.name, pitch=self.pitch, dst_tile=self.dst_tile, src_tile=self.src_tile,
                    dst_off=self.dst_off, x=self.x, y=self.y, w=self.w, h=self.h, sx=self.sx, sy=self.sy,
                    fill=self.fill, cntl_extra=self.cntl_extra, default_tile=self.default_tile,
                    dst_pitch_hi=self.dst_pitch_hi, src_pitch_hi=self.src_pitch_hi)


def model_job(j, src_raw, dst_raw, dst_geom, src_geom, dst_mul=1):
    """The destination block after the job, the destination laid out by
    dst_geom at dst_mul times the pitch and the source read by src_geom.
    Writes past the block are left out."""
    out = bytearray(dst_raw)
    bpp = j.bpp
    pitch = eff_pitch(j.pitch, bpp)
    for row in range(j.h):
        for col in range(j.w):
            if j.fill is not None:
                px = (j.fill & ((1 << (8 * bpp)) - 1)).to_bytes(bpp, "little")
            else:
                so = layout_offset(src_geom, (j.sx + col) * bpp, j.sy + row, pitch, j.src_off, bpp)
                px = src_raw[so:so + bpp]
            do = layout_offset(dst_geom, (j.x + col) * bpp, j.y + row, pitch * dst_mul, j.dst_off, bpp)
            if do + bpp <= len(out):
                out[do:do + bpp] = px
    return bytes(out)


def run_job(t, card, j):
    rng = t.rng
    size = j.pitch * ROWS
    dst = bytes(rng.getrandbits(8) for _ in range(size))
    src = bytes(rng.getrandbits(8) for _ in range(size))
    t.rig.write_block(card.vram + j.dst_off, dst, 4)
    t.rig.write_block(card.vram + j.src_off, src, 4)
    if (t.rig.read_block(card.vram + j.dst_off, size, 4) != dst
            or t.rig.read_block(card.vram + j.src_off, size, 4) != src):
        raise RuntimeError("VRAM didn't hold the prefill")
    dtype = R.DATATYPE_BY_NAME[j.name][0]
    with t.rig.batch() as b:
        card.queue_writes(b, card.default_state(dtype) + j.writes())
    card.finish()
    if j.undefined:
        t.stream_note("image", format=j.name, pitch=j.pitch, undefined=f"0,0,{j.pitch // j.bpp},{ROWS}")
    actual = t.rig.read_block(card.vram + j.dst_off, size, 4)

    expected = model_job(j, src, dst, card_geom(j.dst_tiled, j.pitch), card_geom(j.src_tiled, j.pitch), j.dst_mul)
    geoms = ["linear"] + GEOMETRIES
    src_geoms = geoms if (j.src_tile or j.src_pitch_hi) else ["linear"]
    dst_geoms = geoms if (j.dst_tile or j.default_tile or j.dst_pitch_hi or j.cntl_extra) else ["linear"]
    fits = []
    for dg in dst_geoms:
        for sg in src_geoms:
            if model_job(j, src, dst, dg, sg) == actual:
                fits.append(f"dst {geom_name(dg)} src {geom_name(sg)}")
    changed = sum(1 for a, b in zip(dst, actual) if a != b)
    t.result("fits", fits, changed=changed)
    if not fits and j.bpp == 4 and j.fill is None:
        # where the first few source pixels went, for working the layout out by hand
        found = []
        for row, col in ((0, 0), (0, 1), (0, 16), (0, 17), (1, 0), (15, 0), (16, 0), (16, 20)):
            if row >= j.h or col >= j.w:
                continue
            so = layout_offset(card_geom(j.src_tiled, j.pitch), (j.sx + col) * 4, j.sy + row, j.pitch, j.src_off)
            px = src[so:so + 4]
            found.append(dict(row=row, col=col, at=[i for i in range(0, size, 4) if actual[i:i + 4] == px][:4]))
        t.result("where", found)
    if j.undefined:
        t.note("undefined: not checked")
        return
    t.check("destination", expected=expected, actual=actual, inputs=j.describe())


DST_CASES = ["32-p512", "32-p256", "32-p320", "32-p288", "16-p256", "16-p512", "8-p256", "8-p512",
             "32-p512-off", "32-p512-fill", "32-p256-wide", "32-p512-defbit16", "32-p512-pitchhi1",
             "32-p512-pitchhi7", "32-p512-cntl8", "32-p512-cntl16", "32-p512-lin-cntl24",
             "32-p512-pitchhi0", "32-p512-pitchhi2", "32-p512-pitchhi4", "32-p512-pitchhi3", "32-p512-pitchhi5",
             "32-p512-lin-pitchhi1", "32-p512-lin-pitchhi2", "32-p512-lin-pitchhi6",
             # run 20261214-132447 follow-ups: the pitch multiplier at other
             # pitches and depths, swaps with other bases and odd pitches
             "32-p256-pitchhi6", "32-p256-lin-pitchhi4", "8-p512-lin-pitchhi2", "16-p256-pitchhi3",
             "32-p512-fill-pitchhi2", "32-p384-pitchhi7", "8-p288", "16-p288", "8-p160", "16-p96",
             "32-p512-b1800", "32-p768-b2000", "32-p256-b3000", "8-p1024-b800",
             # run 20261214-133029 follow-ups: odd pitch registers at 8/16 bpp
             "8-p200", "16-p208", "16-p336-pitchhi3"]


def _job_from(case, rng, **base):
    parts = case.split("-")
    depth = {"32": "argb8888", "16": "rgb565", "8": "8bpp"}[parts[0]]
    pitch = int(parts[1][1:])
    kw = dict(name=depth, pitch=pitch)
    kw.update(base)
    bpp = R.DATATYPE_BY_NAME[depth][1]
    px = pitch // bpp
    kw.setdefault("w", min(40, px - 8))
    for p in parts[2:]:
        if p == "off":
            kw["dst_off"] = DST_BASE + 0x2A0             # a 32-byte unit, not on a 1 KiB boundary
        elif p.startswith("b"):
            kw["dst_off"] = DST_BASE + int(p[1:], 16)
        elif p == "fill":
            kw["fill"] = R.random_colour(rng, bpp)
        elif p == "wide":
            kw.update(x=0, w=px - 6, sx=6)
        elif p == "defbit16":
            kw["default_tile"] = True
        elif p.startswith("pitchhi"):
            kw["dst_pitch_hi"] = int(p[7:])
        elif p.startswith("srchi"):
            kw["src_pitch_hi"] = int(p[5:])
        elif p.startswith("cntl"):
            kw["cntl_extra"] = int(p[4:])
        elif p == "lin":
            kw["dst_tile"] = False
    return Job(**kw)


@test(requires=RAGE128_GL, cases=DST_CASES, seed=1)
def r128_tile_dst(t, case):
    """A blit from a linear source to a tiled destination (DST_PITCH_OFFSET
    bit 31), both at the same pitch: DEPTH-pPITCH[-VARIANT]. off: the
    destination at 0x202A0; fill: a solid fill instead; wide: across the
    whole pitch; defbit16: the destination through the GMC default load with
    DEFAULT_PITCH bit 16 set (no tile bit anywhere else); pitchhiN:
    DST_PITCH bits 18:16 = N written after the PITCH_OFFSET; cntlN: DP_CNTL
    bits 3/4 (8 = DST_X_TILE, 16 = DST_Y_TILE, 24 both); lin: the
    PITCH_OFFSET linear. Expected: the card as far as known (tiled iff
    DST_PITCH bit 16, laid out by card_tile_offset(), pitch times the
    DST_PITCH 18:17 multiplier). bBASE: the destination BASE bytes past
    0x20000. "fits" logs every geometry that reproduces the
    card."""
    card = R.card_for(t)
    run_job(t, card, _job_from(case, t.rng))


SRC_CASES = ["32-p512", "32-p256", "32-p288", "16-p256", "8-p512", "32-p512-wide", "32-p512-srchi0",
             "32-p512-lin-srchi1"]


@test(requires=RAGE128_GL, cases=SRC_CASES, seed=1)
def r128_tile_src(t, case):
    """A blit from a tiled source (SRC_PITCH_OFFSET bit 31) to a linear
    destination at the same pitch. srchiN: SRC_PITCH bits 18:16 = N written
    after the PITCH_OFFSET; lin: the source PITCH_OFFSET linear. Expected:
    the card as far as known; "fits" as above."""
    card = R.card_for(t)
    kw = dict(src_tile="lin" not in case.split("-"), dst_tile=False)
    run_job(t, card, _job_from(case.replace("-lin", ""), t.rng, **kw))


@test(requires=RAGE128_GL, cases=["32-p512", "8-p256", "32-p288"], seed=1)
def r128_tile_both(t, case):
    """A blit from a tiled source to a tiled destination. Expected: the card
    as far as known."""
    card = R.card_for(t)
    run_job(t, card, _job_from(case, t.rng, src_tile=True, dst_tile=True))


# ------------------------------------------------------------ SURFACE windows

WINDOW_CASES = ["p512-on", "p512-dis", "p128-on", "p640-on", "p832-on", "p4096-on", "p512-mmdata",
                "p512-engine", "p512-upper"]


@test(requires=RAGE128_GL, cases=WINDOW_CASES, seed=1)
def r128_tile_window(t, case):
    """A SURFACE0 window over [8 MiB, 8 MiB + 32 lines) at PITCH bytes:
    pPITCH-MODE. on: SURFACE_DELAY bit 8 (SURF_TRANSLATION_DIS) clear; dis:
    set. The block is prefilled with the window off, then a random linear
    image is written through the window (aperture 0) and read back through
    it, then the window is turned off and the block read raw. mmdata: eight
    dwords written through MM_INDEX/MM_DATA (aperture bit set) instead.
    engine: the 2D engine blits a random linear image into the block as a
    tiled surface (DST_PITCH_OFFSET bit 31), and the block is read through
    the window. upper: one dword just below UPPER and one at UPPER.
    Expected: the card (translation only with bit 8 clear, MM_DATA
    translated, card_tile_offset(), upper bound exclusive). "fits" logs
    tiled or linear for where the writes landed."""
    card = R.card_for(t)
    rng = t.rng
    parts = case.split("-")
    pitch, mode = int(parts[0][1:]), parts[1]
    size = pitch * ROWS
    lower, upper = WIN_BASE, WIN_BASE + size
    delay = _STATE.get("delay", 0)
    delay = (delay | SURF_TRANSLATION_DIS) if mode == "dis" else (delay & ~SURF_TRANSLATION_DIS)
    window_on = [(SURFACE_DELAY, delay), (SURFACE_LOWER[0], lower), (SURFACE_UPPER[0], upper),
                 (SURFACE_INFO[0], CODE_OF[pitch])]
    raw0 = bytes(rng.getrandbits(8) for _ in range(size))
    image = bytes(rng.getrandbits(8) for _ in range(size))

    _surfaces_off(t)
    t.rig.write_block(card.vram + lower, raw0, 4)
    if t.rig.read_block(card.vram + lower, size, 4) != raw0:
        raise RuntimeError("VRAM didn't hold the prefill")

    def raw_tiled(pairs):
        out = bytearray(raw0)
        for o, v in pairs:
            y, xb = divmod(o, pitch)
            d = card_tile_offset(xb, y, pitch, lower)
            out[d:d + 4] = v
        return bytes(out)

    def raw_linear(pairs):
        out = bytearray(raw0)
        for o, v in pairs:
            out[o:o + 4] = v
        return bytes(out)

    try:
        with t.rig.batch() as b:
            for reg, v in window_on:
                b.write32(card.regs + reg, v)
        if mode in ("on", "dis"):
            t.rig.write_block(card.vram + lower, image, 4)
            through = t.rig.read_block(card.vram + lower, size, 4)
            _surfaces_off(t)
            raw = t.rig.read_block(card.vram + lower, size, 4)
            pairs = [(o, image[o:o + 4]) for o in range(0, size, 4)]
            exp_raw = raw_linear(pairs) if mode == "dis" else raw_tiled(pairs)
            fits = [n for n, r in (("tiled", raw_tiled(pairs)), ("linear", image)) if r == raw]
            t.result("fits", fits, mode=mode, pitch=pitch)
            t.check("read back through the window", expected=image, actual=through)
            t.check("raw after the window", expected=exp_raw, actual=raw)
        elif mode == "mmdata":
            offs = [0, 4, 60, 64, pitch, pitch + 4, 15 * pitch, 16 * pitch + 64]
            vals = [rng.getrandbits(32) for _ in offs]
            index = card.r(MM_INDEX)
            with t.rig.batch() as b:
                for o, v in zip(offs, vals):
                    b.write32(card.regs + MM_INDEX, MM_APER | (lower + o))
                    b.write32(card.regs + MM_DATA, v)
                b.write32(card.regs + MM_INDEX, index)
            _surfaces_off(t)
            raw = t.rig.read_block(card.vram + lower, size, 4)
            pairs = [(o, v.to_bytes(4, "little")) for o, v in zip(offs, vals)]
            fits = [n for n, r in (("tiled", raw_tiled(pairs)), ("linear", raw_linear(pairs))) if r == raw]
            t.result("fits", fits, mode=mode, pitch=pitch)
            t.check("raw after MM_DATA writes", expected=raw_tiled(pairs), actual=raw)
        elif mode == "engine":
            _surfaces_off(t)
            src = image
            t.rig.write_block(card.vram + SRC_BASE, src, 4)
            if t.rig.read_block(card.vram + SRC_BASE, size, 4) != src:
                raise RuntimeError("VRAM didn't hold the source")
            units = pitch // 32
            with t.rig.batch() as b:
                card.queue_writes(b, card.default_state(6) + [
                    (R.DP_GUI_MASTER_CNTL, R.gmc(6, rop=R.ROP_SRCCOPY, flags=R.GMC_DEFAULT_FLAGS | 3)),
                    (R.SRC_PITCH_OFFSET, units << 21 | SRC_BASE >> 5),
                    (R.DST_PITCH_OFFSET, 1 << 31 | units << 21 | lower >> 5),
                    (R.DP_CNTL, 3), (R.SRC_Y_X, 0), (R.DST_Y_X, 0),
                    (R.DST_WIDTH_HEIGHT, (pitch // 4) << 16 | ROWS)])
            card.finish()
            with t.rig.batch() as b:
                for reg, v in window_on:
                    b.write32(card.regs + reg, v)
            through = t.rig.read_block(card.vram + lower, size, 4)
            _surfaces_off(t)
            raw = t.rig.read_block(card.vram + lower, size, 4)
            pairs = [(o, image[o:o + 4]) for o in range(0, size, 4)]
            t.result("fits", ["window linear" if through == image else "window other",
                              "raw tiled" if raw == raw_tiled(pairs) else "raw other"], mode=mode, pitch=pitch)
            t.check("engine-tiled surface read through the window", expected=image, actual=through)
            t.check("engine-tiled surface raw", expected=raw_tiled(pairs), actual=raw)
        else:                                       # upper
            v1, v2 = rng.getrandbits(32), rng.getrandbits(32)
            with t.rig.batch() as b:
                b.write32(card.vram + upper - 4, v1)
                b.write32(card.vram + upper, v2)
            _surfaces_off(t)
            raw = t.rig.read_block(card.vram + lower, size + 4, 4)
            exp = bytearray(raw_tiled([(size - 4, v1.to_bytes(4, "little"))])) + v2.to_bytes(4, "little")
            t.check("the last dword inside, the first outside", expected=bytes(exp), actual=raw)
    finally:
        _surfaces_off(t)


# ------------------------------------------------------------ the swizzle map

MAP_TAG_SHIFT = 24


def decode_map(raw, pitch, tag):
    """Per tile row, per tile: the XOR between where each dword of a
    coordinate image landed and the unswizzled 64x16 layout, in 1 KiB units
    when uniform over the tile and a whole multiple; "?" and the XORs seen
    otherwise; one string per tile row. Also the number of dwords without
    the tag."""
    per = collections.defaultdict(collections.Counter)
    untagged = 0
    for p in range(0, len(raw), 4):
        v = int.from_bytes(raw[p:p + 4], "little")
        if v >> MAP_TAG_SHIFT != tag:
            untagged += 1
            continue
        y, xb = divmod(v & ((1 << MAP_TAG_SHIFT) - 1), pitch)
        per[(y // 16, xb // 64)][p ^ tile_offset(xb, y, pitch)] += 1
    rows = {}
    for (tr, tc), c in sorted(per.items()):
        x, n = c.most_common(1)[0]
        rows.setdefault(tr, []).append(x >> 10 if n == sum(c.values()) and not x & 0x3FF
                                       else "?" + ",".join(hex(k) for k in sorted(c)[:4]) + ("+" if len(c) > 4 else ""))
    return [" ".join(str(x) for x in rows[k]) for k in sorted(rows)], untagged


def map_image(pitch, lines, tag):
    return b"".join((tag << MAP_TAG_SHIFT | o).to_bytes(4, "little") for o in range(0, pitch * lines, 4))


def map_mismatches(raw, pitch, lines, base, tag, bpp=4, rounded=None):
    """Dwords of raw that differ from card_tile_offset() applied to the
    coordinate image (read at the rounded pitch), written line by line
    (later writes win where tiles overlap)."""
    rp = pitch if rounded is None else rounded
    model = {}
    for y in range(lines):
        for xb in range(0, pitch, 4):
            o = card_tile_offset(xb, y, rp, base, bpp)
            if 0 <= o and o + 4 <= len(raw):
                model[o] = tag << MAP_TAG_SHIFT | (y * rp + xb)
    return sum(1 for o, v in model.items() if int.from_bytes(raw[o:o + 4], "little") != v)


MAP_CASES = ([f"win-p{p}" for p in sorted(CODE_OF)]
             + [f"win-p512-b{b:x}" for b in (0x40, 0x80, 0x2C0, 0x400, 0x800, 0xC00, 0x1000, 0x2000, 0x4000)]
             + [f"win-p256-b{b:x}" for b in (0x400, 0x800, 0xC00, 0x1000)]
             + [f"eng-p{64 * n}" for n in (1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 16, 20, 32)]
             + [f"eng-p{p}" for p in (96, 160, 288, 480)]
             + [f"eng-p512-b{b:x}" for b in (0x20, 0x2A0, 0x400, 0x800, 0x1000, 0x4000)]
             + ["eng-p256-b400", "eng-p320-b400"]
             # run 20261214-132447 follow-ups: odd pitches at 8/16 bpp (is the
             # row parity the pitch in 32-byte units or the pitch register's
             # bit 0?), more base/pitch alignments
             + ["eng8-p288", "eng16-p288", "eng8-p160", "eng16-p96", "eng8-p96", "eng16-p480"]
             + ["win-p512-b1800", "win-p1024-b2000", "win-p1024-b3000", "win-p256-b2000", "win-p512-b10400",
                "win-p2048-b6000", "eng-p384-b1000", "eng-p768-b2000", "eng-p1536-b4000", "eng-p1536-b1800",
                "eng-p448-b2000"]
             # run 20261214-133029 follow-ups: odd pitch registers at 8/16 bpp
             + ["eng8-p200", "eng8-p328", "eng16-p208", "eng16-p80", "eng16-p336", "eng8-p200-b800",
                "eng16-p208-b2000"])


@test(requires=RAGE128_GL, cases=MAP_CASES, seed=1)
def r128_tile_map(t, case):
    """Maps the tile swizzle: win-pPITCH[-bBASE]: a coordinate image (dword
    = tag << 24 | its linear byte offset) written through SURFACE0 at that
    pitch code, window LOWER = 8 MiB + BASE; eng[DEPTH]-pPITCH[-bBASE]: the
    same image as a linear source at 1 MiB, blitted by the engine at 32 bpp
    (or DEPTH: 8, 16; the bytes move alike) to a tiled destination
    (DST_PITCH_OFFSET bit 31) at 2 MiB + BASE. Then the raw block is read
    with every window off. 8 tile rows (4 past 1 MiB). "xor" logs, per tile
    row, each tile's XOR in 1 KiB units against the unswizzled layout ("?"
    with up to four XORs where a tile isn't uniform). Expected:
    card_tile_offset() for every dword it places inside the block (a pitch
    not a multiple of 64 leaves the overlapped tiles' old contents, so
    untagged dwords are only checked for multiples of 64). The engine reads
    the source at the rounded pitch too, so at 8 bpp the image it copies is
    the coordinate image re-split at that pitch."""
    card = R.card_for(t)
    parts = case.split("-")
    kind, pitch = parts[0], int(parts[1][1:])
    bpp = {"eng8": 1, "eng16": 2}.get(kind, 4)
    base = int(parts[2][1:], 16) if len(parts) > 2 else 0
    tile_rows = 8 if pitch * 16 * 8 <= 1 << 20 else 4
    lines = 16 * tile_rows
    size = pitch * lines
    tag = t.rng.randrange(0x40, 0x100)
    image = map_image(pitch, lines, tag)
    _surfaces_off(t)
    if kind == "win":
        lower = WIN_BASE + base
        delay = _STATE.get("delay", 0) & ~SURF_TRANSLATION_DIS
        try:
            with t.rig.batch() as b:
                for reg, v in [(SURFACE_DELAY, delay), (SURFACE_LOWER[0], lower), (SURFACE_UPPER[0], lower + size),
                               (SURFACE_INFO[0], CODE_OF[pitch])]:
                    b.write32(card.regs + reg, v)
            t.rig.write_block(card.vram + lower, image, 4)
        finally:
            _surfaces_off(t)
        raw = t.rig.read_block(card.vram + lower, size, 4)
    else:
        src, dst = 0x100000, 0x200000 + base
        t.rig.write_block(card.vram + src, image, 4)
        if t.rig.read_block(card.vram + src, size, 4) != image:
            raise RuntimeError("VRAM didn't hold the source")
        units = pitch // (8 * bpp)
        dtype = {1: 2, 2: 4, 4: 6}[bpp]
        with t.rig.batch() as b:
            card.queue_writes(b, card.default_state(dtype) + [
                (R.DP_GUI_MASTER_CNTL, R.gmc(dtype, rop=R.ROP_SRCCOPY, flags=R.GMC_DEFAULT_FLAGS | 3)),
                (R.SRC_PITCH_OFFSET, units << 21 | src >> 5),
                (R.DST_PITCH_OFFSET, 1 << 31 | units << 21 | dst >> 5),
                (R.DP_CNTL, 3), (R.SRC_Y_X, 0), (R.DST_Y_X, 0),
                (R.DST_WIDTH_HEIGHT, (pitch // bpp) << 16 | lines)])
        card.finish()
        raw = t.rig.read_block(card.vram + dst, size, 4)
        base = dst
    if kind == "win":
        base = lower
    rows, untagged = decode_map(raw, pitch, tag)
    t.result("xor", rows, untagged=untagged, pitch=pitch, base=base, tiles=pitch / 64)
    if pitch % 64 == 0:
        t.check("untagged dwords", expected=0, actual=untagged)
    t.check("dwords not where card_tile_offset() puts them", expected=0,
            actual=map_mismatches(raw, pitch, lines, base, tag, bpp,
                                  pitch if kind == "win" else eff_pitch(pitch, bpp)))
