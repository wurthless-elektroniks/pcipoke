"""mach64 GT-B (RAGE II+DVD, RAGE IIC): one suspect VRAM word, and a sweep for others.

On the RAGE II+DVD in the rig, bit 11 of the dword at VRAM 0x305150 read 1 where 0 was written in about 1 of 80
texture fetches (rage2_trilinear.py, runs 20261221-150805 and -152149; every stray pixel of both runs, never any
other address, only ever in bilinear fetches). _boot.py's VRAM test, one write and one read of everything, doesn't
see it. These cases ask whether it's the cell or the path that reads it, how often, and whether other words do it.
Every case runs at the suspect word and at a control 256 KB higher, with the same low address bits.

  rage2_vram_weak_word     the CPU alone: the 64 bytes around the word written through the aperture with a value
                           (bit 11 clear, and one with it set), then 10,000 single reads of the word, 2,000 block reads
                           of the 64 bytes, and 200 reads after waiting 2 s
  rage2_vram_weak_sweep    all 4 MB filled by the engine with a pattern, read back by the CPU twice; every wrong dword
  rage2_vram_weak_copy     4 KB holding the word copied by the engine (2D blit, 32 bpp) 200 times, each copy read back
  rage2_vram_weak_texture  a 16 x 16 ARGB8888 map with the word as its texel (4, 1), drawn 20 times on a 256 x 32
                           surface: point sampled and bilinear, magnified 16 times and minified about 2 times

Log-only; tools/rage2_vram_weak_report.py RUN. The sweep and copy overwrite VRAM from 0 to 4 MB.

Run 20261221-154429 answered it: not the cell. Nothing read wrong but the II+DVD's bilinear minified fetches, and those at
the control word as well: it's that texel value (0xC66516E3) fetched that way, wherever it lies. See yosemite-slop
atirage/rage2dvd-hardware.md, "A flaky texture fetch on this card".
"""
import importlib.util
import os
import random
import struct
import zlib

from pcipoke.testing import test


def _sibling(name):
    path = os.path.join(os.path.dirname(os.path.abspath(__file__)), name + ".py")
    spec = importlib.util.spec_from_file_location(f"pcipoke_dt_{name}", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


M = _sibling("_mach64")
lr, tb, yx = M.lr, M.tb, M.yx

WEAK, CONTROL = 0x305150, 0x345150
PLACES = {"weak": WEAK, "control": CONTROL}
BIT = 1 << 11
SEEN = 0xC66516E3                       # the texel stored there when it misread
VRAM = 4 << 20
READS, BLOCK_READS, LATE_READS, WAIT_US = 10_000, 2_000, 200, 2_000_000
CHUNK = 256 << 10
PASSES = int(os.environ.get("RAGE2_WEAK_PASSES", 2))
COPIES, DRAWS = 200, 20
SURF, COPY_TO, WIDTH, ROWS = 0x200000, 0x380000, 256, 32
LOGGED = 64                             # wrong values listed per case, at most


def setup(t):
    """Engine reset only (no VRAM access): also what the runner reruns after a hang."""
    if M.ready(t):
        M.Card(t).engine_reset()


def _counts(values):
    out = {}
    for v in values:
        out[f"{v:#010x}"] = out.get(f"{v:#010x}", 0) + 1
    return out


# ---------------------------------------------------------------- the CPU alone

WORD = {f"{place}_{name}": (at, value) for place, at in PLACES.items()
        for name, value in (("zero", 0), ("bit11_only_clear", 0xFFFFFFFF & ~BIT), ("seen", SEEN), ("bit11_set", BIT))}


@test(requires=M.RAGE2, cases=list(WORD))
def rage2_vram_weak_word(t, case):
    at, value = WORD[case]
    card = M.Card(t)
    card.engine_reset()
    window = at & ~63
    t.rig.write_block(card.ap + window, struct.pack("<16I", *[value] * 16), 4)
    singles = []
    for _ in range(READS // 500):
        with t.rig.batch() as b:
            got = [b.read(card.ap + at) for _ in range(500)]
        singles += [r.value for r in got]
    blocks, wrong_words = [], {}
    for _ in range(BLOCK_READS // 100):
        with t.rig.batch() as b:
            got = [b.read_block(card.ap + window, 64, 4) for _ in range(100)]
        for r in got:
            words = struct.unpack("<16I", r.data)
            blocks.append(words[(at - window) // 4])
            for i, v in enumerate(words):
                if v != value:
                    wrong_words[f"{window + 4 * i:#x}"] = wrong_words.get(f"{window + 4 * i:#x}", 0) + 1
    with t.rig.batch() as b:
        b.delay(WAIT_US)
        got = [b.read(card.ap + at) for _ in range(LATE_READS)]
    late = [r.value for r in got]
    t.result("word", dict(address=at, value=value, singles=_counts(singles), blocks=_counts(blocks), late=_counts(late),
                          other_words_wrong=wrong_words))


# ---------------------------------------------------------------- every word

SWEEP = {"zero": 0, "bit11_only_clear": 0xFFFFFFFF & ~BIT, "a5": 0xAAAAAAAA, "5a": 0x55555555}     # 0xA... sets bit 11


@test(requires=M.RAGE2, cases=list(SWEEP))
def rage2_vram_weak_sweep(t, case):
    value = SWEEP[case]
    card = M.Card(t)
    card.engine_reset()
    _, stuck = card.run(lambda w: (M.base_state(w), M.clear(w, 0, VRAM, value), w.drain()))
    t.result("filled", value, stuck=stuck)
    if stuck is not None:
        return
    for p in range(PASSES):
        wrong, bits, listed = 0, {}, []
        for start in range(0, VRAM, CHUNK):
            words = struct.unpack(f"<{CHUNK // 4}I", t.rig.read_block(card.ap + start, CHUNK, 4))
            if words.count(value) == len(words):
                continue
            for i, v in enumerate(words):
                if v != value:
                    wrong += 1
                    for k in range(32):
                        if (v ^ value) >> k & 1:
                            bits[str(k)] = bits.get(str(k), 0) + 1
                    if len(listed) < LOGGED:
                        listed.append([start + 4 * i, v])
        t.result(f"pass {p}", dict(value=value, wrong=wrong, bits=bits, listed=listed))


# ---------------------------------------------------------------- engine copies

COPY = {f"{place}_copy": at for place, at in PLACES.items()}


def blit32(w, src, dst, width, rows):
    """2D copy at 32 bpp, left to right, top to bottom, as the Mac OS driver's blits (DP_SRC 3, DP_MIX S)."""
    w.regs_(((M.SCALE_3D_CNTL, 0), (M.SRC_CNTL, 0), (M.SRC_OFF_PITCH, M.off_pitch(src, width)),
             (M.DST_OFF_PITCH, M.off_pitch(dst, width)), (M.DP_PIX_WIDTH, M.PIX_2D_32), (M.DP_MIX, 0x00070003),
             (M.DP_SRC, 0x00000300), (M.DP_WRITE_MASK, 0xFFFFFFFF), (M.CLR_CMP_CNTL, 0), (M.SC_LEFT_RIGHT, lr(0, width - 1)),
             (M.SC_TOP_BOTTOM, tb(0, rows - 1)), (M.GUI_TRAJ_CNTL, 3), (M.SRC_WIDTH1, width), (M.SRC_HEIGHT1, rows),
             (0x18C, 0), (M.DST_Y_X, 0), (M.DST_HEIGHT_WIDTH, lr(rows, width))))     # width << 16 | height


def noise(seed, n):
    return random.Random(seed).randbytes(n)


@test(requires=M.RAGE2, cases=list(COPY))
def rage2_vram_weak_copy(t, case):
    at = COPY[case]
    card = M.Card(t)
    card.engine_reset()
    src = at & ~0xFFF
    block = bytearray(noise(5, 4096))
    struct.pack_into("<I", block, at - src, SEEN)
    t.rig.write_block(card.ap + src, bytes(block), 4)
    wrong, words, listed = 0, {}, []
    for i in range(COPIES):
        def one(w):
            M.base_state(w)
            M.clear(w, COPY_TO, 4096, 0)
            blit32(w, src, COPY_TO, 256, 4)
            w.drain()
            return w.b.read_block(card.ap + COPY_TO, 4096, 4)
        got, stuck = card.run(one)
        if stuck is not None:
            t.result("stuck", None, copy=i, stuck=stuck)
            return
        if got.data != bytes(block):
            wrong += 1
            for j, (a, b) in enumerate(zip(struct.iter_unpack("<I", got.data), struct.iter_unpack("<I", block))):
                if a != b:
                    words[f"{src + 4 * j:#x}"] = words.get(f"{src + 4 * j:#x}", 0) + 1
                    if len(listed) < LOGGED:
                        listed.append([i, src + 4 * j, a[0], b[0]])
    t.result("copies", dict(address=at, copies=COPIES, wrong=wrong, words=words, listed=listed))


# ---------------------------------------------------------------- texture fetches

TEXTURE = 0x01000281                    # fcn 0, PIX_EXPAND, NEAREST_TEX_VIS, mip maps off; dither, blend, light off
BILINEAR, FCN2 = 1 << 25, 2 << 26
TEXEL = 1 << 22                         # 16 x 16: the map is 2^26
SAMPLING = {"point_magnified": (0, TEXEL // 16, TEXEL // 16), "bilinear_magnified": (BILINEAR, TEXEL // 16, TEXEL // 16),
            "point_minified": (0, 2 * TEXEL + TEXEL // 64, TEXEL * 37 // 100),
            "bilinear_minified": (FCN2, 2 * TEXEL + TEXEL // 64, TEXEL * 37 // 100)}
TEX_CASES = {f"{place}_{s}": (at, s) for place, at in PLACES.items() for s in SAMPLING}


class Recorder(M.Writer):
    def __init__(self, w):
        super().__init__(w.b, w.regs)
        self.log = []

    def reg(self, off, value, width=4):
        super().reg(off, value, width)
        self.log.append((off, value & 0xFFFFFFFF))


@test(requires=M.RAGE2, cases=list(TEX_CASES))
def rage2_vram_weak_texture(t, case):
    at, sampling = TEX_CASES[case]
    extra, xinc, yinc = SAMPLING[sampling]
    base = at - 4 * (1 * 16 + 4)        # the word is texel (4, 1)
    m = bytearray(noise(9, 16 * 16 * 4))
    struct.pack_into("<I", m, at - base, SEEN)
    card = M.Card(t)
    card.engine_reset()

    def draw(w):
        M.base_state(w)
        M.clear(w, SURF, WIDTH * ROWS * 4, 0x00405060)
        w.drain()
        w.b.write_block(card.ap + base, bytes(m), 4)
        w = Recorder(w)
        M.trap_state(w, SURF, WIDTH, lr(0, WIDTH - 1), tb(0, ROWS - 1))
        w.regs_(((M.DP_PIX_WIDTH, 6 << 28 | M.PIX_3D_DRIVER & 0x0FFFFFF0 | 6), (M.DP_WRITE_MASK, 0xFFFFFFFF),
                 (M.SCALE_3D_CNTL, TEXTURE | extra), (M.TEX_SIZE_PITCH, 0x444), (M.TEX_0_OFF + 4 * 4, base)))
        cntl_d = M.DST_X_DIR | M.DST_Y_DIR | M.DST_LAST_PEL | M.TRAIL_X_DIR | M.TRAP_FILL_DIR
        w.regs_(((M.DST_BRES_ERR, 0xFFFFFFFF), (M.DST_BRES_INC, 0), (M.DST_BRES_DEC, 0xFFFFFFFE), (M.DST_CNTL, cntl_d),
                 (M.DST_Y_X_ALIAS, yx(0, 0))))
        st = {M.S_START: TEXEL // 32, M.T_START: TEXEL // 32 + TEXEL // 2, M.S_XINC_START: xinc, M.T_Y_INC: yinc}
        w.regs_((r, st.get(r, 0)) for r in range(M.S_X_INC2, M.T_START + 4, 4))
        w.regs_(((M.RED_START, 0), (M.GREEN_START, 0), (M.BLUE_START, 0), (M.ALPHA_START, 0xFF0000),
                 (M.TRAIL_BRES_ERR, 0xFFFFFFFF), (M.TRAIL_BRES_INC, 0), (M.TRAIL_BRES_DEC, 0xFFFFFFFE),
                 (M.DST_BRES_LNTH, M.LOAD_TRAIL | WIDTH << 16 | M.DRAW_TRAP | ROWS)))
        w.drain()
        return w.log

    surfaces, log = [], None
    for i in range(DRAWS):
        got, stuck = card.run(draw)
        if stuck is not None:
            t.result("stuck", None, draw=i, stuck=stuck)
            return
        log = got
        surfaces.append(struct.unpack(f"<{WIDTH * ROWS}I", t.rig.read_block(card.ap + SURF, WIDTH * ROWS * 4, 4)))
    majority, odd, listed = [], [0] * DRAWS, []
    for p, values in enumerate(zip(*surfaces)):
        common = max(set(values), key=values.count)
        majority.append(common)
        for i, v in enumerate(values):
            if v != common:
                odd[i] += 1
                if len(listed) < LOGGED:
                    listed.append([i, p % WIDTH, p // WIDTH, v, common])
    t.result("draws", dict(address=at, base=base, sampling=sampling, draws=DRAWS, odd_per_draw=odd, listed=listed))
    t.save("writes.zlib", zlib.compress(struct.pack(f"<{2 * len(log)}I", *(v for pair in log for v in pair)), 9))
    t.save("map.zlib", zlib.compress(bytes(m), 9))
    t.save("majority.zlib", zlib.compress(struct.pack(f"<{len(majority)}I", *majority), 6))
