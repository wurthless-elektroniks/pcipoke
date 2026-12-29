"""Rage 128 GL 3D: how the setup engine makes steps and starts out of a triangle's vertices, to the last bit, and a few
leftovers (step 4e).

rage128_3d_depth.py found the rule for Z. Colours and texture coordinates are nearly planes through the vertices, but one
channel or coordinate in a thousand is a step off. rage128_2d_gradient.py found the interpolators' registers, from 0x1A40 on:
step across, step down and start for each channel. If the setup engine leaves its results there, they can be read after a
triangle instead of being worked out from pixels.

  r128_interp_regs      which registers from 0x1A00 to 0x1BFC a triangle changes, with everything on, or only some of it
  r128_interp_setup     32 triangles of a kind, one at a time, with those registers after each
  r128_interp_picture   16 triangles, one at a time, with the registers and the picture: colours, or a texture's texels
  r128_interp_divide    1 / RHW, read from the texels: RHW the same at each corner, S and T sent as products, so large that
                        the texels show further bits of the quotient
  r128_interp_table     the whole quotient for 65536 values of RHW: the card has a table of 256 steps and draws lines between
  r128_interp_plane     the same for the products' planes, with RHW 1, and for RHW's own, with S and T the same at each
                        corner
  r128_interp_mag       MAG_BLEND 0-7 on both units: which are linear?
  r128_interp_chroma    YUV 4:2:2 textures through the filter
  r128_interp_buffer    3D_RNDR_GEN_INDX_PRIM's second dword: does it count vertices or dwords? The vertices are in VRAM,
                        and the card only gets them with bus mastering on
  r128_interp_fetch     which dwords of a vertex buffer end up where: each holds its own number, and the setup engine's
                        registers show it

What run 20261228-121444 says:

  - The registers keep the triangle's steps and values: colours, specular colours, fog from 0x1A40 on, Z in pairs from 0x1AA0
    on, and from 0x1B00 on the three vertices as they came. Nothing shows S, T and RHW's planes, hence the texel tests.
  - Steps: s and the sides times s as for Z, but the area is cut only once. Each product with a channel's difference is
    cut towards zero, to 1/4096 level (Z: 2^-44), before the subtraction. The step across has its sign changed if the edge
    from the top to the bottom vertex goes left.
  - The value at a pixel: from the top vertex n sixteenths of a pixel to the first centre, down and across in the direction
    rows are drawn, (step >> 2) * (n >> 2) + (step >> 4) * (n & 3) for each; from there on whole steps. That gives every
    pixel, and every value read back.
  - MAG_BLEND: odd is linear, even is nearest, 2 too, in both units.
  - YUV 4:2:2 is blended and then converted.
  - Vertices in VRAM aren't fetched without bus mastering: the CCE waits for ever.

And runs 20261228-123144, -123205, -123224, -124119 and -124220:

  - S and T times RHW, and RHW: 24 bits below the power of two above the largest vertex, steps with three more. The way to the
    first centre is the sum of (step * bit) >> 4 over n's bits.
  - 1 / RHW is a table of 256 lines with 10 bits of place on each, 18 bits in and out. A product is cut to 18 bits, before the
    division and after it; negative ones have their bits inverted for it.
  - A vertex buffer's float colours aren't read: the vertices are taken to be four dwords shorter. The packet's second dword
    does nothing, and the address is cut to 8 bytes.

Checked is that the packets were taken and something was drawn, and in r128_interp_chroma the scaler's rules. The rest is
logged, and the vertices, registers and pictures are kept, to fit rules to.

"vertices": three vertices a triangle, as the dwords sent: X, Y, Z and the format's fields. "registers": the 128 dwords from
0x1A00 on for each triangle, with those from before the first one in front.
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
D = C.models_from("rage128_3d_depth")
S, T, R, P = D.S, D.T, D.R, D.P
BM = C.models_from("rage128_bm")
REGISTER_NAMES = S.REGISTER_NAMES       # for tools/compare.py
RAGE128_GL, SIZE, SOURCE = C.RAGE128_GL, S.SIZE, S.SOURCE

FIRST, COUNT = 0x1A00, 128              # the registers looked at
COLOUR = S.BGR | S.A
COORDINATES = S.RHW | S.ST
EVERYTHING = S.RHW | S.BGR | S.A | S.SPEC_BGR | S.SPEC_F | S.ST | S.ST2 | S.RHW2
SECOND_UNIT = 1 << 5                    # TEX_CNTL_C
FIELDS = [(name, n) for bit, name, n in S.FLOATS if EVERYTHING & bit]


def setup(t):
    """Nothing: every case starts from stop()."""


# ------------------------------------------------------------ drawing and reading back

def texture_of_places():
    """256x256 texels that say where they are: S in blue, T in green."""
    return struct.pack("<65536I", *(0xFF000000 | y << 8 | x for y in range(256) for x in range(256)))


def state_for(fmt, on=0):
    """The 3D state for a vertex format. on: more of TEX_CNTL_C."""
    texture = None
    if fmt & S.ST:
        texture = T.unit(SOURCE, w=8)
        on |= S.TEXMAP_ENABLE
    if fmt & S.ST2:
        texture.update(T.unit(SOURCE, w=8, second=True, own_st=True))
        on |= SECOND_UNIT
    return S.state(texture=texture, TEX_CNTL_C=1 << 23 | on, Z_OFFSET_C=D.Z_AT, Z_STEN_CNTL_C=1 << 1 | 7 << 4)


def feed(t, card, packets):
    """Packets through the FIFO, in pieces of half its size, until they're done."""
    stream = C.padded([d for p in packets for d in p])
    depth = C.PIO_MODES[P.MODE]
    for at in range(0, len(stream), depth // 2):
        with t.rig.batch() as b:
            b.poll(card.regs + C.PM4_STAT, 0xFFF, depth, 200_000)
            for i, value in enumerate(stream[at:at + depth // 2]):
                b.write32(card.regs + C.FIFO_WINDOW + 4 * (i & 1), value & 0xFFFFFFFF)
    with t.rig.batch() as b:
        b.delay(20)
        b.poll(card.regs + C.PM4_STAT, C.PM4_BUSY_BITS | 1 << 17 | 0xFFF, depth, 200_000)
        card.wait_idle(b)


def look(t, card):
    with t.rig.batch() as b:
        got = [b.read32(card.regs + FIRST + 4 * n) for n in range(COUNT)]
    return [r.value for r in got]


def measure(t, state, fmt, tris, pictures=False, memory=()):
    """Draw triangles (lists of three vertices' dwords) one by one. Returns the registers before the first and after each.
    pictures: also the picture of each, over zeroes."""
    words = C.need_image(t)
    card = R.card_for(t)
    dtype, _ = R.DATATYPE_BY_NAME["argb8888"]
    limit = P.pair(P.EDGE, P.EDGE)
    C.stop(t, card)
    C.write_ucode(card, words)
    blank = bytes(4 * SIZE * SIZE)

    def begin():
        """The CCE on, with the state set and a blank picture. VRAM is written with it off."""
        C.stop(t, card)
        t.rig.write_block(card.vram, blank, 4)
        card.flush_pixel_cache()
        with t.rig.batch() as b:
            card.queue_writes(b, [(reg, limit if reg in (R.DEFAULT_SC_BOTTOM_RIGHT, R.SC_BOTTOM_RIGHT) else value)
                                  for reg, value in card.default_state(dtype, SIZE, 0)])
            card.wait_idle(b)
        C.start(card, P.MODE)
        feed(t, card, state)

    card.engine_reset()
    for at, data in memory:
        t.rig.write_block(card.vram + at, data, 4)
    images = []
    try:
        begin()
        registers = [look(t, card)]
        for i, tri in enumerate(tris):
            if pictures and i:
                begin()
            feed(t, card, [S.draw(fmt, tri)])
            registers.append(look(t, card))
            if pictures:
                C.stop(t, card)
                images.append(t.rig.read_block(card.vram, len(blank), 4))
    finally:
        C.stop(t, card)
    card.finish()
    t.save("vertices", b"".join(struct.pack(f"<{len(v)}I", *v) for tri in tris for v in tri))
    t.save("registers", b"".join(struct.pack(f"<{COUNT}I", *row) for row in registers))
    if pictures:
        t.stream_note("image", format="argb8888", pitch=4 * SIZE)
        t.save("pictures", b"".join(images))
        t.check("something drawn", True, any(image != blank for image in images))
    return registers


def changed(registers):
    """{register: its value after the first triangle} for those that aren't always the same."""
    return {f"{FIRST + 4 * n:04x}": f"{registers[1][n]:08x}" for n in range(COUNT) if len({row[n] for row in registers}) > 1}


# ------------------------------------------------------------ triangles

def shape(rng, kind):
    """Three corners. Any order and either way round, but for large, which is as in r128_depth_colour."""
    u = rng.uniform
    if kind == "large":
        return [(x + u(-4, 4), y + u(-4, 4)) for x, y in ((6, 8), (57, 15), (20, 58))]
    if kind == "small":
        x, y = u(0, 50), u(0, 50)
        return [(x + u(0, 12), y + u(0, 12)) for _ in range(3)]
    if kind == "flat":                  # a row or two high
        y = u(4, 58)
        return [(u(0, 63), y + u(0, 2)) for _ in range(3)]
    if kind == "none":                  # between the pixels' centres, so there is nothing to walk
        x, y = rng.randrange(60) + .55, rng.randrange(60) + .55
        return [(x + u(0, .9), y + u(0, .9)) for _ in range(3)]
    if kind == "outside":               # past the picture's edges, also above and to the left
        return [(u(-150, 200), u(-150, 200)) for _ in range(3)]
    if kind == "big":
        return [(u(-900, 1000), u(-900, 1000)) for _ in range(3)]
    return [(u(0, 63), u(0, 63)) for _ in range(3)]


def simple(n):
    """Right-angled ones with sides of 16 and 32 pixels and round values, for reading the registers by eye."""
    tri = [[(8, 8), (24, 8), (8, 24)], [(8, 8), (40, 8), (8, 40)], [(8, 8), (40, 8), (40, 24)], [(24, 8), (40, 40), (8, 40)],
           [(24.5, 8.5), (8.5, 24.5), (40.5, 40.5)]][n % 5]
    return tri, [(0, .5, 0), (0, 0, .5), (.5, .5, .5), (.25, .5, 1), (1, 0, 0), (1 / 256, 1, 255 / 256),
                 (0, 1 / 4096, 1 / 65536)][n % 7]


def triangle(rng, kind, fmt, n):
    """The n-th triangle of a kind, as the vertices' dwords. Kinds that aren't shape()'s are about the values:
    steady, the same at each corner; near, less than two levels apart; whole, levels; wild, outside 0 to 1, and coordinates
    up to 64."""
    corners, round_values = simple(n) if kind == "simple" else (shape(rng, kind), None)
    if kind != "simple" and rng.random() < .5 and kind != "large":
        corners = corners[::-1]
    base = {}

    def value(name, k, i):
        """Field name's k-th number at corner i."""
        if round_values:
            return round_values[i] if name not in ("rhw", "rhw2") else 1.0
        if name in ("rhw", "rhw2"):
            return 1.0 if kind == "steady" else rng.uniform(.1, 1)
        span = 1 if name not in ("st", "st2") else 64 if kind == "wild" else 2
        if kind == "steady":
            return base.setdefault((name, k), span * rng.random())
        if kind == "near":
            return base.setdefault((name, k), .99 * rng.random()) + rng.random() / 128
        if kind == "whole":
            return span * rng.randrange(256) / 256
        if kind == "wild" and span == 1:
            return rng.uniform(-1, 2)
        return span * rng.random()

    out = []
    for i, (x, y) in enumerate(corners):
        fields = {name: tuple(value(name, k, i) for k in range(count)) if count > 1 else value(name, 0, i)
                  for name, count in FIELDS}
        out.append(S.vertex(fmt, x, y, value("z", 0, i), **fields))
    return out


KINDS = ["simple", "large", "any", "small", "flat", "none", "outside", "big", "steady", "near", "whole", "wild"]
USED = {"everything": (EVERYTHING, D.Z_EN | D.Z_WRITE | S.SPEC_LIGHT_ENABLE | S.FOG_ENABLE), "position": (0, 0),
        "colour": (COLOUR, 0), "z": (0, D.Z_EN | D.Z_WRITE), "specular": (COLOUR | S.SPEC_BGR, S.SPEC_LIGHT_ENABLE),
        "fog": (COLOUR | S.SPEC_F, S.FOG_ENABLE),
        "coordinates": (COORDINATES, 0), "both-units": (COORDINATES | S.ST2 | S.RHW2, 0)}


@test(requires=RAGE128_GL, cases=list(USED), seed=1)
def r128_interp_regs(t, case):
    """Eight triangles with these fields and what uses them on. "changed": the registers that aren't always the same,
    after the first triangle, whose corners are (8, 8), (24, 8) and (8, 24) with 0, 1/2 and 0. "second look": those that
    read differently a second time."""
    fmt, on = USED[case]
    tris = [triangle(t.rng, "simple", fmt, n) for n in range(4)] + [triangle(t.rng, "any", fmt, n) for n in range(4)]
    registers = measure(t, state_for(fmt, on), fmt, tris, memory=[(SOURCE, texture_of_places())])
    t.result("changed", changed(registers))
    t.result("constant", {f"{FIRST + 4 * n:04x}": f"{registers[0][n]:08x}" for n in range(COUNT)
                          if len({row[n] for row in registers}) == 1 and registers[0][n]})
    card = R.card_for(t)
    a, b = look(t, card), look(t, card)
    t.result("second look", [f"{FIRST + 4 * n:04x}" for n in range(COUNT) if a[n] != b[n]])


@test(requires=RAGE128_GL, cases=KINDS + ["any-again", "colour-any", "coordinates-any"], seed=1)
def r128_interp_setup(t, case):
    """32 triangles of a kind with everything on; or, with a prefix, with those fields only."""
    use, _, kind = case.replace("any-again", "any").rpartition("-")
    fmt, on = USED[use or "everything"]
    tris = [triangle(t.rng, kind, fmt, n) for n in range(35 if kind == "simple" else 32)]
    registers = measure(t, state_for(fmt, on), fmt, tris, memory=[(SOURCE, texture_of_places())])
    t.result("changed", changed(registers))


@test(requires=RAGE128_GL, seed=1,
      cases=[f"{use}-{kind}" for use in ("colour", "coordinates") for kind in ("large", "any", "small", "outside")])
def r128_interp_picture(t, case):
    """16 triangles of a kind, each with its picture. colour: Gouraud; coordinates: a 256x256 texture whose
    texels hold their place."""
    use, kind = case.split("-")
    fmt, on = USED[use]
    tris = [triangle(t.rng, kind, fmt, n) for n in range(16)]
    measure(t, state_for(fmt, on), fmt, tris, pictures=True, memory=[(SOURCE, texture_of_places())])


# ------------------------------------------------------------ texture coordinates, bit by bit

FAR = 0x100000                          # a texture of 1024x1024 texels that say where they are: S in bits 9:0, T in 19:10


def pictures(t, fmt, groups, **regs):
    """Groups of triangles (lists of three vertices' dwords), each drawn over zeroes with that texture."""
    words = C.need_image(t)
    card = R.card_for(t)
    dtype, _ = R.DATATYPE_BY_NAME["argb8888"]
    limit = P.pair(P.EDGE, P.EDGE)
    state = S.state(texture=T.unit(FAR, w=10), TEX_CNTL_C=1 << 23 | S.TEXMAP_ENABLE, **regs)
    blank = bytes(4 * SIZE * SIZE)
    C.stop(t, card)
    C.write_ucode(card, words)
    card.engine_reset()
    t.rig.write_block(card.vram + FAR, struct.pack("<1048576I", *(1 << 31 | n for n in range(1 << 20))), 4)
    images = []
    try:
        for tris in groups:
            C.stop(t, card)
            t.rig.write_block(card.vram, blank, 4)
            card.flush_pixel_cache()
            with t.rig.batch() as b:
                card.queue_writes(b, [(reg, limit if reg in (R.DEFAULT_SC_BOTTOM_RIGHT, R.SC_BOTTOM_RIGHT) else value)
                                      for reg, value in card.default_state(dtype, SIZE, 0)])
                card.wait_idle(b)
            C.start(card, P.MODE)
            vertices = [v for tri in tris for v in tri]
            feed(t, card, state + [S.draw(fmt, vertices[k:k + 96]) for k in range(0, len(vertices), 96)])
            C.stop(t, card)
            images.append(t.rig.read_block(card.vram, len(blank), 4))
    finally:
        C.stop(t, card)
    card.finish()
    t.save("vertices", b"".join(struct.pack(f"<{len(v)}I", *v) for tris in groups for tri in tris for v in tri))
    t.stream_note("image", format="argb8888", pitch=4 * SIZE)
    t.save("pictures", b"".join(images))
    t.check("something drawn", True, all(image != blank for image in images))
    return [struct.unpack(f"<{SIZE * SIZE}I", image) for image in images]


def product_vertex(x, y, q, s, t):
    """With S and T already times RHW."""
    return S.vertex(COORDINATES, x, y, rhw=q, st=(s, t))


DIRECT = dict(SETUP_CNTL=S.SETUP | 4 << 3 | S.ST_DIRECT)
DIVISORS = {
    "random": lambda rng, i: 1 + rng.getrandbits(23) / (1 << 23),
    "steps": lambda rng, i: 1 + i / 1024,
    "fine": lambda rng, i: 1.3 + i / (1 << 23),
    "coarse": lambda rng, i: 1.7 + i / (1 << 18),
    "scale": lambda rng, i: (1 + rng.getrandbits(23) / (1 << 23)) * 2.0 ** (i % 16 - 12),
}


DIVIDE = [f"{kind}-{a}-{b}" for kind in ("random", "steps", "fine", "coarse") for a, b in ((0, 7), (4, 14))]


@test(requires=RAGE128_GL, seed=1, cases=DIVIDE + ["scale-0-7", "range-1", "range-2"])
def r128_interp_divide(t, case):
    """1024 small triangles, each with its own RHW, the same at its corners. S and T are 2^a and 2^b, so S's texel has
    the quotient's first bits and T's further ones. range: S is anything from 2^-12 to 2^20 and T the same negative. "less
    than exact": by how much, in 2^-(b + 10), and how many of them; the pixel at each triangle's top left."""
    kind, *powers = case.split("-")
    rng, tris, sent = t.rng, [], []
    for i in range(1024):
        x, y = i % 32 * 2, i // 32 * 2
        q = D.single((DIVISORS["random"] if kind == "range" else DIVISORS[kind])(rng, i))
        if kind == "range":
            s = D.single(2.0 ** (i % 32 - 12) * (1 + rng.getrandbits(23) / (1 << 23)))
            sent.append((q, s, -s))
        else:
            sent.append((q, 2.0 ** int(powers[0]), 2.0 ** int(powers[1])))
        tris.append([product_vertex(*c, *sent[-1]) for c in ((x, y), (x + 2, y), (x, y + 2))])
    image, = pictures(t, COORDINATES, [tris], **DIRECT)
    off = {}
    for i, (q, s, v) in enumerate(sent):
        c = image[i // 32 * 2 * SIZE + i % 32 * 2]
        d = (int(v / q * 1024 // 1) - (c >> 10 & 1023) + 512) % 1024 - 512
        off[d] = off.get(d, 0) + 1
    t.result("less than exact", sorted(off.items(), key=lambda kv: -kv[1])[:12])


@test(requires=RAGE128_GL, cases=range(8), seed=1)
def r128_interp_table(t, case):
    """RHW is 1 + (1024 step + place) / 2^18 for 32 steps a case and 256 places in each: every fourth, but also the first
    and the last. S and T are the largest number of 18 bits, so the quotient comes through whole: T's texel has its last ten
    bits, S's the ones from the eighth up. Logged: the first and last quotient of each step, as 18-bit numbers."""
    most = (1 << 18) - 1
    groups, sent = [], []
    for step in range(32 * case, 32 * case + 32):
        sent += [1024 * step + (4 * i + step % 4 if 0 < i < 255 else 1023 if i else 0) for i in range(256)]
    for k in range(0, len(sent), 1024):
        tris = []
        for i, place in enumerate(sent[k:k + 1024]):
            x, y = i % 32 * 2, i // 32 * 2
            q = 1 + place / (1 << 18)
            tris.append([product_vertex(*c, q, most / (1 << 17), most / 1024) for c in ((x, y), (x + 2, y), (x, y + 2))])
        groups.append(tris)
    images = pictures(t, COORDINATES, groups, **DIRECT)
    got = []
    for k, place in enumerate(sent):
        c = images[k >> 10][(k & 1023) // 32 * 2 * SIZE + k % 32 * 2]
        low, high = c >> 10 & 1023, c & 1023
        near = (1 << 36) / ((1 << 18) + place)
        got.append(low + 1024 * round((near - low) / 1024))
        if high & 7 != low >> 7:
            got[-1] = -1
    t.result("steps", [[got[k], got[k + 255]] for k in range(0, len(got), 256)], torn=got.count(-1))


@test(requires=RAGE128_GL, cases=[f"{kind}-{shape}" for kind in ("products", "products-large", "apart", "rhw", "rhw-far")
                                  for shape in ("large", "any")], seed=1)
def r128_interp_plane(t, case):
    """12 triangles, a picture each. products: RHW 1, S random from 0 to 1 (large: to 16) and T 128 times that,
    which shows seven more bits of the same plane. apart: S and T each random, from 0 to 8. rhw: S and T 1 and 128, and RHW
    from 1/2 to 1 (far: from 1/50)."""
    kind, _, form = case.rpartition("-")
    rng, groups = t.rng, []
    for n in range(12):
        corners = shape(rng, form)
        if form == "any" and n & 1:
            corners = corners[::-1]
        tri = []
        for x, y in corners:
            s = D.single(rng.random() * {"products": 1, "products-large": 16}.get(kind, 8))
            q = 1.0
            if kind.startswith("rhw"):
                s, q = 1.0, D.single(rng.uniform(.5, 1) if kind == "rhw" else 50 ** -rng.random())
            tri.append(product_vertex(x, y, q, s, 128 * s if kind != "apart" else rng.random() * 8))
        groups.append([tri])
    pictures(t, COORDINATES, groups, **DIRECT)


# ------------------------------------------------------------ filters

@test(requires=RAGE128_GL, cases=[f"{unit}-{n}" for unit in ("first", "second") for n in range(8)], seed=1)
def r128_interp_mag(t, case):
    """An 8x8 texture over the whole picture. nearest has one colour for eight pixels; "values" counts how many there are."""
    which, n = case.split("-")
    data = b"".join(struct.pack("<I", S.argb(x * 36, y * 36, 0)) for y in range(8) for x in range(8))
    second = which == "second"
    texture = T.unit(SOURCE + 0x1000, w=3)
    texture.update(T.unit(SOURCE, w=3, most_filter=int(n), least_filter=T.NEAREST, second=second))
    memory = [(SOURCE, data), (SOURCE + 0x1000, bytes(256))]
    rows = T.picture(t, texture, T.quad(lambda x, y: (x / 64, y / 64)), memory, tex_cntl=SECOND_UNIT if second else 0)
    values = len({c for row in rows for c in row})
    t.result("filter", "nearest" if values <= 64 else "linear", values=values)


def chroma_reading(data, fmt, along):
    """The filtered picture of 8x8 texels, 8 pixels to a texel, by one way to treat chroma. "blended" is the scaler's: Y, U
    and V are blended, each texel having its pair's chroma, and then converted. "converted": texels become colours first.
    "nearest chroma": only Y is blended."""
    luma, chroma = (0, 1) if fmt == T.VYUY else (1, 0)

    def parts(u, v):
        at = 2 * (8 * v + u)
        return data[at + luma], data[(at & ~2) + chroma], data[at + 2 - (at & 2) + chroma]

    def pixel(x, y):
        pu, pv = 2 * x - 7, 2 * y - 7               # sixteenths of a texel, from the first one's middle
        u, v, wx, wy = pu >> 4, pv >> 4, pu & 15, pv & 15
        near = parts(min(max(u + (wx >> 3), 0), 7), min(max(v + (wy >> 3), 0), 7))
        four = [parts(min(max(u + i, 0), 7), min(max(v + j, 0), 7)) for j in (0, 1) for i in (0, 1)]
        if along == "converted":
            four = [S.rgb(T.yuv(*c)) for c in four]
        out = []
        for a, b, c, d in zip(*four):
            p, q = a * (16 - wx) + b * wx + 4 >> 3, c * (16 - wx) + d * wx + 4 >> 3
            out.append(p * (16 - wy) + q * wy + 16 >> 5)
        if along == "converted":
            return S.argb(*out) & 0xFFFFFF
        return T.yuv(*(out if along == "blended" else (out[0], *near[1:]))) & 0xFFFFFF
    return [[pixel(x, y) for x in range(64)] for y in range(64)]


@test(requires=RAGE128_GL, cases=[f"{f}-{unit}" for f in ("vyuy", "yvyu") for unit in ("first", "second")], seed=1)
def r128_interp_chroma(t, case):
    """8x8 random texels in the range Y, U and V are held to, eight pixels to a texel, with bilinear filtering and
    clamping."""
    name, which = case.split("-")
    fmt = T.VYUY if name == "vyuy" else T.YVYU
    rng = random.Random(t.rng.random())
    data = bytes(rng.randrange(16, 236) for _ in range(128))
    own = dict(w=3, most_filter=T.LINEAR, least_filter=T.LINEAR, s=T.CLAMP, t=T.CLAMP)
    texture = T.unit(SOURCE, fmt, **own)
    if which == "second":
        texture = {**T.unit(SOURCE + 0x1000, w=3), **T.unit(SOURCE, fmt, second=True, **own)}
    # a 64th of a texel on, as coordinates come out slightly low
    st = lambda x, y: ((x + 1 / 8) / 64, (y + 1 / 8) / 64)          # noqa: E731
    memory = [(SOURCE, data), (SOURCE + 0x1000, bytes(256))]
    rows = T.picture(t, texture, T.quad(st), memory, tex_cntl=SECOND_UNIT if which == "second" else 0)
    t.save("texture", data)
    wrong = {}
    for along in ("blended", "converted", "nearest chroma"):
        want = chroma_reading(data, fmt, along)
        wrong[along] = sum(rows[y][x] & 0xFFFFFF != want[y][x] for y in range(64) for x in range(64))
    t.result("wrong pixels", wrong)
    t.check("pixels (blended)", 0, wrong["blended"])


# ------------------------------------------------------------ vertex buffers

SIZES = [6, 11, 12, 13, 24, 48, 60, 90, 117, 118, 119, 120, 121, 128, 240, 1200]


@test(requires=RAGE128_GL, needs_dma=True, seed=1,
      cases=[f"list-{n}" for n in SIZES] + [f"indexed-{n}" for n in SIZES] + [f"window-{n}" for n in (12, 120)])
def r128_interp_buffer(t, case):
    """Four triangles, one in each quarter, from a buffer in VRAM with 12 vertices of 10 dwords, and n in the
    packet's second dword. "right": the quarters that look as when drawn from the packet itself. Bus mastering is on,
    without it the card waits for ever. window: the address 32 MB up; the same vertices are in the PC's memory there."""
    walk, n = case.split("-")
    fmt = COLOUR | COORDINATES
    corners = [(x + a, y + b) for x, y in ((0, 0), (32, 0), (0, 32), (32, 32))
               for a, b in ((3.3, 4.2), (28.6, 8.4), (9.1, 27.7))]
    vertices = [S.vertex(fmt, x, y, rhw=1.0, bgr=[t.rng.random() for _ in range(3)], a=1.0,
                         st=(t.rng.random(), t.rng.random())) for x, y in corners]
    order = t.rng.sample(range(12), 12) if walk == "indexed" else list(range(12))
    places = [None] * 12
    for i, at in enumerate(order):
        places[at] = vertices[i]
    data = struct.pack("<120I", *(d for v in places for d in v)) + bytes(4096)
    cntl = 12 << 16 | (1 if walk == "indexed" else 2) << 4 | S.LIST
    indices = [a | b << 16 for a, b in zip(order[::2], order[1::2])] if walk == "indexed" else []
    packet = C.type3(0x23, [SOURCE | (BM.WINDOW if walk == "window" else 0), int(n), fmt, cntl] + indices)
    before = bytes(t.rng.getrandbits(8) for _ in range(4 * SIZE * SIZE))
    want = P.run(t, S.state() + [S.draw(fmt, vertices)], before=before)
    with BM.Memory(t, "none") as m:
        m.write(SOURCE, data)
        got = P.run(t, S.state() + [packet], before=before, sources=[(SOURCE, data)], mode=7)
    t.save("before", before)
    t.save("want", want.after)
    t.save("after", got.after)

    def quarter(image, k):
        x, y = k % 2 * 128, k // 2 * 32
        return b"".join(image[256 * (y + j) + x:256 * (y + j) + x + 128] for j in range(32))

    t.check("the packet's own vertices draw", 4, sum(quarter(want.after, k) != quarter(before, k) for k in range(4)))
    t.result("right", [k for k in range(4) if quarter(got.after, k) == quarter(want.after, k)],
             untouched=[k for k in range(4) if quarter(got.after, k) == quarter(before, k)],
             in_step=got.in_step, stuck=got.stuck)


FETCHED = {"3": 0, "4": S.ARGB, "5": S.RHW | S.ARGB, "8": S.RHW | S.ARGB | S.SPEC_FRGB | S.ST, "10": COLOUR | COORDINATES}
SLOT = 0x1B00                           # the setup engine's vertices, 32 bytes each: S, T, RHW, specular, Z, colour, X and Y


@test(requires=RAGE128_GL, needs_dma=True, seed=1,
      cases=[f"{size}-{walk}-{n}-0" for size in FETCHED for walk in ("list", "indexed") for n in (3, 6)]
      + [f"{size}-list-3-{at}" for size in ("4", "8", "10") for at in (4, 8, 16, 32)] + ["8-inline-3-0", "10-inline-3-0"])
def r128_interp_fetch(t, case):
    """The case: dwords a vertex, how they're sent, how many vertices, and the bytes the buffer is moved by. "vertices": of the last
    three, the numbers of the dwords that arrived as X, Y, Z, RHW, S and T, and the colour as it is. Dword n of the buffer is
    the float n + 1 and up to 15/16. Floats that aren't one of these are given as they are."""
    size, walk, n, at = case.split("-")
    size, n, at, fmt = int(size), int(n), int(at), FETCHED[size]
    data = [S.bits(k + 1 + k * k % 13 / 16) for k in range(256)]
    if walk == "inline":
        packet = C.type3(0x25, [fmt, n << 16 | 3 << 4 | S.LIST] + data[:n * size])
    else:
        order = list(range(n))[::-1] + [0] * (n & 1) if walk == "indexed" else []
        cntl = n << 16 | (1 if walk == "indexed" else 2) << 4 | S.LIST
        indices = [a | b << 16 for a, b in zip(order[::2], order[1::2])]
        packet = C.type3(0x23, [SOURCE + at, n * size, fmt, cntl] + indices)
    memory = bytes(at) + struct.pack("<256I", *data)
    with BM.Memory(t, "none") as m:
        m.write(SOURCE, memory)
        got = P.run(t, S.state() + [packet], sources=[(SOURCE, memory)], mode=7, regs=[SLOT + 4 * k for k in range(24)])

    def number(value):
        f = struct.unpack("<f", struct.pack("<I", value))[0]
        return int(f) - 1 if 1 <= f < 257 and S.bits(f) in data else f"{value:08x}"

    out = []
    for k in range(3):
        s, v, q, _, z, colour, place, _ = (got.regs[SLOT + 32 * k + 4 * i] for i in range(8))
        out.append([(place >> 20 & 0xFFF) - 1, (place >> 4 & 0xFFF) - 1, number(z)] + ([number(q)] if fmt & S.RHW else [])
                   + ([number(s), number(v)] if fmt & S.ST else []) + ([f"{colour:08x}"] if fmt else []))
    t.result("vertices", out, in_step=got.in_step, stuck=got.stuck)
