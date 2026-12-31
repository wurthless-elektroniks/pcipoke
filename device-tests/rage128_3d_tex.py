"""Rage 128 GL 3D textures: formats, palettes, where texels are in memory, filtering, mipmap levels, and what's outside a texture.

Scenes from games (rage128_scenes.py) settled what Nanosaur, Unreal and Mac OS X's Chess use: ARGB1555 and ARGB8888, nearest and bilinear, one level, wrapped or clamped,
tiled. This is for the rest.

  r128_tex_address   the address each texel comes from: every size of texel, small and oblong textures, mipmap levels, tiles
  r128_tex_format    all sixteen datatypes: the colour each texel becomes
  r128_tex_s3tc      datatype 0 with the bits that Windows drivers choose a kind of S3TC block by: does this chip know them?
  r128_tex_palette   indexed textures: the entries' formats, nibble order, and how entries are numbered when they're loaded
  r128_tex_wrap      the four modes outside 0 to 1, nearest and bilinear, and far away
  r128_tex_border    the border colour of Y8 and YUV textures: which byte is what, and is it converted?
  r128_tex_weight    how finely bilinear filtering blends, and where one nearest texel ends
  r128_tex_blend     four texels blended both ways
  r128_tex_lod       which level, or mix of two, for each filter, scale and LOD bias
  r128_tex_slope     the same for textures that are squeezed one way, turned or slanted
  r128_tex_far       a floor running away from the viewer: is the level worked out for every pixel?
  r128_tex_mix       the filters on random texels: which kind is used at which scale, and the rounding of two blended levels
  r128_tex_unit2     the secondary unit, with its own coordinates

What runs 20261227-162504, -163237 and -164426 say:

  - Texels are where one would think: a row is as many bytes as the level is wide, down to one texel, and tiles are the 2D engine's, with its swap of every other row
    (rage128_2d_tile.py). Offset bit 31 sets those, with or without bit 30; bit 30 alone gives 64-byte blocks, 8 or 16 bytes wide.
  - Bilinear weights have four bits. A texel is a, b above and c, d below: p = (a (16 - x) + b x + 4) >> 3, q the same of c and d, then (p (16 - y) + q y + 16) >> 5.
    1 / RHW is a little low, 1 - 2^-17 for 1, so a coordinate exactly on a sixteenth gets the weights before it.
  - The level is lg(n) - 2 lg(RHW) - bias / 128. n is the largest of the four numerators of dS/dx, dT/dx, dS/dy, dT/dy, in texels, before the division by RHW squared; lg is
    the exponent plus the mantissa less one. It's rounded up to sixteenths; from 0 on it's MIN_BLEND's filter. MIN_BLEND 2 and 3 take the next whole level up, 4 and 5 blend
    in sixteenths, to nearest. The bias is signed.
  - No S3TC (run 20261227-190100): bits 27:26 of TEX_CNTL change nothing with datatype 0. The Rage 128 Pro has it.
  - Mode 3 is OpenGL's old CLAMP: S and T stop at 0 and 1, so nearest texels never show the border colour, and bilinear ones have half of it at the edge and beyond:
    8/16 at 0, 7/16 at 1.
  - The border colour is A, R, G, B from the top byte down for ARGB8888, and A, Y, U, V for Y8 and the YUV ones (run 20261231-131131), which isn't an AYUV444 texel's order.
    Y, U and V are blended first and then converted, for Y8 and AYUV444 too. So Y8's edge is only grey with U and V 80.
  - CI4 takes a byte a texel and its low nibble. Y8 is luma: (74 (Y - 16) + 32) >> 6 with Y held to 16 - 235. RGB8 is grey in alpha too. 10 has alpha in the high byte
    and an index in the low one. RGB888 isn't there: a byte a texel, in blue. The YUV ones are converted, see yuv(). Palette format 3 is 1555 and 4444 ORed, with alpha 255.
  - Alpha mask between two levels: each is filtered on its own, the smaller one's nearest texel decides if there's a pixel, and if the larger one's is clear only the smaller shows.
  - The secondary unit does nothing unless the primary one is on.
  - Textures are read from memory, not through the pixel cache, where what the CPU wrote last still is. The first two runs, and -164111, showed stale small textures now and then
    until run() in rage128_cce_2d.py flushed that cache after writing.

Checked is that the packets were taken and something was drawn; everything else is logged, and every picture kept.

The picture is 64x64 ARGB8888, and both combiners copy the texel. Coordinates are linear on the screen (RHW 1), but for r128_tex_far.
Texture memory starts at SOURCE. For r128_tex_address it holds its own addresses, so that a pixel's colour tells where its texel was read.
"""
import importlib.util
import os
import random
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
R, P = S.R, S.P
REGISTER_NAMES = S.REGISTER_NAMES       # for tools/compare.py
RAGE128_GL, SIZE, SOURCE = C.RAGE128_GL, S.SIZE, S.SOURCE

VQ, CI4, CI8, ARGB1555, RGB565, RGB888, ARGB8888, RGB332, Y8, RGB8, CI16, VYUY, YVYU, AI88, AYUV444, ARGB4444 = range(16)
BITS = {VQ: 16, CI4: 8, CI8: 8, ARGB1555: 16, RGB565: 16, RGB888: 8, ARGB8888: 32, RGB332: 8, Y8: 8, RGB8: 8, CI16: 16, VYUY: 16, YVYU: 16, AI88: 16,
        AYUV444: 32, ARGB4444: 16}
NEAREST, LINEAR = 0, 1                  # MIN_BLEND and MAG_BLEND; then with mipmaps:
NEAREST_NEAREST, LINEAR_NEAREST, NEAREST_LINEAR, LINEAR_LINEAR = 2, 3, 4, 5
MIPS_OFF = 1 << 7
WRAP, MIRROR, CLAMP, BORDER = range(4)
PALETTE_INDEX, PALETTE_DATA = P.PALETTE_INDEX, P.PALETTE_DATA
FMT = S.RHW | S.ST


def setup(t):
    """Nothing: every case starts from stop()."""


# ------------------------------------------------------------ drawing

def unit(offsets, fmt=ARGB8888, w=6, h=None, least=None, least_filter=NEAREST, most_filter=NEAREST, mips=False, s=WRAP, t=WRAP, pal=0, second=False, own_st=False):
    """A unit's registers. w, h: log2 of the largest level's sides; least: of the smallest level's larger side. offsets: one, or one for each level from
    the smallest."""
    h = w if h is None else h
    big = max(w, h)
    least = big if least is None else least
    offsets = offsets if isinstance(offsets, list) else [offsets] * 11
    cntl = fmt << 16 | t << 11 | s << 8 | most_filter << 4 | least_filter << 1 | (0 if mips else MIPS_OFF) | pal << 24 | (1 if own_st else 0)
    size = least << 12 | h << 8 | big << 4 | w
    regs = {S.SEC_TEX_CNTL_C if second else S.PRIM_TEX_CNTL_C: cntl, S.SEC_TEX_COMBINE_CNTL_C if second else S.PRIM_TEXTURE_COMBINE_CNTL_C: S.TEXEL_ONLY,
            S.TEX_SIZE_PITCH_C: size << 16 | size}
    first = S.SEC_TEX_0_OFFSET_C if second else S.PRIM_TEX_0_OFFSET_C
    regs.update({first + 4 * i: offsets[min(i, len(offsets) - 1)] for i in range(11)})
    return regs


def quad(st, box=(0, 0, SIZE, SIZE), fmt=FMT, rhw=lambda x, y: 1.0, st2=None):
    """The vertices of a rectangle's two triangles; st(x, y) gives S and T at a corner."""
    x0, y0, x1, y1 = box
    out = []
    for x, y in ((x0, y0), (x0, y1), (x1, y0), (x1, y0), (x0, y1), (x1, y1)):
        out.append(S.vertex(fmt, x, y, rhw=rhw(x, y), st=st(x, y), rhw2=rhw(x, y), st2=st2(x, y) if st2 else (0, 0)))
    return out


def picture(t, texture, vertices, memory, fmt=FMT, bias=0, before=(), name="after", tex_cntl=0, **regs):
    """Draw, keep the picture and return it as ARGB8888 rows. bias: TEX_CNTL_C's LOD bias."""
    cntl = bias << 24 | 1 << 23 | S.TEXMAP_ENABLE | tex_cntl
    packets = S.state(texture=texture, TEX_CNTL_C=cntl, **regs) + list(before)
    packets += [S.draw(fmt, vertices[k:k + 96]) for k in range(0, len(vertices), 96)]
    got = P.run(t, packets, sources=memory)
    t.save(name, got.after)
    t.check("in step", True, got.in_step and not got.stuck)
    t.check("something drawn", True, got.after != bytes(got.before.data))
    pixels = struct.unpack(f"<{SIZE * SIZE}I", got.after)
    return [pixels[y * SIZE:(y + 1) * SIZE] for y in range(SIZE)]


def texels(w, h, x0=0, y0=0, step=1.0):
    """S and T that show texel (x0, y0) of a texture of 2^w x 2^h in the first pixel, and one step texels on in the next, sampled in their middles."""
    return lambda x, y: ((x0 + x * step + (1 - step) / 2) / (1 << w), (y0 + y * step + (1 - step) / 2) / (1 << h))


# ------------------------------------------------------------ addresses

SPAN = 0x20000                          # of memory that knows its addresses


def memory_of_addresses(bits, high=False):
    """Every texel is its own number from SOURCE; bytes take two pictures, one for each half of it."""
    if bits == 32:
        return struct.pack(f"<{SPAN // 4}I", *range(SPAN // 4))
    if bits == 16:
        return struct.pack(f"<{SPAN // 2}H", *(i & 0xFFFF for i in range(SPAN // 2)))
    return bytes((i >> 8 if high else i) & 255 for i in range(SPAN))


def raw_565(c):
    return c >> 8 & 0xF800 | c >> 5 & 0x7E0 | c >> 3 & 31


def raw_332(c):
    return c >> 16 & 0xE0 | c >> 11 & 0x1C | c >> 6 & 3


def tile_offset(xb, y, pitch):
    return 16 * pitch * (y // 16) + 1024 * (xb // 64) + 64 * (y % 16) + xb % 64


def explain(address, w, h, bits, base, tiled):
    """The pitch in bytes with which row and column give the addresses, by layout; or what the first rows have."""
    rows, cols = min(1 << h, SIZE), min(1 << w, SIZE)
    n = bits // 8
    if rows == 1:
        return ["one row"] if all(address[0][x] == base + x * n for x in range(cols)) else []
    found = []
    for pitch in sorted({max((1 << w) * n, k) for k in (1, 2, 4, 8, 16, 32, 64, 128, 256)}):
        if all(address[y][x] == base + y * pitch + x * n for y in range(rows) for x in range(cols)):
            found.append(f"linear, pitch {pitch}")
        for swap in range(8):
            if tiled and all(address[y][x] == base + ((tile_offset(x * n, y, pitch) >> 10 ^ (swap if y >> 4 & 1 else 0)) << 10) + (tile_offset(x * n, y, pitch) & 1023)
                             for y in range(rows) for x in range(cols)):
                found.append(f"tiles, pitch {pitch}, every other row's number XOR {swap}")
    return found


def explain_tiles(address, w, h, bits, base):
    """For each tile the picture shows (its row and column): the 1 KB block it's in, from the texture's base; None if it isn't laid out inside as in 2D."""
    n, out = bits // 8, []
    for ty in range(min(1 << h, SIZE) // 16):
        row = []
        for tx in range(min(1 << w, SIZE) * n // 64):
            blocks = set()
            for y in range(16):
                for xb in range(0, 64, n):
                    at = address[16 * ty + y][(64 * tx + xb) // n] - base
                    blocks.add((at - 64 * y - xb) / 1024)
            row.append(blocks.pop() if len(blocks) == 1 else None)
        out.append(row)
    return out


ADDRESSES = [f"{b}bit-{w}x{h}" for b in (8, 16, 32) for w, h in ((64, 64), (32, 32), (16, 16), (8, 8), (4, 4), (2, 2), (1, 1), (64, 8), (8, 64), (2, 32), (32, 2), (1, 16))] \
    + [f"{b}bit-{s}x{s}-tile{f}" for b in (8, 16, 32) for s, f in ((256, 1), (256, 2), (256, 3), (128, 3), (64, 3), (32, 3))] \
    + [f"16bit-256x256-tile3-base{k}" for k in (1, 2, 3)] + [f"32bit-128x128-tile3-base{k}" for k in (1, 2)] \
    + [f"{b}bit-64x64-level{k}" for b in (16, 32) for k in range(1, 7)] + [f"16bit-64x16-level{k}" for k in (2, 4, 5, 6)] + ["16bit-8x64-level4", "32bit-256x256-tile3-level2"]


@test(requires=RAGE128_GL, reboot="test", cases=ADDRESSES, seed=1)
def r128_tex_address(t, case):
    """The case: bits a texel, sides, the two tile bits of the offset (31:30), 1 KB steps the base is moved, and the level shown (its offset is SOURCE too).
    Logged: the layouts that explain every address, the first few rows of them, and for tiles which 1 KB block each is."""
    bits, sides, *more = case.split("-")
    bits, (wide, high) = int(bits[:-3]), map(int, sides.split("x"))
    w, h = wide.bit_length() - 1, high.bit_length() - 1
    opts = {m.rstrip("0123456789"): int(m[len(m.rstrip("0123456789")):]) for m in more}
    tile, level, base = opts.get("tile", 0), opts.get("level", 0), 0x400 * opts.get("base", 0)
    fmt = {8: RGB332, 16: RGB565, 32: ARGB8888}[bits]
    if level:
        texture = unit([SOURCE + base | tile << 30] * 11, fmt, w, h, least=0, least_filter=NEAREST_NEAREST, mips=True)
        w, h = max(w - level, 0), max(h - level, 0)
    else:
        texture = unit(SOURCE + base | tile << 30, fmt, w, h)
    vertices = quad(texels(w, h))
    raw = {8: raw_332, 16: raw_565, 32: lambda c: c & 0xFFFFFF}[bits]
    rows = [[raw(c) for c in row] for row in picture(t, texture, vertices, [(SOURCE, memory_of_addresses(bits))])]
    if bits == 8:
        top = picture(t, texture, vertices, [(SOURCE, memory_of_addresses(bits, True))], name="after_high")
        rows = [[v | raw(c) << 8 for v, c in zip(a, b)] for a, b in zip(rows, top)]
    address = [[v * bits // 8 for v in row] for row in rows]
    t.result("layout", explain(address, w, h, bits, base, tile))
    t.result("first rows", [row[:min(1 << w, 12)] for row in address[:min(1 << h, 4)]])
    if tile:
        t.result("tiles", explain_tiles(address, w, h, bits, base))


# ------------------------------------------------------------ formats

def widen(v, bits):
    """The top bits repeated below."""
    out = v << 8 - bits
    while bits < 8:
        out |= out >> bits
        bits *= 2
    return out & 255


def packed(*fields):
    """A decoder from (first bit, bits) for A, R, G and B; None for all ones."""
    def decode(raw, expand):
        out = 0
        for f in fields:
            out = out << 8 | (255 if f is None else expand(raw >> f[0] & (1 << f[1]) - 1, f[1]))
        return out
    return decode


def yuv(y, u, v):
    """The card's conversion."""
    y = 74 * (min(max(y, 16), 235) - 16) + 32 >> 6
    u, v = (min(max(c, 16), 240) - 128 for c in (u, v))
    rgb = y + (100 * v >> 6), y - (25 * u >> 6) - (52 * v >> 6), y + 2 * u
    return S.argb(*(min(max(c, 0), 255) for c in rgb))


EXPAND = {"bits repeated": widen, "zeroes below": lambda v, n: v << 8 - n, "scaled": lambda v, n: round(v * 255 / ((1 << n) - 1))}
DECODERS = {
    "ARGB1555": packed((15, 1), (10, 5), (5, 5), (0, 5)), "RGB565": packed(None, (11, 5), (5, 6), (0, 5)), "ARGB4444": packed((12, 4), (8, 4), (4, 4), (0, 4)),
    "RGB888": packed(None, (16, 8), (8, 8), (0, 8)), "ARGB8888": packed((24, 8), (16, 8), (8, 8), (0, 8)), "RGB332": packed(None, (5, 3), (2, 3), (0, 2)),
    "grey": packed(None, (0, 8), (0, 8), (0, 8)), "alpha and grey": packed((8, 8), (0, 8), (0, 8), (0, 8)), "grey, top byte": packed(None, (8, 8), (8, 8), (8, 8)),
    "luma": lambda raw, expand: yuv(raw & 255, 128, 128), "AVYU": lambda raw, expand: raw & 0xFF000000 | yuv(raw >> 8 & 255, raw & 255, raw >> 16 & 255) & 0xFFFFFF,
    "blue alone": lambda raw, expand: raw & 255, "grey in alpha too": packed((0, 8), (0, 8), (0, 8), (0, 8)), "BGR233": packed(None, (0, 3), (3, 3), (6, 2)), "white": packed(None, None, None, None),
}


def fits(pairs):
    """[decoder, expansion] that turn every raw value into its colour; and the closest if none."""
    wrong = {(d, e): sum(DECODERS[d](raw, f) != c for raw, c in pairs) for d in DECODERS for e, f in EXPAND.items()}
    best = min(wrong.values())
    return [list(k) for k, n in wrong.items() if n == best][:6], best


def raw_texels(data, bits):
    n = bits // 8
    return [int.from_bytes(data[i:i + n], "little") for i in range(0, len(data) - n + 1, n)]


@test(requires=RAGE128_GL, cases=[f"{n:02d}" for n in range(16)], seed=1)
def r128_tex_format(t, case):
    """Datatype n, 64x64 texels one to a pixel: random ones, but for a byte's 256 values in order. "format": what explains every pixel, how the bits were widened to
    eight, and the pixels it gets wrong. The YUV ones get smooth chroma: a pair's two halves across, the brightness down; pairs of raw texels and colours are listed."""
    fmt = int(case)
    bits = BITS[fmt]
    if fmt in (VYUY, YVYU):             # 16 bits a pixel, chroma in one byte and luma in the other
        data = bytearray()
        for y in range(64):
            for x in range(0, 64, 2):
                chroma, luma = (8 * (x // 2) & 255, 8 * (y // 2) & 255), (4 * y & 255, 4 * (y ^ 1) & 255)
                pair = [chroma[0], luma[0], chroma[1], luma[1]]
                data += bytes(pair if fmt == VYUY else [pair[1], pair[0], pair[3], pair[2]])
    elif fmt == AYUV444:
        data = b"".join(struct.pack("<I", t.rng.getrandbits(32)) for _ in range(4096))
    elif bits == 8:
        data = bytes(i & 255 for i in range(4096))
    else:
        data = bytes(t.rng.getrandbits(8) for _ in range(64 * 64 * bits // 8))
    pal = [t.rng.getrandbits(16) for _ in range(256)]
    before = [C.type0(PALETTE_INDEX, [0]), C.type0(PALETTE_DATA, pal, one_reg=True)]
    memory = data + bytes(-len(data) % 4)
    t.save("texture", memory)
    rows = picture(t, unit(SOURCE, fmt), quad(texels(6, 6)), [(SOURCE, memory)], before=before)
    flat = raw_texels(data, bits)
    pairs = [(flat[y * 64 + x], rows[y][x]) for y in range(64) for x in range(64)]
    if fmt in (CI4, CI8, CI16):
        for name, index in (("low byte", lambda v: v & 255), ("low nibble", lambda v: v & 15), ("high nibble", lambda v: v >> 4 & 15), ("high byte", lambda v: v >> 8)):
            best, wrong = fits([(pal[index(v)], c | 0xFF << 24 if fmt == CI16 else c) for v, c in pairs])
            t.result(f"format, index in the {name}", best, wrong=wrong)
        if fmt == CI16:
            t.result("alpha is the high byte", all(c >> 24 == v >> 8 for v, c in pairs))
    elif fmt in (VYUY, YVYU):
        at = (0, 2, 1, 3) if fmt == VYUY else (1, 3, 0, 2)      # Y of the left and right one, U, V
        four = [[pairs[i][0] & 255, pairs[i][0] >> 8, pairs[i + 1][0] & 255, pairs[i + 1][0] >> 8] for i in range(0, 4096, 2)]
        t.result("pixels that aren't yuv()", sum(pairs[2 * i + k][1] != yuv(b[at[k]], b[at[2]], b[at[3]]) for i, b in enumerate(four) for k in (0, 1)))
    else:
        best, wrong = fits(pairs)
        t.result("format", best, wrong=wrong)
    if fmt in (VQ, RGB888, CI16, VYUY, YVYU, AI88, AYUV444):
        t.result("texels and colours", [[f"{raw:x}", f"{c:08x}"] for raw, c in pairs[:16] + pairs[64 * 20:64 * 20 + 16]])


def s3tc(data, kind):
    """64x64 texels of S3TC blocks as [(a, r, g, b)] by rows. kind: 1 DXT1, 2 DXT2/3, 3 DXT4/5."""
    size, out = 8 if kind == 1 else 16, [None] * 4096
    for n in range(256):
        block = data[n * size:(n + 1) * size]
        c0, c1, picks = struct.unpack("<HHI", block[-8:])
        ends = [[widen(c >> 11, 5), widen(c >> 5 & 63, 6), widen(c & 31, 5)] for c in (c0, c1)]
        third = lambda a, b: [(2 * p + q) // 3 for p, q in zip(a, b)]      # noqa: E731
        four = kind > 1 or c0 > c1
        colours = ends + ([third(*ends), third(*ends[::-1])] if four else [[(p + q) // 2 for p, q in zip(*ends)], [0, 0, 0]])
        alphas = int.from_bytes(block[:8], "little")
        a0, a1 = block[0], block[1]
        steps = [a0, a1] + ([((7 - i) * a0 + i * a1) // 7 for i in range(1, 7)] if a0 > a1 else [((5 - i) * a0 + i * a1) // 5 for i in range(1, 5)] + [0, 255])
        for i in range(16):
            pick = picks >> 2 * i & 3
            alpha = (0 if pick == 3 and not four else 255) if kind == 1 else (alphas >> 4 * i & 15) * 17 if kind == 2 else steps[alphas >> 16 + 3 * i & 7]
            out[(n // 16 * 4 + i // 4) * 64 + n % 16 * 4 + i % 4] = (alpha, *colours[pick])
    return out


@test(requires=RAGE128_GL, cases=[f"{unit}-kind{k}" for unit in ("first", "second") for k in range(4)], seed=1)
def r128_tex_s3tc(t, case):
    """Datatype 0 and the same random memory each time; only bits 27:26 of the unit's TEX_CNTL differ. Windows' Direct3D driver puts 1 there for DXT1, 2 for DXT2/3 and 3 for
    DXT4/5. If this chip doesn't know them, all four pictures are the same. Logged: the pixels within 8 levels of each kind of block, and a sum to compare pictures by."""
    import zlib
    which, kind = case.split("-kind")
    data = random.Random(128).randbytes(8192)
    second = which == "second"
    texture = unit(SOURCE)
    texture.update(unit(SOURCE, VQ, pal=int(kind) << 2, second=second))
    rows = picture(t, texture, quad(texels(6, 6)), [(SOURCE, data)], tex_cntl=1 << 5 if second else 0)
    seen = [(c >> 24, *S.rgb(c)) for row in rows for c in row]
    t.save("texture", data)
    t.result("picture", f"{zlib.crc32(repr(rows).encode()):08x}")
    for k, name in ((1, "DXT1"), (2, "DXT2/3"), (3, "DXT4/5")):
        near = [[abs(a - b) <= 8 for a, b in zip(p, q)] for p, q in zip(seen, s3tc(data, k))]
        t.result(name, sum(all(n) for n in near), colours_alone=sum(all(n[1:]) for n in near))


PALETTE_CASES = [f"ci8-format{f}" for f in range(4)] + ["ci4-nibbles", "ci4-format1", "ci8-start", "ci8-start-high", "ci8-past-the-end", "ci8-linear"]


@test(requires=RAGE128_GL, cases=PALETTE_CASES, seed=1)
def r128_tex_palette(t, case):
    """format: the unit's palette format (bits 25:24), entries stored as sent. ci4: which nibble of a texel's byte counts? start: 256 dark entries, then four
    bright ones after 0x1968 = 0x10 (high: 0x110) or, past the end, 0xFE: the entries that turned bright. linear: is it the colours that are blended, or the numbers?"""
    kind, what = case.split("-", 1)
    pal = [t.rng.getrandbits(16) for _ in range(256)]
    fmt, form = (CI4 if kind == "ci4" else CI8), int(what[-1]) if what.startswith("format") else 0
    data = bytes(i & 255 for i in range(4096)) if kind == "ci8" else bytes(t.rng.getrandbits(8) for _ in range(4096))
    before = [C.type0(PALETTE_INDEX, [0]), C.type0(PALETTE_DATA, pal, one_reg=True)]
    if what.startswith(("start", "past")):
        at = {"start": 0x10, "start-high": 0x110, "past-the-end": 0xFE}[what]
        before = [C.type0(PALETTE_INDEX, [0]), C.type0(PALETTE_DATA, [0] * 256, one_reg=True), C.type0(PALETTE_INDEX, [at]),
                  C.type0(PALETTE_DATA, [0xF800, 0x07E0, 0x001F, 0xFFFF], one_reg=True)]
    if what == "linear":                # entries 0 red and 1 green, with blue ones between them in number
        pal = [0xF800, 0x001F, 0x001F, 0x001F, 0x07E0] + [0x001F] * 251
        before = [C.type0(PALETTE_INDEX, [0]), C.type0(PALETTE_DATA, pal, one_reg=True)]
        data = bytes(4 * (x & 1) for y in range(64) for x in range(64))
        rows = picture(t, unit(SOURCE, fmt, most_filter=LINEAR, least_filter=LINEAR), quad(texels(6, 6, 1, 1, 1 / 32)), [(SOURCE, data)], before=before)
        t.result("across", [f"{c & 0xFFFFFF:06x}" for c in rows[8][::4]])
        return
    rows = picture(t, unit(SOURCE, fmt, pal=form), quad(texels(6, 6)), [(SOURCE, data)], before=before)
    if what.startswith(("start", "past")):
        t.result("bright", {str(i): f"{rows[0 if i < 64 else i // 64][i % 64] & 0xFFFFFF:06x}" for i in range(256) if rows[i // 64][i % 64] & 0xFFFFFF})
        return
    for name, flat in (("low nibbles", [b & 15 for b in data]), ("high nibbles", [b >> 4 for b in data])) if fmt == CI4 else (("bytes", list(data)),):
        best, wrong = fits([(pal[flat[y * 64 + x]], rows[y][x]) for y in range(64) for x in range(64)])
        t.result(f"entries, {name}", best, wrong=wrong)


# ------------------------------------------------------------ outside, and between texels

MODES = {"wrap": WRAP, "mirror": MIRROR, "clamp": CLAMP, "border": BORDER}


@test(requires=RAGE128_GL, cases=[f"{m}-{f}" for m in MODES for f in ("nearest", "linear")] + ["wrap-mirror", "clamp-border", "mirror-wrap", "border-clamp"]
      + [f"{m}-far" for m in MODES], seed=1)
def r128_tex_wrap(t, case):
    """An 8x8 texture from 12 texels before its start to 20 after, two pixels a texel. Its red is the column and its green the row, 0x20 a step from 0x10; the border colour has
    blue. mode-mode: S and T differ. far: 100 repeats further. Logged: the column of each pixel across and the row of each down, "#" for the border; with
    linear filtering the values themselves."""
    first, second = case.split("-")
    s, tt = MODES[first], MODES.get(second, MODES[first])
    linear = second == "linear"
    data = b"".join(struct.pack("<I", S.argb(0x10 + 0x20 * x, 0x10 + 0x20 * y, 0)) for y in range(8) for x in range(8))
    shift = 800 if second == "far" else 0
    texture = unit(SOURCE, ARGB8888, 3, s=s, t=tt, least_filter=int(linear), most_filter=int(linear))
    rows = picture(t, texture, quad(lambda x, y: ((x / 2 - 12 + shift) / 8, (y / 2 - 12 + shift) / 8)), [(SOURCE, data)], PRIM_TEXTURE_BORDER_COLOR_C=0x40102080)
    show = lambda c, by: "#" if c & 0xFF else str((c >> by & 255) >> 5)       # noqa: E731
    if linear:
        t.result("across", [f"{c:08x}" for c in rows[30]])
        t.result("down", [f"{row[30]:08x}" for row in rows])
    else:
        t.result("across", "".join(show(c, 16) for c in rows[30]))
        t.result("down", "".join(show(row[30], 8) for row in rows))


BYTES = {"31:24": 24, "23:16": 16, "15:8": 8, "7:0": 0}
YUV_NAMES = {Y8: "y8", VYUY: "vyuy", YVYU: "yvyu", AYUV444: "ayuv"}


def corners(x):
    """r128_tex_border's place of a pixel's middle across (or down), in sixteenths of a texel from the first texel's middle. S and T stop at 0, and just below 1."""
    return max(x - 20, -8) if x < 32 else min(x + 68, 119)


def bordered(texel, border, pixels):
    """The bilinear filter's sums for these pixels, a number for each of a texel's parts. texel(u, v) and border: tuples of parts."""
    out = []
    for x, y in pixels:
        (u, wx), (v, wy) = divmod(corners(x), 16), divmod(corners(y), 16)
        four = [texel(u + i, v + j) if 0 <= u + i < 8 and 0 <= v + j < 8 else border for j in (0, 1) for i in (0, 1)]
        out.append(tuple((a * (16 - wx) + b * wx + 4 >> 3) * (16 - wy) + (c * (16 - wx) + d * wx + 4 >> 3) * wy + 16 >> 5 for a, b, c, d in zip(*four)))
    return out


def border_rules(rows, parts, register):
    """The ways to read the border register that explain most pixels, and how many they get wrong. parts(u, v): a texel's Y, U and V.
    "blended": Y, U and V are blended with the texels', then converted. "converted": the border is made a colour first, as each texel is. "colour": it's RGB already."""
    colour = lambda c: S.rgb(yuv(*c))           # noqa: E731
    texel = {"blended": parts, "converted": lambda u, v: colour(parts(u, v))}
    texel["colour"] = texel["converted"]
    byte = {name: register >> k & 255 for name, k in BYTES.items()}
    chroma = {**byte, "128": 128}
    tries = {("blended", (y, u, v)) for y in byte.values() for u in chroma.values() for v in chroma.values()}
    tries |= {("converted", c) for _, c in tries} | {("colour", S.rgb(register))} | {("colour", (c, c, c)) for c in byte.values()}

    def wrong(rule, pixels):
        how, c = rule
        got = bordered(texel[how], colour(c) if how == "converted" else c, pixels)
        return sum((colour(g) if how == "blended" else g) != S.rgb(rows[y][x]) for g, (x, y) in zip(got, pixels))

    few = [(x, y) for y in range(1, SIZE, 5) for x in range(y % 3, SIZE, 7)]
    first = {rule: wrong(rule, few) for rule in tries}
    least = min(first.values())
    left = sorted(rule for rule in tries if first[rule] == least)
    every = [(x, y) for y in range(SIZE) for x in range(SIZE)]
    errors = {rule: wrong(rule, every) for rule in left[:24]}
    least = min(errors.values())
    names = lambda value, among: [n for n, b in among.items() if b == value]        # noqa: E731
    out = []
    for how, c in sorted(rule for rule in errors if errors[rule] == least):
        keys = ("R", "G", "B") if how == "colour" else ("Y", "U", "V")
        out.append({"how": how, **{k: names(value, byte if k in "YRGB" else chroma) for k, value in zip(keys, c)}})
    return out, least


@test(requires=RAGE128_GL, cases=[f"{n}-{c}" for n in YUV_NAMES.values() for c in ("00000000", "ffffffff", "7f2080e0", "3060a8d0")], seed=1)
def r128_tex_border(t, case):
    """The four corners of an 8x8 texture, one in each quarter of the picture, 16 pixels to a texel, with bilinear filtering and wrap mode 3, for one border colour.
    12 pixels are outside, over the next 8 the border fades out, and the last 12 are between two texels. Texels are random, in the middle of their range so that few colours are cut off.
    "coloured pixels": how many aren't grey, at the edge (where the border counts) and inside. "border": the readings of the register that explain the picture, by bits, and
    the pixels they get wrong; bytes with the same value can't be told apart, nor 80 from no chroma ("128"), so 3060a8d0 is the one to go by. "alpha": the same for alpha,
    "255" if the border is opaque. "across" and "down": the colours along row and column 24, past the first and last texel's edges."""
    name, colour = case.split("-")
    fmt, register = next(f for f, n in YUV_NAMES.items() if n == name), int(colour, 16)
    rng = random.Random(t.rng.random())
    luma, chroma = (lambda: rng.randrange(0x50, 0xB0)), (lambda: rng.randrange(0x70, 0x90))
    if fmt == Y8:
        data = bytes(luma() for _ in range(64))
        parts = lambda u, v: (data[8 * v + u], 128, 128)            # noqa: E731
    elif fmt == AYUV444:                # U, Y, V, A in memory
        data = b"".join(bytes((chroma(), luma(), chroma(), rng.randrange(256))) for _ in range(64))
        parts = lambda u, v: (data[4 * (8 * v + u) + 1], data[4 * (8 * v + u)], data[4 * (8 * v + u) + 2])          # noqa: E731
    else:                               # a pair is Y U Y V or U Y V Y
        at = 0 if fmt == VYUY else 1
        data = b"".join(bytes((luma(), chroma()) if fmt == VYUY else (chroma(), luma())) for _ in range(64))
        parts = lambda u, v: (data[2 * (8 * v + u) + at], data[2 * (8 * v + (u & ~1)) + 1 - at], data[2 * (8 * v + (u | 1)) + 1 - at])      # noqa: E731
    t.save("texture", data)
    vertices = []
    for x0, y0 in ((0, 0), (32, 0), (0, 32), (32, 32)):
        place = lambda c: (c / 16 - .75 if c < 32 else c / 16 + 4.75) / 8           # noqa: E731
        s0, t0 = place(x0), place(y0)
        vertices += quad(lambda x, y: (s0 + (x - x0) / 128, t0 + (y - y0) / 128), (x0, y0, x0 + 32, y0 + 32))       # noqa: B023
    texture = unit(SOURCE, fmt, 3, s=BORDER, t=BORDER, least_filter=LINEAR, most_filter=LINEAR)
    rows = picture(t, texture, vertices, [(SOURCE, data)], PRIM_TEXTURE_BORDER_COLOR_C=register)
    inside = lambda x, y: 0 <= corners(x) < 112 and 0 <= corners(y) < 112           # noqa: E731
    coloured = [inside(x, y) for y in range(SIZE) for x in range(SIZE) if len(set(S.rgb(rows[y][x]))) > 1]
    t.result("coloured pixels", {"edge": coloured.count(False), "inside": coloured.count(True)})
    best, wrong = border_rules(rows, parts, register)
    t.result("border", best[:8], wrong=wrong)
    own = (lambda u, v: (data[4 * (8 * v + u) + 3],)) if fmt == AYUV444 else (lambda u, v: (255,))
    every = [(x, y) for y in range(SIZE) for x in range(SIZE)]
    errors = {}
    for value in {255, *(register >> k & 255 for k in BYTES.values())}:
        errors[value] = sum(a != rows[y][x] >> 24 for (a,), (x, y) in zip(bordered(own, (value,), every), every))
    least = min(errors.values())
    t.result("alpha", [n for n, value in {**{n: register >> k & 255 for n, k in BYTES.items()}, "255": 255}.items() if errors[value] == least], wrong=least)
    t.result("across", [f"{c:08x}" for c in rows[24]])
    t.result("down", [f"{row[24]:08x}" for row in rows])


WEIGHTS = ["linear-s", "linear-t", "nearest-s", "nearest-t", "linear-s-1555", "linear-s-565", "linear-s-1024", "nearest-s-1024", "linear-s-small", "linear-t-small", "linear-s-256"]


@test(requires=RAGE128_GL, cases=WEIGHTS, seed=1)
def r128_tex_weight(t, case):
    """From the middle of a black texel to the middle of the white one after it in 4096 steps: 64 rows, each a 64th of a pixel further than the last. "steps": where the value
    changes, in 4096ths, and to what. nearest: the one place it changes. 1024, 256: a texture that wide; small: one texel for the whole texture's 2."""
    how, axis, *more = case.split("-")
    w, fmt, at = 3, ARGB8888, 3
    if more and more[0] in ("256", "1024"):
        w = int(more[0]).bit_length() - 1
        at = (1 << w - 1) - 1
    elif more == ["small"]:
        w, at = 1, 0
    elif more:
        fmt = {"1555": ARGB1555, "565": RGB565}[more[0]]
    h, n = (w if w < 8 else 1), BITS[fmt] // 8
    along = lambda x, y: (y if axis == "t" else x)              # noqa: E731
    data = b"".join((0xFFFFFFFF if along(x, y) > at else 0).to_bytes(4, "little")[:n] for y in range(1 << h) for x in range(1 << w))
    texture = unit(SOURCE, fmt, w, h, least_filter=int(how == "linear"), most_filter=int(how == "linear"), s=CLAMP, t=CLAMP)
    move = lambda x, y: (at + .5 + ((x - .5) + (y - .5) / 64) / 64 + 1 / 8192) / (1 << (h if axis == "t" else w))        # noqa: E731
    other = .5 / (1 << (w if axis == "t" else h))
    rows = picture(t, texture, quad(lambda x, y: (other, move(x, y)) if axis == "t" else (move(x, y), other)), [(SOURCE, data)])
    seen = [rows[y][x] & 255 for x in range(64) for y in range(64)]
    steps = [[0, seen[0]]] + [[i, seen[i]] for i in range(1, 4096) if seen[i] != seen[i - 1]]
    t.result("values", len(set(seen)), changes=len(steps) - 1, goes_back=sum(b < a for a, b in zip(seen, seen[1:])))
    t.result("steps", steps[:300])


@test(requires=RAGE128_GL, cases=["8888", "1555", "565", "4444", "8888-masked", "8888-extreme"], seed=1)
def r128_tex_blend(t, case):
    """Four random texels blended across and down, 64 steps each way, so that the order of blending and its rounding show. The texels are logged; extreme: only 0 and ff.
    masked: TEX_CNTL_C bit 13, with one texel's alpha 0."""
    name, *more = case.split("-")
    fmt = {"8888": ARGB8888, "1555": ARGB1555, "565": RGB565, "4444": ARGB4444}[name]
    n = BITS[fmt] // 8
    four = [t.rng.getrandbits(8 * n) for _ in range(4)]
    if more == ["extreme"]:
        four = [sum(t.rng.choice((0, 255)) << k for k in (0, 8, 16, 24)) for _ in range(4)]
    if more == ["masked"]:
        four = [c | 0xFF000000 for c in four[:3]] + [four[3] & 0xFFFFFF]
    data = b"".join(four[(y > 3) * 2 + (x > 3)].to_bytes(n, "little") for y in range(8) for x in range(8))
    st = lambda x, y: ((3.5 + (x - .5) / 64 + 1 / 1024) / 8, (3.5 + (y - .5) / 64 + 1 / 1024) / 8)          # noqa: E731
    rows = picture(t, unit(SOURCE, fmt, 3, least_filter=LINEAR, most_filter=LINEAR), quad(st), [(SOURCE, data)], tex_cntl=1 << 13 if more == ["masked"] else 0)
    t.result("texels", [f"{c:0{2 * n}x}" for c in four])
    t.result("corners", [f"{rows[y][x]:08x}" for y in (0, 63) for x in (0, 63)])
    t.result("middle row", [f"{c:08x}" for c in rows[32][::8]])


# ------------------------------------------------------------ levels

STEP = 36                               # of red from one level to the next


def levels(top, least=0):
    """Memory and offsets for a square texture with one colour a level: red is STEP times its number, counted from the largest, green what's left."""
    at, memory, offsets = SOURCE, [], []
    for side in range(least, top + 1):
        k = top - side
        data = struct.pack("<I", S.argb(STEP * k, 255 - STEP * k, 0x80)) * (1 << 2 * side)
        data += data[:4] * (-len(data) % 256 // 4)              # apart, whatever a small level's pitch is
        memory.append(data)
        offsets.append(at)
        at += len(data)
    return [(SOURCE, b"".join(memory))], offsets


def cells(st):
    """64 squares of 8x8 pixels; st(i) gives (ds/dx, dt/dx, ds/dy, dt/dy) for each."""
    out = []
    for i in range(64):
        x0, y0 = i % 8 * 8, i // 8 * 8
        a, b, c, d = st(i)
        out += quad(lambda x, y: (.5 + (x - x0) * a + (y - y0) * c, .5 + (x - x0) * b + (y - y0) * d), (x0, y0, x0 + 8, y0 + 8))       # noqa: B023
    return out


def measured(rows, i):
    """The level a cell shows, from its red; or a list if it isn't one colour inside."""
    x0, y0 = i % 8 * 8, i // 8 * 8
    seen = sorted({rows[y][x] >> 16 & 255 for y in range(y0 + 1, y0 + 7) for x in range(x0 + 1, x0 + 7)})
    return round(seen[0] / STEP, 3) if len(seen) == 1 else [round(v / STEP, 3) for v in seen]


BIASES = (0x01, 0x02, 0x08, 0x10, 0x20, 0x3F, 0x40, 0x7F, 0x80, 0xC0, 0xF0, 0xFF)
LOD_CASES = [f"filter{f}" for f in range(6)] + ["filter5-fine", "filter3-fine", "filter5-least3", "filter2-least3", "filter1-mag0", "filter0-mag1", "filter5-mag0", "filter5-off"] \
    + [f"filter5-bias{b:02x}" for b in BIASES] + ["filter3-bias40", "filter3-bias80"]


@test(requires=RAGE128_GL, cases=LOD_CASES, seed=1)
def r128_tex_lod(t, case):
    """A 128x128 texture in 64 squares, from half a texel a pixel up to 64, an eighth of a level apart; fine: from 2 to 4 texels. filterN: MIN_BLEND; the magnification
    filter is the same kind unless mag says otherwise. least3: levels down to 8x8 only. off: MIP_MAP_DISABLE. bias: TEX_CNTL_C 31:24. Logged: for each square log2 of texels
    a pixel, and the level that shows."""
    kind, *more = case.split("-")
    f, opt = int(kind[-1]), more[0] if more else ""
    least = 3 if opt == "least3" else 0
    memory, offsets = levels(7, least)
    lod = (lambda i: 1 + i / 64) if opt == "fine" else (lambda i: i / 8 - 1)
    mag = int(opt[-1]) if opt.startswith("mag") else f & 1
    texture = unit(offsets, ARGB8888, 7, least=least, least_filter=f, most_filter=mag, mips=opt != "off")
    scale = lambda i: (2 ** lod(i) / 128, 0, 0, 2 ** lod(i) / 128)          # noqa: E731
    rows = picture(t, texture, cells(scale), memory, bias=int(opt[4:], 16) if opt.startswith("bias") else 0)
    t.result("levels", [[round(lod(i), 4), measured(rows, i)] for i in range(64)])


SLOPES = {
    "across": lambda k: (k, 0, 0, 1), "down": lambda k: (1, 0, 0, k), "turned": lambda k: (k * .7071, k * .7071, -k * .7071, k * .7071),
    "turned-30": lambda k: (k * .8660, k * .5, -k * .5, k * .8660), "slanted": lambda k: (k, 0, k, 1), "crossed": lambda k: (0, k, 1, 0), "only-s": lambda k: (k, 0, 0, 0),
    "uneven": lambda k: (k, 0, 0, k / 2),
}


@test(requires=RAGE128_GL, cases=list(SLOPES) + ["across-oblong", "down-oblong", "turned-oblong"], seed=1)
def r128_tex_slope(t, case):
    """Trilinear, with 1 to 64 texels a pixel one way and other steps the other way: for each square [dS/dx, dT/dx, dS/dy, dT/dy] in texels, and the level that shows. The usual
    rule is the longer of the two steps; the others tried are listed with their largest error. oblong: 128x16."""
    memory, offsets = levels(7)
    high = 4 if case.endswith("oblong") else 7
    steps = [SLOPES[case.replace("-oblong", "")](2 ** (i / 10.7)) for i in range(64)]
    texture = unit(offsets, ARGB8888, 7, high, least=0, least_filter=LINEAR_LINEAR, most_filter=LINEAR, mips=True)
    rows = picture(t, texture, cells(lambda i: tuple(v / (1 << (7, high)[k & 1]) for k, v in enumerate(steps[i]))), memory)
    got = [measured(rows, i) for i in range(64)]
    t.result("levels", [[*(round(v, 3) for v in s), g] for s, g in zip(steps, got)])
    from math import hypot, log2
    rules = {
        "longer step": lambda a, b, c, d: max(hypot(a, b), hypot(c, d)), "largest number": lambda a, b, c, d: max(map(abs, (a, b, c, d))),
        "larger sum": lambda a, b, c, d: max(abs(a) + abs(b), abs(c) + abs(d)), "larger sum of S or T": lambda a, b, c, d: max(abs(a) + abs(c), abs(b) + abs(d)),
        "step across": lambda a, b, c, d: hypot(a, b), "step down": lambda a, b, c, d: hypot(c, d), "area": lambda a, b, c, d: abs(a * d - b * c) ** .5,
        "shorter step": lambda a, b, c, d: min(hypot(a, b), hypot(c, d)), "both together": lambda a, b, c, d: hypot(a, b, c, d),
        "larger + half the smaller": lambda a, b, c, d: max(max(abs(a), abs(b)) + min(abs(a), abs(b)) / 2, max(abs(c), abs(d)) + min(abs(c), abs(d)) / 2),
    }
    errors = {}
    for name, f in rules.items():
        off = [abs(g - min(max(log2(f(*s) or 1e-9), 0), 7)) for s, g in zip(steps, got) if not isinstance(g, list)]
        errors[name] = round(max(off), 3) if off else None
    t.result("largest error", dict(sorted(errors.items(), key=lambda kv: (kv[1] is None, kv[1]))))


@test(requires=RAGE128_GL, cases=["trilinear", "nearest-level", "tilted", "trilinear-scaled", "tilted-scaled", "tilted-direct"], seed=1)
def r128_tex_far(t, case):
    """A floor: S across and T away, RHW from 1 at the bottom to 1/32 at the top; tilted: along both. scaled: every RHW times 0.3, which changes nothing
    but the level's rounding; direct: S and T sent multiplied, as Mac OS 9 does. Logged: the level down the middle column, and next to it log2 of the texels a
    pixel there, the longer step."""
    from math import hypot, log2
    memory, offsets = levels(7)
    near = (lambda x, y: 1 / 32 + y / SIZE * 31 / 32) if not case.startswith("tilted") else (lambda x, y: 1 / 32 + (x + 2 * y) / (3 * SIZE) * 31 / 32)
    times = .3 if case.endswith("scaled") else 1
    st = lambda x, y: ((x - 32) / SIZE / near(x, y) / 2, 1 / near(x, y) / 2)    # noqa: E731
    texture = unit(offsets, ARGB8888, 7, least=0, least_filter=LINEAR_NEAREST if case == "nearest-level" else LINEAR_LINEAR, most_filter=LINEAR, mips=True)
    if case.endswith("direct"):
        sent = lambda x, y: tuple(v * near(x, y) for v in st(x, y))     # noqa: E731
        rows = picture(t, texture, quad(sent, rhw=near), memory, SETUP_CNTL=S.SETUP | 4 << 3 | S.ST_DIRECT)
    else:
        rows = picture(t, texture, quad(st, rhw=lambda x, y: near(x, y) * times), memory)
    out = []
    for y in range(0, SIZE):
        x, e = 32.5, 1 / 64
        a, b, c, d = st(x + e, y + .5), st(x - e, y + .5), st(x, y + .5 + e), st(x, y + .5 - e)
        step = max(hypot(a[0] - b[0], a[1] - b[1]), hypot(c[0] - d[0], c[1] - d[1])) / (2 * e) * 128
        out.append([round(log2(step), 3), round((rows[y][32] >> 16 & 255) / STEP, 3)])
    t.result("levels", out)
    flat = [y for y in range(1, SIZE) if out[y][1] == out[y - 1][1]]
    t.result("rows with the level of the one above", len(flat))


MIX = [f"min{f}" for f in range(6)] + ["min0-mag1", "min1-mag0", "min0-mag1-bias80", "min1-mag0-bias80", "min0-mag1-bias7f", "min5-off", "min5-1555", "min4-1555", "min5-masked", "min5-fine"]


@test(requires=RAGE128_GL, cases=MIX, seed=1)
def r128_tex_mix(t, case):
    """A 16x16 texture of random texels with all its levels, in 64 squares from half a texel a pixel up to 8, a sixteenth of a level apart; fine: from 1 to 2. min: MIN_BLEND; the
    magnification filter is the same kind unless mag says otherwise. The texture is kept, to work the picture out from. Logged: a few colours."""
    first, *more = case.split("-")
    f = int(first[-1])
    fmt = ARGB1555 if "1555" in more else ARGB8888
    n = BITS[fmt] // 8
    at, memory, offsets = SOURCE, b"", []
    for side in range(5):
        data = bytes(t.rng.getrandbits(8) for _ in range(n << 2 * side))
        if "masked" in more:            # a quarter of them clear, the others opaque
            data = b"".join(data[i:i + 3] + (b"\0" if data[i + 3] < 64 else b"\xff") for i in range(0, len(data), 4))
        offsets.append(at)
        memory += data + bytes(-len(data) % 256)
        at = SOURCE + len(memory)
    t.save("texture", memory)
    mag = next((int(m[3:]) for m in more if m.startswith("mag")), f & 1)
    bias = next((int(m[4:], 16) for m in more if m.startswith("bias")), 0)
    texture = unit(offsets, fmt, 4, least=0, least_filter=f, most_filter=mag, mips="off" not in more)
    scale = lambda i: 2 ** (i / 64 if "fine" in more else i / 16 - 1) / 16      # noqa: E731
    rows = picture(t, texture, cells(lambda i: (scale(i), 0, 0, scale(i))), [(SOURCE, memory)], bias=bias, tex_cntl=1 << 13 if "masked" in more else 0)
    t.result("some", [[f"{rows[y][x]:08x}" for x in range(3, 64, 16)] for y in range(3, 64, 16)])


@test(requires=RAGE128_GL, cases=["own-st", "first-st", "own-tiled", "own-565", "alone"], seed=1)
def r128_tex_unit2(t, case):
    """Both units on; the secondary one's combiner copies its texel, so only it shows. own-st: with the second pair of coordinates, 5 texels on from the first; first-st: with the
    first pair. alone: the primary unit off. "from": how far on the texels are, and the pixels that aren't there."""
    fmt = RGB565 if case == "own-565" else ARGB8888
    other = 0x20000
    memory = [(SOURCE, b"\x11\x22\x33\x44" * 4096), (other, b"".join(struct.pack("<I", S.argb(x, y, x ^ y)) for y in range(64) for x in range(64)))]
    if fmt == RGB565:
        memory[1] = (other, b"".join(struct.pack("<H", (x & 31) << 11 | (y & 63) << 5 | (x ^ y) & 31) for y in range(64) for x in range(64)))
    texture = unit(SOURCE)
    texture.update(unit(other | (3 << 30 if case == "own-tiled" else 0), fmt, second=True, own_st=case not in ("first-st",)))
    vfmt = S.RHW | S.ST | S.ST2 | S.RHW2
    vertices = quad(texels(6, 6), fmt=vfmt, st2=texels(6, 6, 5, 9))
    on = 1 << 5 | (0 if case == "alone" else S.TEXMAP_ENABLE)
    packets = S.state(texture=texture, TEX_CNTL_C=1 << 23 | on)
    got = P.run(t, packets + [S.draw(vfmt, vertices)], sources=memory)
    t.save("after", got.after)
    t.check("in step", True, got.in_step and not got.stuck)
    after = struct.unpack("<4096I", got.after)
    rows = [after[64 * y:64 * y + 64] for y in range(64)]
    if case == "own-tiled":
        t.result("first texels", [[f"{c & 0xFFFFFF:06x}" for c in rows[y][:20]] for y in (0, 1, 16)])
        return
    place = (lambda c: (c >> 16 & 255, c >> 8 & 255)) if fmt == ARGB8888 else (lambda c: (c >> 19 & 31, c >> 10 & 63))
    wide = 64 if fmt == ARGB8888 else 32
    votes = {}
    for y in range(64):
        for x in range(64):
            u, v = place(rows[y][x])
            key = ((u - x) % wide, (v - y) % 64)
            votes[key] = votes.get(key, 0) + 1
    best = max(votes, key=votes.get)
    t.result("from", list(best), wrong=4096 - votes[best], colours=len({c for row in rows for c in row}))
