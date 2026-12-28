"""Rage 128 GL 3D: how exactly are Z, colours and coordinates interpolated, and what do the Z formats hold?

Scenes from games (rage128_scenes.py) came out with the Z one would expect, but not to the last bit: of 16-bit Z a few pixels in a hundred were one below the plane through
the vertices, of 24-bit Z every fourth. This was for finding out how, and for the rest of the Z buffer.

  r128_depth_value    what a Z becomes in each width of Z buffer, at 0 and 1 and beyond, and which bits of it are left alone
  r128_depth_plane    slopes along x, along y and both, from less than a step a pixel to nearly the whole range
  r128_depth_order    one triangle with its vertices in all six orders
  r128_depth_size     one triangle from 8 to 2048 pixels, all but 64x64 of it cut off, and the same one in other places
  r128_depth_random   small triangles, with corners on 16ths and on quarters of a pixel
  r128_depth_split    one plane made of different triangles: do they agree?
  r128_depth_colour   four colour channels, the same way
  r128_depth_rhw      vertices at different distances: do Z, colours and fog follow the perspective?
  r128_depth_st       the texels that triangles at different distances show
  r128_depth_test     the Z test's functions for 16 and 32 bits
  r128_depth_stencil  the stencil's write mask, and the stencil in the other Z widths
  r128_depth_pitch    does bit 0 of Z_PITCH_C count?

What run 20261227-182721 says, with the scenes:

  - Vertices' Z is cut to 24 bits, for every width; 1.0 is 0xFFFFFF. Outside 0 to 1 it's limited first.
  - From the top vertex, with sides (x1, y1, z1) and (x2, y2, z2): s = 1 / (x1 y2 - x2 y1), dz/dx = z1 (y2 s) - z2 (y1 s), dz/dy = z2 (x1 s) - z1 (x2 s). Each product of x and y, the
    area, s and the sides times s are cut to the 24 bits of a float; nothing else is.
  - Slopes for 16-bit Z are whole multiples of 2^-27, cut downwards, but dz/dx upwards if the edge from the top to the bottom vertex goes left.
  - 32-bit Z has eight more bits from the interpolator, and they count in the test. Z_PIX_WIDTH 3 writes nothing. With the stencil on, 2 and 3 are 24-bit Z with stencil;
    16-bit Z is overwritten with 32-bit words.
  - Z_PITCH_C counts to the last bit, odd values too (run 20261227-202758).
  - Only texture coordinates follow the perspective. Colours are off by one level in 0.1% of the channels, right beside a step.
  - Positions are cut towards zero, so left of and above the picture too.

Checked is that the packets were taken and something was drawn. The rest is logged, and every Z buffer kept with its vertices, to fit rules to.

The picture is 64x64 ARGB8888 with the Z buffer behind it. Triangles are flat, in the colour of their number, so the picture says whose Z a pixel has. "error" is the Z drawn less
the plane at the pixel's centre, in steps: least, most and mean. Cut to a whole step, an exact Z is -1 to 0 off, -0.5 in the mean.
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
G = C.models_from("rage128_3d_geom")
T = C.models_from("rage128_3d_tex")
R, P = S.R, S.P
REGISTER_NAMES = S.REGISTER_NAMES       # for tools/compare.py
RAGE128_GL, SIZE = C.RAGE128_GL, S.SIZE

Z_AT = SIZE * SIZE * 4                  # the Z buffer, right behind the picture
Z_EN, Z_WRITE, STENCIL_EN = 1, 2, 8
ALWAYS, REPLACE = 7, 2
WIDTHS = {"z16": (0, 2, 16, 0), "z24": (1, 4, 24, 0), "z32": (2, 4, 24, 8), "code3": (3, 4, 24, 0)}      # Z_PIX_WIDTH, bytes, bits of Z and where they should be


def setup(t):
    """Nothing: every case starts from stop()."""


def tag(i):
    return 0xFF000000 | i + 1


def single(v):
    """v as the card gets it."""
    return struct.unpack("<f", struct.pack("<f", v))[0]


def z_state(width="z24", func=ALWAYS, sten=0, on=Z_EN | Z_WRITE, shade=S.FLAT, sub=4, **regs):
    v = dict(G.setups(sub, shade=shade), Z_OFFSET_C=Z_AT, Z_PITCH_C=SIZE // 8, Z_STEN_CNTL_C=WIDTHS[width][0] << 1 | func << 4 | sten, TEX_CNTL_C=S.TEX_CNTL | on)
    v.update(regs)
    return S.state(shade, **v)


def depth_run(t, packets, width="z24", z_before=None, sources=(), draws=True):
    """Draw over a random picture and Z buffer. Returns the picture's pixels, the Z buffer's words before and after. draws: False if nothing
    should be, None if either is fine."""
    n = WIDTHS[width][1]
    z_before = z_before or bytes(t.rng.getrandbits(8) for _ in range(SIZE * SIZE * n))
    before = bytes(t.rng.getrandbits(8) for _ in range(Z_AT)) + z_before
    got = P.run(t, packets, before=before, sources=sources)
    t.save("picture", got.after[:Z_AT])
    t.save("z", got.after[Z_AT:])
    t.save("z_before", z_before)
    t.check("in step", True, got.in_step and not got.stuck)
    if draws is not None:
        t.check("something drawn", draws, got.after[:Z_AT] != before[:Z_AT])
    words = lambda d: struct.unpack(f"<{SIZE * SIZE}{'H' if n == 2 else 'I'}", d)       # noqa: E731
    return struct.unpack(f"<{SIZE * SIZE}I", got.after[:Z_AT]), words(z_before), words(got.after[Z_AT:])


def plane(tri, values, cut):
    """The function (x, y) -> value through three points, positions cut to 1/cut."""
    (ax, ay), (bx, by), (cx, cy) = [(int(x * cut) / cut, int(y * cut) / cut) for x, y in tri]
    a, b, c = values
    area = (bx - ax) * (cy - ay) - (by - ay) * (cx - ax)
    if not area:
        return lambda x, y: a
    dx = ((b - a) * (cy - ay) - (c - a) * (by - ay)) / area
    dy = ((c - a) * (bx - ax) - (b - a) * (cx - ax)) / area
    return lambda x, y: a + dx * (x - ax) + dy * (y - ay)


def errors(pairs):
    """[least, most, mean] of drawn less wanted."""
    d = [a - b for a, b in pairs]
    return [round(min(d), 3), round(max(d), 3), round(sum(d) / len(d), 3)] if d else None


def triangles(t, tris, width="z24", sub=4):
    """Draw triangles of (x, y, z) and log how far their Z is off."""
    vs = [S.vertex(S.ARGB, *v, argb=tag(i)) for i, tri in enumerate(tris) for v in tri]
    t.save("vertices", struct.pack(f"<{9 * len(tris)}f", *(c for tri in tris for v in tri for c in v)))
    picture, _, z = depth_run(t, z_state(width, sub=sub) + [S.draw(S.ARGB, vs[k:k + 48]) for k in range(0, len(vs), 48)], width)
    _, _, bits, at = WIDTHS[width]
    out, exact = {}, 0
    for i, tri in enumerate(tris):
        f = plane([v[:2] for v in tri], [single(v[2]) for v in tri], 16 if sub == 4 else 4)
        pairs = [((z[k] >> at) & (1 << bits) - 1, f(k % SIZE + .5, k // SIZE + .5) * (1 << bits)) for k in range(SIZE * SIZE) if picture[k] == tag(i)]
        out[i], exact = errors(pairs), exact + sum(a == b // 1 for a, b in pairs)
    drawn = sum(p in {tag(i) for i in range(len(tris))} for p in picture)
    t.result("error", list(out.values()) if len(out) > 1 else out[0], pixels=drawn, exact=exact)
    return picture, z


def quad(x0, y0, x1, y1, f):
    """Two triangles over a rectangle, with Z from f(x, y)."""
    a, b, c, d = [(x, y, f(x, y)) for x, y in ((x0, y0), (x0, y1), (x1, y0), (x1, y1))]
    return [(a, b, c), (c, b, d)]


# ------------------------------------------------------------ values

EVEN = [i / 8 for i in range(9)]
VALUES = EVEN + [1 - 2 ** -24, 1 - 2 ** -20, 1 - 2 ** -16, 1 - 2 ** -15, 2 ** -8, 2 ** -15, 2 ** -16, 2 ** -17, 2 ** -23, 2 ** -24, 2 ** -25, 1e-20, 1e-40, -2 ** -24, -.25, -1.0, 1.25, 2.0, 1e10,
                 .5 + 2 ** -24, .5 - 2 ** -25, .3, .7]


@test(requires=RAGE128_GL, reboot="test", cases=[f"{w}{n}" for w in WIDTHS for n in ("", "-no-write", "-no-test")], seed=1)
def r128_depth_value(t, case):
    """64 squares of 8x8, each at one Z: ends, neighbours of round numbers, tiny ones, ones outside 0 to 1, and random ones. Logged: what each left in the Z buffer. no-write: TEX_CNTL_C's
    Z_WRITE_ENABLE off; no-test: Z_ENABLE off."""
    width = case.split("-")[0]
    values = VALUES + [t.rng.random() for _ in range(64 - len(VALUES))]
    on = Z_EN if "no-write" in case else Z_WRITE if "no-test" in case else Z_EN | Z_WRITE
    vs = [S.vertex(S.ARGB, *v, argb=tag(i)) for i, z in enumerate(values) for tri in quad(i % 8 * 8, i // 8 * 8, i % 8 * 8 + 8, i // 8 * 8 + 8, lambda x, y: z) for v in tri]     # noqa: B023
    _, before, after = depth_run(t, z_state(width, on=on) + [S.draw(S.ARGB, vs[k:k + 48]) for k in range(0, len(vs), 48)], width)
    changed = 0
    for a, b in zip(before, after):
        changed |= a ^ b
    t.result("bits that changed", f"{changed:08x}")
    if not changed:
        return
    rows = []
    for i, z in enumerate(values):
        seen = sorted({after[y * SIZE + x] & changed for y in range(i // 8 * 8, i // 8 * 8 + 8) for x in range(i % 8 * 8, i % 8 * 8 + 8)})
        rows.append([z, [f"{v:x}" for v in seen[:3]]])
    t.result("Z", rows)


# ------------------------------------------------------------ planes

STEP = 2 ** -24
PLANES = {
    "hair-x": [(k * STEP / 7, 0) for k in (1, 3, 11, -5)], "hair-y": [(0, k * STEP / 7) for k in (1, 3, 11, -5)], "hair": [(k * STEP / 7, j * STEP / 5) for k, j in ((1, 1), (3, -2), (11, 4), (-5, -8))],
    "gentle-x": [(k * STEP, 0) for k in (1.5, 7.3, 100.9, -33.3)], "gentle-y": [(0, k * STEP) for k in (1.5, 7.3, 100.9, -33.3)],
    "gentle": [(k * STEP, j * STEP) for k, j in ((1.5, 7.3), (-100.9, 33.3), (1000.7, -3.1), (-5000.1, -777.7))],
    "even": [(2 ** -10, 0), (0, 2 ** -10), (2 ** -10, 2 ** -11), (-2 ** -9, 2 ** -12)], "steep-x": [(k / 32, 0) for k in (.1, .33, .7, -.9)], "steep-y": [(0, k / 32) for k in (.1, .33, .7, -.9)],
    "steep": [(.3 / 32, .5 / 32), (-.3 / 32, .6 / 32), (.45 / 32, -.4 / 32), (-.5 / 32, -.45 / 32)], "whole": [(1 / 32, 0), (0, 1 / 32), (-1 / 32, 0), (.5 / 32, .5 / 32)],
}
PLANE_CASES = list(PLANES) + [f"{p}-{w}" for p in ("gentle", "steep", "whole") for w in ("z16", "z32")] + [f"random{i}" for i in range(4)]


@test(requires=RAGE128_GL, cases=PLANE_CASES, seed=1)
def r128_depth_plane(t, case):
    """Four squares of 32x32, two triangles each, on one plane. hair: less than one 24-bit step a pixel or two. whole: 0 to 1 and 1 to 0."""
    name, _, width = case.partition("-z")
    slopes = PLANES.get(name) or [(t.rng.uniform(-.4, .4) / 32, t.rng.uniform(-.4, .4) / 32) for _ in range(4)]
    tris = []
    for i, (sx, sy) in enumerate(slopes):
        x0, y0 = i % 2 * 32, i // 2 * 32
        low = max(0, -32 * sx) + max(0, -32 * sy)
        high = 1 - max(0, 32 * sx) - max(0, 32 * sy)
        base = low if name == "whole" else t.rng.uniform(low, high)
        tris += quad(x0, y0, x0 + 32, y0 + 32, lambda x, y: base + sx * (x - x0) + sy * (y - y0))       # noqa: B023
    triangles(t, tris, "z" + width if width else "z24")


ORDERS = ["abc", "bca", "cab", "acb", "cba", "bac"]


def one(k):
    """Triangle k, the same in every case."""
    rng = random.Random(f"depth {k}")
    return [(x + rng.uniform(-4, 4), y + rng.uniform(-4, 4), rng.random()) for x, y in ((6, 8), (57, 15), (20, 58))]


@test(requires=RAGE128_GL, cases=[f"{k}-{o}" for k in range(3) for o in ORDERS], seed=1)
def r128_depth_order(t, case):
    """Does it matter which vertex comes first, and which way round they go?"""
    k, order = case.split("-")
    tri = dict(zip("abc", one(int(k))))
    triangles(t, [tuple(tri[c] for c in order)])


SIZES = (8, 16, 32, 64, 128, 256, 512, 1024, 2048)


@test(requires=RAGE128_GL, cases=[f"{n}-{k}" for n in SIZES for k in range(3)] + [f"at-{x}-{y}" for x, y in ((0, 0), (1, 0), (16, 0), (0, 16), (3, 5), (7.0625, 0), (0, 9.9375), (20, 20))], seed=1)
def r128_depth_size(t, case):
    """n-k: triangle k n pixels large, with a random part of it in the picture. at: a triangle of 40 pixels moved by whole pixels and 16ths: is the error the same in the same place?"""
    if case.startswith("at"):
        _, dx, dy = case.split("-")
        tri = tuple((x + float(dx), y + float(dy), z) for x, y, z in ((2.25, 1.5, .1234567), (40.5, 9.75, .7654321), (13.125, 41.0, .4567891)))
    else:
        n, k = map(int, case.split("-"))
        corners = [(0, 0), (1, .1 + .2 * k), (.2 + .3 * k, 1)]
        px, py = [sum(c[i] for c in corners) / 3 + t.rng.uniform(-.05, .05) for i in (0, 1)]
        tri = tuple((round((x - px) * n + 32, 4), round((y - py) * n + 32, 4), t.rng.random()) for x, y in corners)
    triangles(t, [tri])


@test(requires=RAGE128_GL, cases=[f"{s}-{i}" for s in ("16ths", "quarters", "z16") for i in range(4)], seed=1)
def r128_depth_random(t, case):
    """Sixteen triangles in squares of 16x16, corners anywhere, any Z. quarters: two sub-pixel bits, as Mac OS 9 has it."""
    tris = []
    for i in range(16):
        while True:
            tri = [(i % 4 * 16 + t.rng.uniform(0, 16), i // 4 * 16 + t.rng.uniform(0, 16), t.rng.random()) for _ in range(3)]
            (ax, ay, _), (bx, by, _), (cx, cy, _) = tri
            if abs((bx - ax) * (cy - ay) - (by - ay) * (cx - ax)) > 40:
                break
        tris.append(tuple(tri))
    triangles(t, tris, "z16" if "z16" in case else "z24", 2 if "quarters" in case else 4)


SPLITS = ("two", "again", "other-way", "turned", "large", "grid8", "grid16", "strips", "fan")


@test(requires=RAGE128_GL, cases=[f"{p}-{s}" for p in ("even", "odd") for s in SPLITS], seed=1)
def r128_depth_split(t, case):
    """The same plane over the whole picture, made of: two triangles (twice, to see that it repeats), split along the other diagonal, starting with other vertices, one much larger
    triangle, squares of 8 or 16, strips 4 wide, a fan. even: every corner's Z is exact; odd: rounded to a float. Games draw decals and light maps this way and count on the Z being equal."""
    kind, split = case.split("-", 1)
    f = (lambda x, y: .25 + x / 256 + y / 512) if kind == "even" else (lambda x, y: .2345678 + x * .00391 + y * .00177)
    at = lambda x, y: (x, y, f(x, y))       # noqa: E731
    grid = lambda w, h: [tri for y in range(0, 64, h) for x in range(0, 64, w) for tri in quad(x, y, x + w, y + h, f)]      # noqa: E731
    a, b, c, d = at(0, 0), at(0, 64), at(64, 0), at(64, 64)
    m = at(20, 37)
    tris = {"other-way": [(a, b, d), (a, d, c)], "turned": [(b, c, a), (d, c, b)], "large": [(at(-16, -16), at(-16, 144), at(144, -16))], "grid8": grid(8, 8), "grid16": grid(16, 16),
            "strips": grid(4, 64), "fan": [(m, a, b), (m, b, d), (m, d, c), (m, c, a)]}.get(split) or grid(64, 64)
    triangles(t, tris)


# ------------------------------------------------------------ colours and perspective

@test(requires=RAGE128_GL, cases=[f"{k}{i}" for k in ("large", "small", "gentle") for i in range(3)], seed=1)
def r128_depth_colour(t, case):
    """Gouraud triangles, one or sixteen. gentle: channels that change by a few levels only. Drawn less the plane, in levels; the vertex colours are whole numbers of 256ths."""
    def level():
        return t.rng.randrange(256) if "gentle" not in case else 100 + t.rng.randrange(12)
    if "small" in case:
        tris = [[(i % 4 * 16 + x, i // 4 * 16 + y) for x, y in ((t.rng.uniform(0, 3), t.rng.uniform(0, 3)), (t.rng.uniform(12, 16), t.rng.uniform(0, 8)), (t.rng.uniform(0, 8), t.rng.uniform(12, 16)))]
                for i in range(16)]
    else:
        tris = [[(x + t.rng.uniform(-4, 4), y + t.rng.uniform(-4, 4)) for x, y in ((6, 8), (57, 15), (20, 58))]]
    colours = [[[level() for _ in range(4)] for _ in tri] for tri in tris]
    fmt = S.BGR | S.A
    vs = [S.vertex(fmt, x, y, a=c[0] / 256, bgr=tuple(v / 256 for v in c[1:])) for tri, cs in zip(tris, colours) for (x, y), c in zip(tri, cs)]
    t.save("vertices", struct.pack(f"<{18 * len(tris)}f", *(v for tri, cs in zip(tris, colours) for p, c in zip(tri, cs) for v in (*p, *c))))
    got = P.run(t, S.state(S.GOURAUD) + [S.draw(fmt, vs)])
    t.save("before", bytes(got.before.data))
    t.save("after", got.after)
    t.check("in step", True, got.in_step and not got.stuck)
    drawn = S.drawn_pixels(got)
    t.check("something drawn", True, bool(drawn))
    out = []
    for tri, cs in zip(tris, colours):
        mine = [p for p in S.pixels(S.spans(tri)) if p in drawn]
        planes = [plane(tri, [c[k] for c in cs], 16) for k in range(4)]
        out.append([errors([(drawn[p] >> 24 - 8 * k & 255, planes[k](p[0] + .5, p[1] + .5)) for p in mine]) for k in range(4)])
    t.result("error", out if len(out) > 1 else out[0])


@test(requires=RAGE128_GL, cases=["z", "colour", "specular", "fog"], seed=1)
def r128_depth_rhw(t, case):
    """RHW is 1 on the left edge and 1/8 on the right one; the value goes from 0 to nearly 1. Logged for a row: what's there, and what straight and perspective interpolation would give."""
    fmt = S.RHW | S.BGR | S.A | S.SPEC_BGR | S.SPEC_F
    vs = []
    for x, y in ((0, 0), (0, 64), (64, 0), (64, 0), (0, 64), (64, 64)):
        v = x / 64 * 255 / 256
        grey = lambda name, other: v if case == name else other         # noqa: E731, B023
        vs.append(S.vertex(fmt, x, y, grey("z", .5), rhw=1.0 if not x else .125, bgr=(grey("colour", 0 if case == "specular" else 1.0),) * 3, a=1.0, spec_bgr=(grey("specular", 0),) * 3,
                           spec_f=grey("fog", 1.0)))
    on = {"specular": S.SPEC_LIGHT_ENABLE, "fog": S.FOG_ENABLE}.get(case, 0)
    picture, _, z = depth_run(t, z_state(shade=S.GOURAUD, on=Z_EN | Z_WRITE | on, FOG_COLOR_C=0) + [S.draw(fmt, vs)])
    row = [(z[20 * SIZE + x] & 0xFFFFFF) >> 16 if case == "z" else picture[20 * SIZE + x] & 255 for x in range(0, 64, 4)]
    q = [(x + .5) / 64 for x in range(0, 64, 4)]
    t.result("across", row, straight=[int(255 * v) for v in q], perspective=[int(255 * v * .125 / (1 - v * .875)) for v in q])


@test(requires=RAGE128_GL, cases=[f"{k}{i}" for k in ("flat", "near", "far", "fine") for i in range(3)], seed=1)
def r128_depth_st(t, case):
    """One large triangle with a texture of 256x256 whose texels say where they are, repeated, nearest. flat: RHW 1; near: RHW from 1/2 to 1; far: from 1/50 to 1; fine: as near, with
    a span of 16384 texels, so that only the last bits of S and T show. Logged: how many pixels show the texel that exact arithmetic gives, and how far off the others are."""
    tri = [(x + t.rng.uniform(-4, 4), y + t.rng.uniform(-4, 4)) for x, y in ((6, 8), (57, 15), (20, 58))]
    span = 64.0 if "fine" in case else 2.0
    st = [(single(t.rng.uniform(0, span)), single(t.rng.uniform(0, span))) for _ in tri]
    rhw = [single(1.0 if "flat" in case else t.rng.uniform(.5, 1) if "far" not in case else 50 ** -t.rng.random()) for _ in tri]
    fmt = S.RHW | S.ST
    memory = struct.pack("<65536I", *(0xFF000000 | y << 8 | x for y in range(256) for x in range(256)))
    texture = T.unit(S.SOURCE, w=8)
    t.save("vertices", struct.pack("<15f", *(v for p, q, c in zip(tri, rhw, st) for v in (*p, q, *c))))
    got = P.run(t, S.state(texture=texture, TEX_CNTL_C=1 << 23 | S.TEXMAP_ENABLE) + [S.draw(fmt, [S.vertex(fmt, x, y, rhw=q, st=c) for (x, y), q, c in zip(tri, rhw, st)])], sources=[(S.SOURCE, memory)])
    t.save("before", bytes(got.before.data))
    t.save("after", got.after)
    t.check("in step", True, got.in_step and not got.stuck)
    drawn = S.drawn_pixels(got)
    t.check("something drawn", True, bool(drawn))
    q, s, v = [plane(tri, vals, 16) for vals in (rhw, [a[0] * b for a, b in zip(st, rhw)], [a[1] * b for a, b in zip(st, rhw)])]
    off = {}
    for (x, y), c in drawn.items():
        at = (x + .5, y + .5)
        for f, seen in ((s, c & 255), (v, c >> 8 & 255)):
            d = (seen - int(f(*at) / q(*at) * 256 // 1) + 128) % 256 - 128
            off[d] = off.get(d, 0) + 1
    t.result("texels off", sorted(off.items(), key=lambda kv: -kv[1])[:9], pixels=len(drawn))


# ------------------------------------------------------------ tests and stencil

ORDER = [lambda a, b: False, lambda a, b: a < b, lambda a, b: a <= b, lambda a, b: a == b, lambda a, b: a >= b, lambda a, b: a > b, lambda a, b: a != b, lambda a, b: True]


@test(requires=RAGE128_GL, cases=[f"{w}-{f}" for w in ("z16", "z24", "z32") for f in range(8)], seed=1)
def r128_depth_test(t, case):
    """A rectangle at Z 0.5 over Z's that are random, equal, or one off. Logged: how many pixels weren't drawn or written as they should. 32 bits: the low byte is random; does it count?"""
    width, func = case.split("-")
    _, n, bits, at = WIDTHS[width]
    mine = 1 << bits - 1
    stored = [min(max(t.rng.choice((mine - 1, mine, mine + 1, 0, (1 << bits) - 1, t.rng.randrange(1 << bits))), 0), (1 << bits) - 1) << at | (t.rng.getrandbits(8) if at else 0) for _ in range(4096)]
    if width == "z24":
        stored = [v | t.rng.getrandbits(8) << 24 for v in stored]
    vs = [S.vertex(S.ARGB, *v, argb=tag(0)) for tri in quad(0, 0, 64, 64, lambda x, y: .5) for v in tri]
    picture, before, after = depth_run(t, z_state(width, int(func)) + [S.draw(S.ARGB, vs)], width, b"".join(v.to_bytes(n, "little") for v in stored), draws=None if func == "3" else func != "0")
    want = [ORDER[int(func)](mine, v >> at & (1 << bits) - 1) for v in stored]
    t.result("not drawn as expected", sum((p == tag(0)) != w for p, w in zip(picture, want)), of=sum(want))
    t.result("Z not as expected", sum((a >> at & (1 << bits) - 1 if at or n == 2 else a & 0xFFFFFF) != (mine if w else v >> at & (1 << bits) - 1) for a, v, w in zip(after, stored, want)))
    if n == 4:
        rest = 0xFF if at else 0xFF000000
        t.result("the other byte", sorted({f"{(v & rest) >> (0 if at else 24):02x}>{(a & rest) >> (0 if at else 24):02x}" for a, v, w in zip(after, stored, want) if w and (a ^ v) & rest})[:8])


@test(requires=RAGE128_GL, cases=[f"{o}-{m:02x}" for o in ("replace", "increment", "invert") for m in (0x0F, 0x3C, 0x81)] + ["z16", "z32", "code3"], seed=1)
def r128_depth_stencil(t, case):
    """STEN_REF_MASK_C's write mask, on random stencils: checked. z16, z32, code3: the same with a Z buffer that has no room for a stencil; logged is what changes."""
    op, _, mask = case.partition("-")
    width, mask = (op, 0xFF) if op in WIDTHS else ("z24", int(mask, 16))
    code = {"increment": 3, "invert": 5}.get(op, REPLACE)
    vs = [S.vertex(S.ARGB, *v, argb=tag(0)) for tri in quad(0, 0, 64, 64, lambda x, y: .5) for v in tri]
    packets = z_state(width, sten=ALWAYS << 12 | code << 16 | code << 20 | code << 24, on=Z_EN | Z_WRITE | STENCIL_EN, STEN_REF_MASK_C=mask << 24 | 0xFF << 16 | 0x5A)
    picture, before, after = depth_run(t, packets + [S.draw(S.ARGB, vs)], width)
    t.result("drawn", sum(p == tag(0) for p in picture))
    if width == "z24":
        f = {REPLACE: lambda s: 0x5A, 3: lambda s: min(s + 1, 255), 5: lambda s: s ^ 255}[code]
        t.check("stencils", 0, sum(a >> 24 != (f(b >> 24) & mask | b >> 24 & ~mask) for a, b in zip(after, before)))
        return
    t.result("left in the Z buffer", sorted({f"{a:x}" for a in after})[:8], different=len(set(after)))


# ------------------------------------------------------------ pitch

@test(requires=RAGE128_GL, cases=[f"{w}-{p}" for w in ("z16", "z24") for p in (4, 5, 6, 7, 80, 81)], seed=1)
def r128_depth_pitch(t, case):
    """A rectangle 16 pixels wide at one Z, with a linear Z buffer of this Z_PITCH_C (in units of 8 pixels): how far apart are its rows in memory? 86Box ignores bit 0, because the Windows 98
    Direct3D driver writes 81 for a buffer it clears at 80. Mac OS X clears and draws at odd pitches."""
    width, pitch = case.split("-")
    _, n, bits, _ = WIDTHS[width]
    units, mask = int(pitch), (1 << bits) - 1
    rows = min(SIZE, SIZE * SIZE // (units * 8 + 8))
    vs = [S.vertex(S.ARGB, *v, argb=tag(0)) for tri in quad(0, 0, 16, rows, lambda x, y: .5) for v in tri]
    _, before, after = depth_run(t, z_state(width, Z_PITCH_C=units) + [S.draw(S.ARGB, vs)], width)
    written = {i for i, (a, b) in enumerate(zip(after, before)) if (a ^ b) & mask}
    place = lambda p: {y * p + x for y in range(rows) for x in range(16)}         # noqa: E731
    # a stored Z that was 0.5 already doesn't show
    fits = [p for p in range(16, units * 8 + 9) if written <= place(p) and all(after[i] & mask == 1 << bits - 1 for i in place(p))]
    t.result("pixels a row", fits[0] if len(fits) == 1 else fits, bytes=[p * n for p in fits], rows=rows, bit_0="counts" if fits == [units * 8] else "ignored" if fits == [(units & ~1) * 8] else "?")
    if not units & 1:
        t.check("an even pitch", [units * 8], fits)
