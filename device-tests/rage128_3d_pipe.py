"""Rage 128 GL 3D pixel pipeline: what happens to a texel and a vertex colour until they're a pixel.

  r128_pipe_combine    the sixteen combiner functions, for colour and alpha
  r128_pipe_factor     what each code of the four factor fields takes
  r128_pipe_second     the same for the secondary unit, whose input could be the vertex colour or the primary unit's result
  r128_pipe_precision  a vertex colour between two 8-bit values: is it kept?
  r128_pipe_range      values from the vertices below 0 and above 1
  r128_pipe_light      TEX_CNTL_C's TEX_LIGHT_FN and ALPHA_LIGHT_FN, after the combiners
  r128_pipe_fog        specular colour and vertex fog: their arithmetic and their order
  r128_pipe_table      table fog: how Z becomes an entry, and whether entries are blended
  r128_pipe_test       the alpha test's functions
  r128_pipe_key        the chroma key and the 3D colour compare, each on its own
  r128_pipe_keys       both together, and what else might switch them on
  r128_pipe_blend      every blend factor, some pairs, and ALPHA_COMB_FCN
  r128_pipe_pack       pixels of 16 and 8 bits: how channels are shortened, and how a destination is widened for blending
  r128_pipe_dither     dithering by table and by diffusion
  r128_pipe_mask       the 2D and 3D write masks
  r128_pipe_regs       which 2D writes reach the 3D copies of the registers, and the other way round

What runs 20261227-173626 and -174713 say. w(a) is a + 1, or 0 for 0; everything is an 8-bit whole number, 255 for 1, from the vertices on:

  - Combiners: f x is f (x + 1) >> 8, or 7 or 6 for the doubled ones. Blends are x + (((f - x) w(a) + 128) >> 8), by vertex, texture, constant or (12) previous alpha, or (15)
    the constant colour. 11 and 13 are f + ((x h + 128) >> 8), h being 1 - texture alpha and texture alpha without its lowest bit, 256 from 254 on. All blends for alpha are
    the same one, by the input itself, without the 128. Bit 8 does nothing.
  - Only the guide's factor codes exist. Others give 0, but in the secondary unit mostly the texel. Function 0 there passes on the primary unit's result.
  - Texture lighting does it once more, with the result as f and the vertex colour as x, but 11 and 13 give the average of the two.
  - Specular colour is added without clamping, then fog: F + ((c - F) w(f) >> 8), then it's clamped.
  - Table fog: Z in 256ths, with four more bits, blends two entries; the last one with entry 254. It takes the place of the vertices' factor.
  - Values are limited to 0 - 1 at the vertices, Z too.
  - Blending: d + ((s - d) w(fs) >> 8) where the factors add up to 1, else two products, each cut. ALPHA_COMB_FCN: add, add and wrap, subtract, subtract and wrap.
  - Dithering is for 565, 1555 and 332. Channels become sixteenths of a step: s = (v (2^n - 1) + ((v >> 7) + 1) 2^(n - 1) - 1) >> 4, for green ((v >> 6) + 1) 2^(n - 2). The table
    adds 0 to 15 by position; diffusion adds what the pixel two to the left dropped, drawn or not. DITHER_INIT 0 carries that from row to row and triangle to triangle.
  - The 2D and 3D engines share their destination, datatype, ROP, scissors and write mask. A 2D DP_GUI_MASTER_CNTL turns 3D off.
  - The colour key (run 20261227-190100) needs bit 12 of TEX_CNTL_C and CLR_CMP_FCN_3D at once: 1 rejects all texels, 2 those that differ from 0x1A24 under 0x1A28, 3 those that match.
    It's the first unit's nearest texel as stored, alpha or palette index included. Bilinear filtering takes the nearest texel in place of keyed ones. 0x1CA4 and 0x1CA8 do nothing.
    Writing 4 or 6 to 0x1A20 clears the function. With GMC bit 28 clear the 2D compare works on 3D pixels too, in one triangle of the two a pixel off within each pair.

Checked is that the packets were taken and something was drawn. The rest is logged, and every picture kept with its inputs.

A picture is 64x64 pixels. Each gets its own texel, one to one, from a random texture. The vertex colour, specular colour and fog factor are the same within a cell of 8x8,
halfway between two steps of 256, so that they're the same number however they're rounded. "fits" lists ways to do the arithmetic, with the channels each gets
wrong and by how much at most: that a product is divided by 255 and rounded, or shifted down by 8 with one factor made 0 to 256, and so on.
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
T = C.models_from("rage128_3d_tex")
S = T.S
R, P = S.R, S.P
REGISTER_NAMES = S.REGISTER_NAMES       # for tools/compare.py
RAGE128_GL, SIZE, SOURCE = C.RAGE128_GL, S.SIZE, S.SOURCE
OTHER = SOURCE + 0x8000                 # the secondary unit's texture
FOG_TABLE_INDEX, FOG_TABLE_DATA = 0x1A14, 0x1A18
CLR_CMP_CLR_3D, CLR_CMP_MSK_3D = 0x1A24, 0x1A28
FMT = S.RHW | S.BGR | S.A | S.SPEC_BGR | S.SPEC_F | S.ST
DITHER, BLEND, ALPHA_TEST, CHROMA_KEY = 1 << 8, 1 << 9, 1 << 10, 1 << 12        # TEX_CNTL_C
DITHER_TABLE, DITHER_RESET, ROUND = 1 << 1, 1 << 3, 1 << 4                      # SCALE_3D_CNTL
KEEP = 1 | 4 << 4 | 4 << 10 | 1 << 14 | 6 << 18 | 2 << 25                       # a combiner that copies the texel


def setup(t):
    """Nothing: every case starts from stop()."""


# ------------------------------------------------------------ inputs and pictures

def number(rng):
    """0 to 255, with both ends and the middle more often than the others."""
    return rng.choice((0, 255, 127, 128)) if rng.random() < .2 else rng.getrandbits(8)


def colours(rng, n):
    return [tuple(number(rng) for _ in range(4)) for _ in range(n)]         # (a, r, g, b)


def packed(colour):
    a, r, g, b = colour
    return a << 24 | r << 16 | g << 8 | b


def split(pixel):
    return pixel >> 24, pixel >> 16 & 255, pixel >> 8 & 255, pixel & 255


def between(n):
    """A channel as a float, in the middle of step n of 256."""
    return (n + .5) / 256


class Picture:
    """texel, other, input, spec, fog, before and after for each pixel, colours as (a, r, g, b) and the last two as ARGB8888 if the surface is."""


def cell(i):
    return i // 64 // 8 * 8 + i % 64 // 8


def paint(t, on=0, combine=KEEP, second=None, constant=0, textured=True, dst=("argb8888", 6), packets=(), colour=between, texels=None, draws=True, **regs):
    """The picture everything here is about. on: bits of TEX_CNTL_C. second: the secondary unit's combiner. dst: the surface's name in _rage128.py and the 3D datatype.
    packets: after the context, before the draw. draws: False if it may leave the surface as it is."""
    out = Picture()
    texels = texels or colours(t.rng, 4096)
    out.other = colours(t.rng, 4096)
    cells, specs, fogs = colours(t.rng, 64), colours(t.rng, 64), [number(t.rng) for _ in range(64)]
    memory = [(at, struct.pack("<4096I", *map(packed, c))) for at, c in ((SOURCE, texels), (OTHER, out.other))]
    texture = T.unit(SOURCE)
    texture[S.PRIM_TEXTURE_COMBINE_CNTL_C] = combine
    if second is not None:
        texture.update(T.unit(OTHER, second=True))
        texture[S.SEC_TEX_COMBINE_CNTL_C] = second
        on |= 1 << 5
    st, vertices = T.texels(6, 6), []
    for i in range(64):
        x0, y0, (a, r, g, b), sp = i % 8 * 8, i // 8 * 8, cells[i], specs[i]
        for x, y in ((x0, y0), (x0, y0 + 8), (x0 + 8, y0), (x0 + 8, y0), (x0, y0 + 8), (x0 + 8, y0 + 8)):
            vertices.append(S.vertex(FMT, x, y, rhw=1.0, st=st(x, y), bgr=(colour(r), colour(g), colour(b)), a=colour(a), spec_bgr=tuple(map(between, sp[1:])), spec_f=between(fogs[i])))
    bpp = R.DATATYPE_BY_NAME[dst[0]][1]
    before = bytes(t.rng.getrandbits(8) for _ in range(4096 * bpp))
    gmc = S.GMC_3D & ~0xF00 | dst[1] << 8
    todo = S.state(texture=texture if textured else None, constant=constant, TEX_CNTL_C=1 << 23 | on | (S.TEXMAP_ENABLE if textured else 0),
                   **{"DP_GUI_MASTER_CNTL_C": gmc, **regs}) + list(packets)
    got = P.run(t, todo + [S.draw(FMT, vertices[k:k + 96]) for k in range(0, len(vertices), 96)], name=dst[0], before=before, sources=memory)
    t.save("after", got.after)
    t.save("before", before)
    t.save("cells", struct.pack("<192I", *(packed(c) for i in range(64) for c in (cells[i], specs[i], (fogs[i], 0, 0, 0)))))
    t.save("texels", memory[0][1] + memory[1][1])
    t.check("in step", True, got.in_step and not got.stuck)
    if draws:
        t.check("something drawn", True, got.after != before)
    out.texel = texels if textured else [(255,) * 4] * 4096
    out.input, out.spec, out.fog = ([c[cell(i)] for i in range(4096)] for c in (cells, specs, fogs))
    code = {4: "I", 2: "H", 1: "B"}[bpp]
    out.before, out.after = (list(struct.unpack(f"<4096{code}", d)) for d in (before, got.after))
    return out


# ------------------------------------------------------------ arithmetic

def wide(b):
    """0 to 255 as 0 to 256."""
    return b + (b >> 7)


# a product of two numbers from 0 to 255 that stand for 0 to 1, times 2^k
MULS = {
    "/ 255, nearest": lambda a, b, k=0: ((a * b << k) * 2 + 255) // 510,
    "/ 255, cut": lambda a, b, k=0: (a * b << k) // 255,
    ">> 8": lambda a, b, k=0: a * b << k >> 8,
    ">> 8, first + top bit": lambda a, b, k=0: wide(a) * b << k >> 8,
    ">> 8, second + top bit": lambda a, b, k=0: a * wide(b) << k >> 8,
    ">> 8, first + top bit, nearest": lambda a, b, k=0: (wide(a) * b << k) + 128 >> 8,
    ">> 8, second + top bit, nearest": lambda a, b, k=0: (a * wide(b) << k) + 128 >> 8,
    ">> 8, first + 1": lambda a, b, k=0: (a + 1) * b << k >> 8,
    ">> 8, second + 1": lambda a, b, k=0: a * (b + 1) << k >> 8,
}


def one(v):
    return min(max(v, 0), 255)


def mix(f, x, a, mul):
    return one(mul(f, a) + mul(x, 255 - a))


def combined(fn, f, x, a_in, a_tex, a_const, c, mul):
    """One channel. f: the colour factor; x: the input. As 86Box has the functions, all numbers 0 to 255."""
    if fn == 0:
        return f
    if fn in (1, 2):
        return f if fn == 1 else x
    if fn in (3, 4, 5):
        return one(mul(f, x, fn - 3))
    if fn in (6, 7, 14):
        return one((f + x - (0 if fn == 6 else 128)) << (fn == 14))
    if fn in (8, 12):
        return mix(f, x, a_in, mul)
    if fn == 9:
        return mix(f, x, a_tex, mul)
    if fn == 10:
        return mix(f, x, a_const, mul)
    if fn == 11:
        return one(f + mul(x, 255 - a_tex))
    if fn == 13:
        return one(mul(f, 255 - a_tex) + x)
    return mix(f, x, c, mul)


def judge(t, what, pixels, model, muls=MULS, channels="argb"):
    """Log the ways to multiply that explain most of the picture. model(i, mul) gives pixel i as (a, r, g, b)."""
    out = {}
    for name, mul in muls.items():
        wrong, worst = [0] * 4, 0
        for i, pixel in enumerate(pixels):
            for k, (got, want) in enumerate(zip(split(pixel), model(i, mul))):
                if got != want and "argb"[k] in channels:
                    wrong[k] += 1
                    worst = max(worst, abs(got - want))
        out[name] = [sum(wrong), worst, {c: n for c, n in zip("argb", wrong) if n}]
    t.result(what, {k: out[k] for k in sorted(out, key=lambda k: out[k][0])[:3]})


# ------------------------------------------------------------ combiners

CONSTANT = (0x60, 0xC8, 0x41, 0x9D)     # a, r, g, b


@test(requires=RAGE128_GL, reboot="test", cases=[f"{n:02d}" for n in range(16)] + ["00-msb", "03-msb"], seed=1)
def r128_pipe_combine(t, case):
    """COMB_FCN and ALPHA_COMB_FCN n, of the texel and the vertex colour. msb: bit 8, which doesn't read back."""
    fn = int(case[:2])
    p = paint(t, combine=fn | 4 << 4 | (1 << 8 if "msb" in case else 0) | 4 << 10 | fn << 14 | 6 << 18 | 2 << 25, constant=packed(CONSTANT))

    def model(i, mul):
        f, x = p.texel[i], p.input[i]
        return [combined(fn, f[k], x[k], x[0], f[0], CONSTANT[0], CONSTANT[k], mul) for k in range(4)]
    judge(t, "fits", p.after, model)


def sources(p, i, second=False):
    """What a factor could be, by name, for the four channels of pixel i."""
    tex, x = (p.other if second else p.texel)[i], p.input[i]
    out = {"texture": tex, "texture alpha": (tex[0],) * 4, "input": x, "input alpha": (x[0],) * 4, "constant": CONSTANT, "constant alpha": (CONSTANT[0],) * 4,
           "zero": (0,) * 4}
    if second:
        out.update({"primary": p.texel[i], "primary alpha": (p.texel[i][0],) * 4})
    out.update({"1 - " + k: tuple(255 - v for v in c) for k, c in list(out.items())})
    return out


def named(t, p, second=False):
    """Log which source the colour is, and which the alpha."""
    wrong = {}
    for i, pixel in enumerate(p.after):
        got = split(pixel)
        for k, c in sources(p, i, second).items():
            w = wrong.setdefault(k, [0, 0])
            w[0] += any(abs(a - b) > 1 for a, b in zip(got[1:], c[1:]))
            w[1] += abs(got[0] - c[0]) > 1
    for what, k in (("colour", 0), ("alpha", 1)):
        least = min(w[k] for w in wrong.values())
        t.result(what, [n for n, w in wrong.items() if w[k] == least], wrong=least)


@test(requires=RAGE128_GL, cases=[f"{w}{n:02d}" for w in ("factor", "input") for n in range(16)] + ["factor06-no-alpha"], seed=1)
def r128_pipe_factor(t, case):
    """Copies of one factor. factor: COLOR_FACTOR and ALPHA_FACTOR n; input: INPUT_FACTOR n and INPUT_FACTOR_ALPHA n, of 8. no-alpha: without TEX_MAP_ALPHA_IN_TEXTURE."""
    n = int(case[6:8]) if case.startswith("factor") else int(case[5:7])
    if case.startswith("factor"):
        combine = 1 | n << 4 | 4 << 10 | 1 << 14 | n << 18 | 2 << 25
    else:
        combine = 2 | 4 << 4 | n << 10 | 2 << 14 | 6 << 18 | (n & 7) << 25
    regs = {"SCALE_3D_CNTL": S.SCALE & ~(1 << 30)} if "no-alpha" in case else {}
    named(t, paint(t, combine=combine, constant=packed(CONSTANT), **regs))


SECOND = [f"input{n:02d}" for n in range(16)] + [f"factor{n:02d}" for n in range(16)] + [f"fn{n:02d}" for n in (0, 3, 8, 9, 10, 11, 12, 13)] \
    + [f"alpha{n:02d}-{x}" for n in (0, 3, 6, 8, 9, 11, 13, 15) for x in ("vertex", "constant")]


@test(requires=RAGE128_GL, cases=SECOND, seed=1)
def r128_pipe_second(t, case):
    """The primary unit copies its texel; the secondary one has another texture. input, factor: as in r128_pipe_factor. fn: a function of that texture and the primary unit's
    result (INPUT_FACTOR 8, INPUT_FACTOR_ALPHA 4). alpha: an alpha function with INPUT_FACTOR_ALPHA 2 or 1; its picture is for fitting later."""
    name = case.split("-")[0]
    kind, n = name.rstrip("0123456789"), int(name[-2:])
    combine = {"input": 2 | 4 << 4 | n << 10 | 2 << 14 | 6 << 18 | (n & 7) << 25, "factor": 1 | n << 4 | 8 << 10 | 1 << 14 | n << 18 | 4 << 25,
               "fn": n | 4 << 4 | 8 << 10 | n << 14 | 6 << 18 | 4 << 25, "alpha": 1 | 4 << 4 | 8 << 10 | n << 14 | 6 << 18 | (2 if "vertex" in case else 1) << 25}[kind]
    p = paint(t, second=combine, constant=packed(CONSTANT))
    if kind == "alpha":
        t.result("some", [[p.other[i][0], p.texel[i][0], p.input[i][0], split(p.after[i])[0]] for i in range(0, 640, 40)])
        return
    if kind != "fn":
        named(t, p, second=True)
        return
    for whose, a_in in (("vertex", p.input), ("primary", p.texel)):
        judge(t, f"fits, blending by {whose} alpha",
              p.after, lambda i, mul: [combined(n, p.other[i][k], p.texel[i][k], a_in[i][0], p.other[i][0], CONSTANT[0], CONSTANT[k], mul) for k in range(4)])   # noqa: B023


@test(requires=RAGE128_GL, cases=["copy", "modulate", "times4"], seed=1)
def r128_pipe_precision(t, case):
    """64 greys, 1/2048 apart from 100/256 up, one for each cell: as they are, times white texels, and times 4 with texels of 0x40. "steps": where the result changes."""
    fn, level = {"copy": (2, 255), "modulate": (3, 255), "times4": (5, 0x40)}[case]
    order = iter(range(64 * 3 * 2 * 2 * 4))         # colour() is called for r, g, b and a of each of a cell's six vertices
    p = paint(t, combine=fn | 4 << 4 | 4 << 10 | fn << 14 | 6 << 18 | 2 << 25, texels=[(level,) * 4] * 4096,
              colour=lambda n: 100 / 256 + (next(order) // 24 + .5) / 2048)
    seen = [split(p.after[i // 8 * 512 + i % 8 * 8 + 195]) for i in range(64)]
    t.result("steps", [[i, list(c)] for i, c in enumerate(seen) if not i or c != seen[i - 1]])


@test(requires=RAGE128_GL, cases=["colour", "alpha", "specular", "fog", "depth"], seed=1)
def r128_pipe_range(t, case):
    """A value that goes from -0.5 at the left edge to 1.5 at the right one. Is it held to 0 to 1 at the vertices, or in each pixel? Logged: what 64 pixels across show. depth: Z, by table fog
    with entries in order; the others white on black."""
    fmt = S.RHW | S.BGR | S.A | S.SPEC_BGR | S.SPEC_F
    vertices = []
    for x, y in ((0, 0), (0, 64), (64, 0), (64, 0), (0, 64), (64, 64)):
        v = 2 * x / 64 - .5
        grey = lambda name, other: v if case == name else other           # noqa: E731, B023
        vertices.append(S.vertex(fmt, x, y, grey("depth", .5), rhw=1.0, bgr=(grey("colour", 0 if case == "specular" else 1.0),) * 3, a=grey("alpha", 1.0),
                                 spec_bgr=(grey("specular", 0),) * 3, spec_f=grey("fog", 1.0)))
    on = {"specular": S.SPEC_LIGHT_ENABLE, "fog": S.FOG_ENABLE, "depth": S.FOG_ENABLE}.get(case, 0)
    packets = S.state(TEX_CNTL_C=on, MISC_3D=S.MISC | (1 << 14 if case == "depth" else 0), FOG_COLOR_C=0)
    if case == "depth":
        packets += [C.type0(FOG_TABLE_INDEX, [0]), C.type0(FOG_TABLE_DATA, list(range(256)), one_reg=True)]
    got = P.run(t, packets + [S.draw(fmt, vertices)])
    t.save("after", got.after)
    t.check("in step", True, got.in_step and not got.stuck)
    row = struct.unpack("<64I", got.after[64 * 4 * 20:64 * 4 * 21])
    t.result("across", [split(v)[0 if case == "alpha" else 1] for v in row])


@test(requires=RAGE128_GL, cases=[f"colour{n:02d}" for n in range(16)] + [f"alpha{n}" for n in range(8)], seed=1)
def r128_pipe_light(t, case):
    """TEX_LIGHT_FN (TEX_CNTL_C 17:14) or ALPHA_LIGHT_FN (20:18) n, the other 0, with a combiner that copies the texel."""
    n = int(case.lstrip("colouraph"))
    p = paint(t, on=n << (14 if case.startswith("colour") else 18), constant=packed(CONSTANT))
    named(t, p)
    fits = {}
    for fn in range(16):
        for name in ("/ 255, nearest", ">> 8, second + top bit"):
            for who, f, x in (("texel, vertex", p.texel, p.input), ("vertex, texel", p.input, p.texel)):
                bad = [0, 0]
                for i in range(0, 4096, 5):
                    got = split(p.after[i])
                    for k in range(4):
                        want = combined(fn, f[i][k], x[i][k], p.input[i][0], p.texel[i][0], CONSTANT[0], CONSTANT[k], MULS[name])
                        bad[k == 0] += abs(got[k] - want) > 1
                fits[f"{fn} of {who}"] = bad if f"{fn} of {who}" not in fits else [min(a, b) for a, b in zip(bad, fits[f"{fn} of {who}"])]
    for what, k in (("colour is function", 0), ("alpha is function", 1)):
        least = min(b[k] for b in fits.values())
        t.result(what, [n for n, b in fits.items() if b[k] == least][:6], wrong=least)


# ------------------------------------------------------------ specular colour and fog

FOG_COLOUR = (0, 0xE0, 0x30, 0x85)


@test(requires=RAGE128_GL, cases=["specular", "fog", "both", "specular-untextured", "fog-white-on-black", "fog-black-on-white"], seed=1)
def r128_pipe_fog(t, case):
    """The texel, plus the specular colour, and then the fog colour by the vertices' fog factor, 255 being none."""
    fogged, shiny = "fog" in case or case == "both", "specular" in case or case == "both"
    texels = {"fog-white-on-black": [(255, 0, 0, 0)] * 4096, "fog-black-on-white": [(255,) * 4] * 4096}.get(case)
    colour = {"fog-white-on-black": (0, 255, 255, 255), "fog-black-on-white": (0,) * 4}.get(case, FOG_COLOUR)
    p = paint(t, on=(S.FOG_ENABLE if fogged else 0) | (S.SPEC_LIGHT_ENABLE if shiny else 0), texels=texels, textured="untextured" not in case, FOG_COLOR_C=packed(colour))
    base = p.texel if "untextured" not in case else p.input

    def model(first):
        def f(i, mul):
            out = list(base[i])
            for step in first:
                if step == "specular" and shiny:
                    out[1:] = [one(v + s) for v, s in zip(out[1:], p.spec[i][1:])]
                elif step == "fog" and fogged:
                    out[1:] = [mix(v, c, p.fog[i], mul) for v, c in zip(out[1:], colour[1:])]
            return out
        return f
    judge(t, "fits", p.after, model(("specular", "fog")))
    if case == "both":
        judge(t, "fits, fog first", p.after, model(("fog", "specular")))
    if case.startswith("fog-"):
        t.result("factor and level", sorted({(p.fog[i], split(p.after[i])[1]) for i in range(4096)}))


TABLES = {"ramp": (0, 1), "fine": (0x40 / 256, 0x44 / 256), "sharp": (0x40 / 256, 0x44 / 256), "low": (0, 2 / 256), "high": (254 / 256, 1), "last": (254 / 256, 1), "with-vertex": (0, 1), "with-z": (0x40 / 256, 0x44 / 256)}


@test(requires=RAGE128_GL, cases=list(TABLES), seed=1)
def r128_pipe_table(t, case):
    """White pixels in black table fog, Z rising in 4096 steps: 64 rows, each a 64th of a pixel further than the last. The table is 0 to 255 in order; sharp: 0 and 255 in turn; last: 0, but 255 in
    entry 255, to see what the last entry is blended with.
    with-vertex: the vertices have a fog factor of 64 too; with-z: the Z test is on, with 16 bits. Logged: where the level changes, in 4096ths of the range."""
    lo, hi = TABLES[case]
    entries = {"sharp": [0, 255] * 128, "last": [0] * 255 + [255]}.get(case, list(range(256)))
    fmt = S.RHW | S.BGR | S.A | S.SPEC_F
    z = lambda x, y: lo + (hi - lo) * ((x - .5) + (y - .5) / 64 + 1 / 128) / 64         # noqa: E731
    vertices = [S.vertex(fmt, x, y, z(x, y), rhw=1.0, bgr=(1.0, 1.0, 1.0), a=1.0, spec_f=between(64) if case == "with-vertex" else 1.0)
                for x, y in ((0, 0), (0, 64), (64, 0), (64, 0), (0, 64), (64, 64))]
    packets = S.state(MISC_3D=S.MISC | 1 << 14, TEX_CNTL_C=S.FOG_ENABLE | (1 if case == "with-z" else 0), FOG_COLOR_C=0)
    packets += [C.type0(FOG_TABLE_INDEX, [0]), C.type0(FOG_TABLE_DATA, entries, one_reg=True), S.draw(fmt, vertices)]
    got = P.run(t, packets)
    t.save("after", got.after)
    t.check("in step", True, got.in_step and not got.stuck)
    t.check("something drawn", True, got.after != bytes(got.before.data))
    pixel = struct.unpack("<4096I", got.after)
    seen = [split(pixel[64 * y + x])[1] for x in range(64) for y in range(64)]
    t.result("steps", [[i, seen[i]] for i in range(4096) if not i or seen[i] != seen[i - 1]][:300])


# ------------------------------------------------------------ tests and keys

@test(requires=RAGE128_GL, cases=[str(n) for n in range(8)], seed=1)
def r128_pipe_test(t, case):
    """ALPHA_TEST_OP n with a reference of 128, texels with an alpha of 120 to 136 or anything. Logged: how many of those below, at and above it are drawn."""
    n, ref = int(case), 128
    texels = [(t.rng.choice((ref, t.rng.randint(120, 136), number(t.rng))), *c[1:]) for c in colours(t.rng, 4096)]
    p = paint(t, on=ALPHA_TEST, texels=texels, draws=False, MISC_3D=S.MISC & ~(7 << 24) & ~0xFF | n << 24 | ref)
    count = {}
    for i in range(4096):
        c = count.setdefault("below" if texels[i][0] < ref else "at" if texels[i][0] == ref else "above", [0, 0])
        c[0] += p.after[i] != p.before[i]
        c[1] += 1
    t.result("drawn", count)


KEYS = ["chroma", "chroma-masked", "chroma-565", "chroma-second", "compare1", "compare2", "compare3", "compare3-masked", "compare3-no-alpha"]
KEYS += [k + "-allowed" for k in KEYS]


@test(requires=RAGE128_GL, cases=KEYS, seed=1)
def r128_pipe_key(t, case):
    """Texels with a colour of three and an alpha of two values, against a key. chroma: TEX_CNTL_C's; compareN: CLR_CMP_FCN_3D. masked: only green counts. 565: the texture is RGB565,
    keyed by what it's widened to. second: the secondary unit shows, with another texture. allowed: DP_GUI_MASTER_CNTL_C without CLR_CMP_CNTL_DIS (bit 28). Logged: for each kind of texel, how many are drawn."""
    kinds = [packed((a, *c)) for a in (0, 255) for c in ((0x10, 0x20, 0x30), (0x10, 0x20, 0x31), (0x11, 0x20, 0x30))]
    chosen = [t.rng.choice(kinds) for _ in range(4096)]
    key, mask = packed((255, 0x10, 0x20, 0x30)), 0x0000FF00 if "masked" in case else 0xFFFFFFFF
    regs = {}
    if "565" in case:
        half = [t.rng.choice((0x1234, 0x1235, 0xF81F)) for _ in range(4096)]
        kinds, chosen = sorted(set(half)), half
        key = 0xFF000000 | 0x10 << 16 | 0x45 << 8 | 0xA5        # 0x1234 with its bits repeated
        regs = {"PRIM_TEX_CNTL_C": T.unit(SOURCE, T.RGB565)[S.PRIM_TEX_CNTL_C]}
    on = CHROMA_KEY if case.startswith("chroma") else 0
    if on:
        regs.update(TEXTURE_CLR_CMP_CLR_C=key, TEXTURE_CLR_CMP_MSK_C=mask)
    else:
        regs.update(MISC_3D=S.MISC | int(case[7]) << 30)
    if "no-alpha" in case:
        regs["SCALE_3D_CNTL"] = S.SCALE & ~(1 << 30)
    if "allowed" in case:
        regs["DP_GUI_MASTER_CNTL_C"] = S.GMC_3D & ~(1 << 28)
    data = struct.pack("<4096H", *chosen) if "565" in case else struct.pack("<4096I", *chosen)
    memory = [(SOURCE, data), (OTHER, struct.pack("<4096I", *(packed(c) for c in colours(t.rng, 4096))))]
    texture = T.unit(SOURCE)
    if "second" in case:
        texture.update(T.unit(OTHER, second=True))
        on |= 1 << 5
    packets = S.state(texture=texture, TEX_CNTL_C=1 << 23 | S.TEXMAP_ENABLE | on, **regs) + S.writes([(CLR_CMP_CLR_3D, key), (CLR_CMP_MSK_3D, mask)])
    got = P.run(t, packets + [S.draw(T.FMT, T.quad(T.texels(6, 6)))], sources=memory)
    t.save("after", got.after)
    t.check("in step", True, got.in_step and not got.stuck)
    before, after = struct.unpack("<4096I", bytes(got.before.data)), struct.unpack("<4096I", got.after)
    t.result("drawn", {f"{k:08x}": [sum(after[i] != before[i] for i in range(4096) if chosen[i] == k), chosen.count(k)] for k in kinds})


TEXTURE_KEY, COMPARE = (0x1CA4, 0x1CA8), (CLR_CMP_CLR_3D, CLR_CMP_MSK_3D)
DESTINATION_KEY = 0x1820, 0x1824        # DESTINATION_3D_CLR_CMP_VAL and _MSK
CLR_CMP_CNTL, CLR_CMP_CLR_SRC, CLR_CMP_CLR_DST, CLR_CMP_MASK, SCALE_3D_DATATYPE = 0x15C0, 0x15C4, 0x15C8, 0x15CC, 0x1A20
TOGETHER = [f"both{n}" for n in range(4)] + [f"both{n}-{more}" for n in (2, 3) for more in ("masked", "zero")] \
    + ["both3-" + more for more in ("no-alpha", "allowed", "alpha-test", "datatype", "linear", "second", "second-key")] \
    + [f"{on}-{fmt}-{form}" for on in ("both3", "compare3", "chroma") for fmt in ("565", "1555", "ci8") for form in ("raw", "wide")] \
    + ["both3-565-colour", "both3-565-raw-datatype"] + ["destination", "destination-compare3", "destination-both3", "2d-source", "2d-source-both3", "2d-destination"]


@test(requires=RAGE128_GL, cases=TOGETHER, seed=1)
def r128_pipe_keys(t, case):
    """r128_pipe_key with TEX_CNTL_C's bit 12 and a CLR_CMP_FCN_3D at once (bothN; chroma, compareN: one of them). The two keys differ: 0x1CA4 has the first kind of texel, 0x1A24 the
    second, so the counts tell which of them works.
    masked: only bits all texels share count, so that all match. zero: keys and masks 0. raw: the key is the texel as stored, wide: what it becomes, colour: that without alpha.
    datatype: the texture's in 0x1A20 too. linear: four pixels a texel, bilinear. second: the secondary unit shows, second-key: and has the keyed texels.
    destination: 0x1820 and 0x1824 0, so any pixel matches. 2d: the 2D engine's CLR_CMP_CNTL, with GMC bit 28 clear; its destination key matches any pixel.
    Logged: for each kind of texel, how many are drawn, of how many."""
    first, *more = case.split("-")
    fmt = next((f for f in ("565", "1555", "ci8") if f in more), None)
    kinds = {None: [packed((a, *c)) for a in (255, 0) for c in ((0x10, 0x20, 0x30), (0x10, 0x20, 0x31), (0x11, 0x20, 0x30))],
             "565": [0x1234, 0x07FF, 0x1235, 0xF81F], "1555": [0x9234, 0x83FF, 0x1234, 0xFC1F], "ci8": [0x12, 0x34, 0x13, 0xF0]}[fmt]
    pal = [i * 0x0101 ^ 0x1234 for i in range(256)]
    decode = {None: lambda v: v, "565": lambda v: T.DECODERS["RGB565"](v, T.widen), "1555": lambda v: T.DECODERS["ARGB1555"](v, T.widen),
              "ci8": lambda v: T.DECODERS["RGB565"](pal[v], T.widen)}[fmt]
    chosen = [t.rng.choice(kinds) for _ in range(4096)]
    keys, mask = kinds[:2], 0xFFFFFFFF
    if "wide" in more or "colour" in more:
        keys = [decode(k) for k in keys]
    if "colour" in more:
        keys, mask = [k & 0xFFFFFF for k in keys], 0xFFFFFF
    if "masked" in more:
        mask = 0x0000FF00
    if "zero" in more:
        keys, mask = [0, 0], 0

    code = {None: T.ARGB8888, "565": T.RGB565, "1555": T.ARGB1555, "ci8": T.CI8}[fmt]
    data = struct.pack({None: "<4096I", "ci8": "<4096B"}.get(fmt, "<4096H"), *chosen)
    linear = int("linear" in more)
    on, texture = S.TEXMAP_ENABLE, T.unit(SOURCE, code, least_filter=linear, most_filter=linear)
    memory = [(SOURCE, data)]
    if "second" in more:
        swap = "key" in more
        texture = T.unit(OTHER if swap else SOURCE)
        texture.update(T.unit(SOURCE if swap else OTHER, second=True))
        memory.append((OTHER, struct.pack("<4096I", *(packed(c) for c in colours(t.rng, 4096)))))
        on |= 1 << 5
    function = 3 if "compare3" in case else int(first[-1]) if first.startswith("both") else 3 if "both3" in more else 0
    if "both" in case or first == "chroma":
        on |= CHROMA_KEY
    if "test" in more:
        on |= ALPHA_TEST
    regs = {"MISC_3D": S.MISC | function << 30}
    if case == "both3-no-alpha":
        regs["SCALE_3D_CNTL"] = S.SCALE & ~(1 << 30)
    if "allowed" in more or first == "2d":
        regs["DP_GUI_MASTER_CNTL_C"] = S.GMC_3D & ~(1 << 28)
    late = [(reg, value) for pair, key in zip((TEXTURE_KEY, COMPARE), keys) for reg, value in zip(pair, (key, mask))]
    if first == "destination":
        late += [(reg, 0) for reg in DESTINATION_KEY]
    else:
        late += [(DESTINATION_KEY[0], 0x5A5A5A5A), (DESTINATION_KEY[1], 0xFFFFFFFF)]
    if first == "2d":                   # source: don't draw what equals the first kind; destination: nor where memory matches
        late += [(CLR_CMP_CNTL, 0x01000005 if "source" in more else 0x500), (CLR_CMP_CLR_SRC, kinds[0]), (CLR_CMP_CLR_DST, 0), (CLR_CMP_MASK, mask if "source" in more else 0)]
    if "datatype" in more:
        late.append((SCALE_3D_DATATYPE, code))
    before = [C.type0(T.PALETTE_INDEX, [0]), C.type0(T.PALETTE_DATA, pal, one_reg=True)] if fmt == "ci8" else []
    packets = S.state(texture=texture, TEX_CNTL_C=1 << 23 | on, **regs) + before + [C.type0(reg, [value]) for reg, value in late]
    st = T.texels(6, 6, 8, 8, .25) if linear else T.texels(6, 6)
    got = P.run(t, packets + [S.draw(T.FMT, T.quad(st))], sources=memory, regs=[S.TEX_CNTL_C, S.MISC_3D, *COMPARE, *DESTINATION_KEY, CLR_CMP_CNTL])
    t.save("texture", data)
    t.save("after", got.after)
    t.check("in step", True, got.in_step and not got.stuck)
    before, after = struct.unpack("<4096I", bytes(got.before.data)), struct.unpack("<4096I", got.after)
    drawn = [a != b for a, b in zip(after, before)]
    if linear:
        t.result("drawn", sum(drawn))
    else:
        t.result("drawn", {f"{k:x}": [sum(d for d, c in zip(drawn, chosen) if c == k), chosen.count(k)] for k in kinds})


# ------------------------------------------------------------ blending

def blend_factor(n, s, d, k):
    """Factor n for channel k (0: alpha), s and d being (a, r, g, b)."""
    return {0: 0, 1: 255, 2: s[k], 3: 255 - s[k], 4: s[0], 5: 255 - s[0], 6: d[0], 7: 255 - d[0], 8: d[k], 9: 255 - d[k],
            10: 255 if k == 0 else min(s[0], 255 - d[0]), 11: s[0], 12: 255 - s[0]}.get(n, 255)


def blended(s, d, sf, df, how, mul):
    if sf in (11, 12):
        df = 16 - sf                    # 5 and 4
    elif df == 11:
        df = 12
    out = []
    for k in range(4):
        a, b = mul(s[k], blend_factor(sf, s, d, k)), mul(d[k], blend_factor(df, s, d, k))
        v = a - b if how & 2 else a + b
        out.append(v & 255 if how & 1 else one(v))
    return out


BLENDS = [(n, 0) for n in range(16)] + [(0, n) for n in range(16)] + [(4, 5), (1, 1), (1, 3), (8, 2), (9, 1), (5, 4), (10, 1), (6, 7), (11, 0), (12, 0), (11, 1),
                                                                              (2, 3), (3, 2), (8, 9), (9, 8), (7, 6), (4, 3), (6, 5), (5, 2), (3, 1), (2, 0)]


@test(requires=RAGE128_GL, cases=[f"{a:02d}-{b:02d}" for a, b in dict.fromkeys(BLENDS)] + [f"{a:02d}-{b:02d}-comb{n}" for a, b in ((1, 1), (4, 5)) for n in (1, 2, 3)], seed=1)
def r128_pipe_blend(t, case):
    """ALPHA_BLND_SRC and _DST on random ARGB8888 pixels; comb: ALPHA_COMB_FCN."""
    sf, df = int(case[:2]), int(case[3:5])
    how = int(case[-1]) if "comb" in case else 0
    p = paint(t, on=BLEND, draws=False, MISC_3D=S.MISC & ~(0xFF << 16) | sf << 16 | df << 20 | how << 12)
    judge(t, "fits", p.after, lambda i, mul: blended(p.texel[i], split(p.before[i]), sf, df, how, mul))


FORMATS = {"565": ("rgb565", 4), "1555": ("argb1555", 3), "4444": ("rgb565", 15), "332": ("8bpp", 7)}  # a surface name _rage128.py knows, and the 3D datatype
LAYOUT = {"565": ((0, 0), (11, 5), (5, 6), (0, 5)), "1555": ((15, 1), (10, 5), (5, 5), (0, 5)), "4444": ((12, 4), (8, 4), (4, 4), (0, 4)), "332": ((0, 0), (5, 3), (2, 3), (0, 2))}
SHORTEN = {"cut": lambda v, n: v >> 8 - n, "nearest": lambda v, n: (v * ((1 << n) - 1) * 2 + 255) // 510, "half added": lambda v, n: min(v + (1 << 7 - n), 255) >> 8 - n}


def fields(pixel, name):
    return [pixel >> at & (1 << n) - 1 for at, n in LAYOUT[name]]


@test(requires=RAGE128_GL, cases=[f"{f}-{k}" for f in FORMATS for k in ("copy", "copy-round", "04-05", "08-00", "00-01", "06-07")], seed=1)
def r128_pipe_pack(t, case):
    """Texels written to a surface of that format; round: SCALE_3D_CNTL's ROUND_24BIT. Or two blend factors: 00-01 leaves the destination, 08-00 multiplies by it."""
    name, what = case.split("-", 1)
    regs, on = {}, 0
    if what.startswith("copy"):
        regs = {"SCALE_3D_CNTL": S.SCALE | (ROUND if "round" in what else 0)}
    else:
        sf, df = int(what[:2]), int(what[3:])
        on, regs = BLEND, {"MISC_3D": S.MISC & ~(0xFF << 16) | sf << 16 | df << 20}
    p = paint(t, on=on, dst=FORMATS[name], draws=False, **regs)
    layout, out = LAYOUT[name], {}
    for short, cut in SHORTEN.items():
        for mul in ("/ 255, nearest", ">> 8, second + top bit", "/ 255, cut", ">> 8"):
            if what.startswith("copy") and mul != "/ 255, nearest":
                continue
            wrong = [0] * 4
            for i in range(4096):
                s = p.texel[i]
                if not what.startswith("copy"):
                    d = [T.widen(v, n) if n > 1 else 255 * v if n else 255 for v, (_, n) in zip(fields(p.before[i], name), layout)]
                    s = blended(s, d, sf, df, 0, MULS[mul])
                got = fields(p.after[i], name)
                for k, (_, n) in enumerate(layout):
                    wrong[k] += n > 0 and got[k] != cut(s[k], n)
            out[short + ("" if what.startswith("copy") else ", " + mul)] = [sum(wrong), wrong]
    t.result("fits", {k: out[k] for k in sorted(out, key=lambda k: out[k][0])[:3]})


# ------------------------------------------------------------ dithering

DITHERS = [f"{f}-{m}-{k}" for f in ("565", "1555", "4444") for m in ("table", "table-reset") for k in ("low", "high")] + ["332-table-low", "332-table-high"] \
    + [f"{f}-{m}-{k}" for f in ("565", "1555", "4444") for m in ("diffuse", "diffuse-reset") for k in ("greys", "random")] + ["332-diffuse-reset-greys", "332-diffuse-reset-random"] \
    + ["565-table-random", "565-table-reset-blend", "565-table-blend", "565-diffuse-reset-blend", "8888-table-low", "8888-diffuse-reset-greys", "565-diffuse-reset-shifted", "565-diffuse-reset-short"] \
    + [f"565-{m}-{k}" for m in ("diffuse-reset", "table") for k in ("tested", "round")] + ["565-diffuse-reset-behind", "565-diffuse-reset-keyed"]


@test(requires=RAGE128_GL, cases=DITHERS, seed=1)
def r128_pipe_dither(t, case):
    """table, diffuse: SCALE_DITHER; reset: DITHER_INIT. One big triangle, so that every row is a single run, drawn into the upper 32 rows and again into the lower ones, with the
    same texels. low, high: 8x8 squares of the greys 0 to 31 or 224 to 255; greys: rows of one grey, 4 to 252. random: random texels. blend: greys, over the surface with
    source alpha 128. shifted: starting at pixel 5. short: 16 pixels wide. round: with ROUND_24BIT. And random texels a third of which aren't drawn: by the alpha test (tested), the Z test (behind) or
    the alpha mask (keyed). Logged: whether both halves are the same, and for squares and rows each one's channels and how often."""
    name, how, *more = case.split("-")
    kind = more[-1]
    texels = []
    for y in range(32):
        for x in range(64):
            v = y // 8 * 8 + x // 8 + (224 if kind == "high" else 0) if kind in ("low", "high") else 8 * y + 4
            texels.append(tuple(t.rng.getrandbits(8) for _ in range(4)) if kind in ("random", "round", "tested", "behind") else
                          (255 * (t.rng.random() > .33), *(t.rng.getrandbits(8) for _ in range(3))) if kind == "keyed" else (128 if kind == "blend" else v, v, v, v))
    texture = T.unit(SOURCE, T.ARGB8888, 6, 5)
    dst = ("argb8888", 6) if name == "8888" else FORMATS[name]
    bpp = R.DATATYPE_BY_NAME[dst[0]][1]
    before = b"\x55" * 4096 * bpp if kind != "blend" else b"\x34\x12" * 4096
    scale = S.SCALE & ~(DITHER_TABLE | DITHER_RESET) | (ROUND if kind == "round" else 0) | (DITHER_TABLE if how == "table" else 0) | (DITHER_RESET if "reset" in more else 0)
    misc = S.MISC if kind != "blend" else S.MISC & ~(0xFF << 16) | 4 << 16 | 5 << 20
    on, regs, memory = {"blend": BLEND, "tested": ALPHA_TEST, "behind": 1, "keyed": 1 << 13}.get(kind, 0), {}, []
    if kind == "tested":
        misc = S.MISC & ~(7 << 24) & ~0xFF | 5 << 24 | 85
    if kind == "behind":                # Z16, less
        zs = [0 if t.rng.random() < .33 else 0xFFFF for _ in range(4096)]
        regs, memory = {"Z_STEN_CNTL_C": 7 << 12 | 1 << 4}, [(0x80000, struct.pack("<4096H", *zs))]
        t.save("depths", memory[0][1])
    packets = S.state(texture=texture, TEX_CNTL_C=1 << 23 | S.TEXMAP_ENABLE | DITHER | on, SCALE_3D_CNTL=scale, MISC_3D=misc, **regs,
                      DP_GUI_MASTER_CNTL_C=S.GMC_3D & ~0xF00 | dst[1] << 8)
    left, right = (5 if kind == "shifted" else 0), (15 if kind == "short" else 63)
    fmt = S.RHW | S.ST
    for top in (0, 32):
        packets.append(C.type0(S.SC_TOP_LEFT_C, [P.pair(top, left), P.pair(top + 31, right)]))
        packets.append(S.draw(fmt, [S.vertex(fmt, x, y, rhw=1.0, st=(x / 64, y / 32)) for x, y in ((0, top), (256, top), (0, top + 256))]))
    got = P.run(t, packets, name=dst[0], before=before, sources=[(SOURCE, struct.pack("<2048I", *map(packed, texels)))] + memory)
    t.save("after", got.after)
    t.save("texels", struct.pack("<2048I", *map(packed, texels)))
    t.check("in step", True, got.in_step and not got.stuck)
    t.check("something drawn", True, got.after != before)
    half = len(got.after) // 2
    t.result("both halves the same", got.after[:half] == got.after[half:], pixels=sum(got.after[k:k + bpp] != got.after[half + k:half + k + bpp] for k in range(0, half, bpp)))
    if name == "8888":
        t.result("as without dithering", list(struct.unpack("<2048I", got.after[:half])) == list(map(packed, texels)))
        return
    pixel = struct.unpack(f"<4096{'BH'[bpp - 1]}", got.after)
    if kind in ("low", "high", "greys"):
        levels = {}
        for i in range(2048):
            v, n = texels[i][1], fields(pixel[i], name)
            for k, c in enumerate("argb"):
                levels.setdefault(v, {}).setdefault(c, []).append(n[k])
        t.result("mean of each grey", {str(v): [round(sum(c) / len(c), 3) for c in by.values()] for v, by in levels.items()})
    if kind in ("low", "high"):
        t.result("squares", {str(v): ["".join(str(fields(pixel[64 * (v % 32 // 8 * 8 + y) + v % 8 * 8 + x], name)[2] & 7) for x in range(8)) for y in range(4)]
                             for v in sorted(levels) if v % 32 < 9})


# ------------------------------------------------------------ masks and registers

@test(requires=RAGE128_GL, cases=["2d", "2d-allowed", "plane", "both"], seed=1)
def r128_pipe_mask(t, case):
    """DP_WRITE_MASK (2d) with DP_GUI_MASTER_CNTL_C's WR_MSK_DIS set or not (allowed), PLANE_3D_MASK_C, or both. Logged: the bits that never changed, and those that did."""
    two, plane = 0x0FF0F0FF, 0xFF0FFF0F
    regs = {"PLANE_3D_MASK_C": plane if case in ("plane", "both") else 0xFFFFFFFF}
    if case in ("2d-allowed", "both"):
        regs["DP_GUI_MASTER_CNTL_C"] = S.GMC_3D & ~(1 << 30)
    p = paint(t, packets=[C.type0(R.DP_WRITE_MASK, [two])] if case != "plane" else [], **regs)
    changed = 0
    for a, b in zip(p.before, p.after):
        changed |= a ^ b
    t.result("written", f"{changed:08x}", dp_write_mask=f"{two:08x}", plane_mask=f"{plane:08x}")


COPIES = [S.DST_PITCH_OFFSET_C, S.DP_GUI_MASTER_CNTL_C, S.SC_TOP_LEFT_C, S.SC_BOTTOM_RIGHT_C, S.PLANE_3D_MASK_C, S.MISC_3D, S.SCALE_3D_CNTL]
TWO_D = {"DST_OFFSET": 0x1404, "DST_PITCH": 0x1408, "SC_LEFT": 0x1640, "SC_RIGHT": 0x1644, "SC_TOP": 0x1648, "SC_BOTTOM": 0x164C, "DP_DATATYPE": 0x16C4, "DP_MIX": 0x16C8,
         "DP_WRITE_MASK": 0x16CC, "DP_CNTL": 0x16C0, "CLR_CMP_CNTL": 0x15C0}
# 2D registers and what's written; pitch 64 pixels and the 3D function on wherever that's a choice
WRITES = {
    "nothing": [], "DST_PITCH_OFFSET": [(0x142C, P.pitch_offset(0x40000, 64))], "DST_OFFSET": [(0x1404, 0x40000)], "DST_PITCH": [(0x1408, 16)],
    "GMC": [(0x146C, S.GMC_3D & ~0xF00 | 4 << 8)], "GMC-no-3d": [(0x146C, (S.GMC_3D & ~0xF00 | 4 << 8) & ~(1 << 27))],
    "GMC-default-scissors": [(0x146C, (S.GMC_3D | 4 << 8) & ~8)], "GMC-default-pitch": [(0x146C, (S.GMC_3D | 4 << 8) & ~2)],
    "SC_TOP_LEFT": [(0x16EC, 0x00030005)], "SC_BOTTOM_RIGHT": [(0x16F0, 0x00310032)], "SC_LEFT": [(0x1640, 6)], "SC_BOTTOM": [(0x164C, 40)],
    "DP_WRITE_MASK": [(0x16CC, 0x00FFFF00)], "DP_DATATYPE": [(0x16C4, 4)], "DP_MIX": [(0x16C8, 0x00550200)],
    "back-DST_PITCH_OFFSET_C": [(S.DST_PITCH_OFFSET_C, P.pitch_offset(0x40000, 64))], "back-GMC_C": [(S.DP_GUI_MASTER_CNTL_C, S.GMC_3D & ~0xFF0F00 | 4 << 8 | 0x55 << 16)],
    "back-SC_TOP_LEFT_C": [(S.SC_TOP_LEFT_C, 0x00030005)], "back-SC_BOTTOM_RIGHT_C": [(S.SC_BOTTOM_RIGHT_C, 0x00310032)], "back-PLANE_3D_MASK_C": [(S.PLANE_3D_MASK_C, 0x00FFFF00)],
}


@test(requires=RAGE128_GL, cases=list(WRITES), seed=1)
def r128_pipe_regs(t, case):
    """The 3D context, then one 2D write (back: a write to a 3D copy), then every register that could have changed. Compare with "nothing". Then a triangle, to see where it goes:
    "drawn" is how many pixels of the usual surface changed."""
    regs = COPIES + list(TWO_D.values())
    tri = S.draw(S.RHW | S.BGR | S.A, [S.vertex(S.RHW | S.BGR | S.A, x, y, rhw=1.0, bgr=(.3, .6, .9), a=.5) for x, y in ((0, 0), (64, 0), (0, 64))])
    got = P.run(t, S.state() + [C.type0(reg, [value]) for reg, value in WRITES[case]] + [tri], regs=regs)
    t.check("in step", True, got.in_step and not got.stuck)
    names = {S.R.NAMES.get(r, hex(r)): v for r, v in got.regs.items() if r in COPIES}
    names.update({n: got.regs[r] for n, r in TWO_D.items()})
    t.result("after", {k: f"{v:08x}" for k, v in names.items()})
    before = bytes(got.before.data)
    t.result("drawn", sum(before[k:k + 4] != got.after[k:k + 4] for k in range(0, len(before), 4)),
             inverted=sum(before[k:k + 4] == bytes(255 - v for v in got.after[k:k + 4]) for k in range(0, len(before), 4)))
