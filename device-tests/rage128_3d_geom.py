"""Rage 128 GL 3D geometry: which pixels lines, points and wireframe triangles draw, triangles with vertices outside the picture, and the
polygon stipple. What's left after rage128_3d_tri.py and rage128_scenes.py, which settled ordinary triangles.

  r128_geom_line     lines in all directions, with whole, quarter, sixteenth and any coordinates; SETUP_CNTL's bit for the last pixel
  r128_geom_strip    line strips: is a shared pixel drawn twice, and which vertex colours a line
  r128_geom_ramp     colours along a line
  r128_geom_point    points: which pixel
  r128_geom_face     triangles as lines or points (PM4_VC_FPU_SETUP's face functions), against the same three lines or points by themselves
  r128_geom_cover    triangles with negative and far away vertices, 2 sub-pixel bits, rounded positions, WINDOW_XY_OFFSET
  r128_geom_type2    primitive 7, said to be another kind of triangle list
  r128_geom_stipple  a 32x32 stipple: what BRUSH_Y_X moves, and the order of the bits
  r128_geom_brush    the other brush types on triangles, and the stipple on lines and points
  r128_geom_unstipple  the stipple with other settings: what it takes to see it

What run 20261227-154355 says:

  - A line's pixels are OpenGL's diamond exit rule, on positions cut like a triangle's. line_pixels() with "card" has the ties; it gives every pixel of all
    454 lines there. SU_POLY_LINE_NOT_LAST does nothing: the last pixel is never added.
  - Colours along a line start with the first vertex's at the first pixel and go up by the same step for each pixel, cut.
  - A point is the pixel it's in. Wireframe faces are exactly their three lines or points, and a strip its lines.
  - Positions are cut toward zero, so vertices left of and above the picture move right and down. PM4_VC_FPU_SETUP bit 15 rounds to nearest instead.
  - WINDOW_XY_OFFSET is X in bits 31:16 and Y in 15:0, both signed, in sixteenths of a pixel; quarters if SETUP_CNTL says 2 sub-pixel bits when it's written.
  - Primitive 7 is a triangle list. Vertices left over hang the CCE until it's reset.

And run 20261227-155503:

  - Raster operations work on finished 3D pixels, the pixel being the source, with the brush as the pattern. A stipple or any other brush only does something if
    the operation in DP_GUI_MASTER_CNTL_C uses the pattern. SRCCOPY, which Mesa sets for its polygon stipple, doesn't. (In the run before, r128_geom_stipple
    and r128_geom_brush had it too, so nothing showed.) The bit order is the 2D brush's.
  - A line's first drawn pixel has the first vertex's colour, also if that isn't the pixel the vertex is in.

And run 20261227-161528, with PATCOPY: the brush is the 2D engine's in every way. BRUSH_Y_X moves it by bits 4:0 and 12:8, not 20:16; lines take the pattern along
their length, each from its start, and points its first pixel.

Checked is that the card took the packets and that lines and points are within a pixel of where they should be. The rest is logged: every
line with its pixels, and the rules that explain all lines of a case ("rules that fit"), so that one can be picked for all cases. A rule is

  sub-pixel bits, then the pixels along the longer axis:
    centres    those whose centre lies between the ends, the first end included
    floor      from the first end's pixel to before the second's
    floor+     the same with the second's
    diamond    OpenGL's diamond exit rule, both axes
    card       the same with the card's ties, see card_line()
  and the place on the shorter axis:
    centre     the line at the pixel's centre
    dda        steps of one from the first end
    bresenham  between the middles of the ends' pixels
  "up" or "down" is where a tie goes. diagonal: which axis counts as longer for a line at 45 degrees.

The time lines and points take is in rage128_3d_time.py, r128_time_line.
"""
import importlib.util
import os
from fractions import Fraction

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
RAGE128_GL, SIZE = C.RAGE128_GL, S.SIZE

POINTS, LINES, LINE_STRIP, TYPE2 = 1, 2, 3, 7
NOT_LAST = 1 << 18                      # SETUP_CNTL SU_POLY_LINE_NOT_LAST
SUB_4 = 1 << 19                         # and the sub-pixel bits; PM4_VC_FPU_SETUP has its own
FPU_SUB_4, FPU_ROUND = 1 << 7, 1 << 15
ONE = 256                               # coordinates in 1/256 pixel


def setup(t):
    """Nothing: every case starts from stop()."""


# ------------------------------------------------------------ pictures with many things in them

def tag(i):
    """A colour for thing i of up to 64, far enough apart to know it again."""
    return 0xFF000040 | 32 + 24 * (i & 7) << 16 | 32 + 24 * (i >> 3) << 8


def untag(c):
    r, g, b = S.rgb(c)
    i, j = round((r - 32) / 24), round((g - 32) / 24)
    if 0 <= i < 8 and 0 <= j < 8 and abs(b - 64) <= 2 and abs(r - 32 - 24 * i) <= 2 and abs(g - 32 - 24 * j) <= 2:
        return j << 3 | i
    return None


def setups(sub=4, last=False, shade=S.FLAT, rounded=False, **fpu):
    """The two set-up registers, which have to agree about the sub-pixel bits."""
    f, s = S.fpu(shade, **fpu), S.SETUP | 4 << 3
    if sub == 2:
        f, s = f & ~FPU_SUB_4, s & ~SUB_4
    if last:
        s &= ~NOT_LAST
    return {"PM4_VC_FPU_SETUP": f | (FPU_ROUND if rounded else 0), "SETUP_CNTL": s}


def things(t, groups, prim, regs, extra=()):
    """Draw each group of positions in its own colour, and return [set of pixels] for each. Colours that are nobody's are checked for."""
    vs = [S.vertex(S.ARGB, x, y, argb=tag(i)) for i, g in enumerate(groups) for x, y in g]
    n = len(groups[0])
    packets = [S.draw(S.ARGB, vs[k:k + 12 * n], prim) for k in range(0, len(vs), 12 * n)]
    got = P.run(t, S.state(S.FLAT, **regs) + list(extra) + packets)
    t.save("before", bytes(got.before.data))
    t.save("after", got.after)
    t.check("in step", True, got.in_step and not got.stuck)
    out, strange = [set() for _ in groups], 0
    for p, c in S.drawn_pixels(got).items():
        i = untag(c)
        if i is None or i >= len(groups):
            strange += 1
        else:
            out[i].add(p)
    t.check("pixels of no known colour", 0, strange)
    return out


# ------------------------------------------------------------ rules for lines

SNAPS = {"16ths": lambda v: int(v * 16) * 16, "quarters": lambda v: int(v * 4) * 64, "uncut": lambda v: round(v * 256)}
ALONG = ("card", "centres", "floor", "floor+", "diamond")
WHOLE = ("card", "diamond")              # rules for both axes
ACROSS = ("centre up", "centre down", "dda", "bresenham up", "bresenham down")
RULES = [f"{s}, {a}, {b}, diagonal {d}" for s in SNAPS for a in ALONG for b in (ACROSS if a not in WHOLE else ("-",)) for d in ("xy" if a not in WHOLE else "-")]


def in_diamond(p, a, b):
    """OpenGL: the segment from a to b goes through pixel p's diamond and doesn't end in it."""
    cx, cy = p[0] * ONE + ONE // 2, p[1] * ONE + ONE // 2
    if abs(b[0] - cx) + abs(b[1] - cy) < ONE // 2:
        return False
    lo, hi = Fraction(0), Fraction(1)
    for sx, sy in ((1, 1), (1, -1), (-1, 1), (-1, -1)):         # sx * (x - cx) + sy * (y - cy) < half
        at0 = sx * (a[0] - cx) + sy * (a[1] - cy) - ONE // 2
        step = sx * (b[0] - a[0]) + sy * (b[1] - a[1])
        if step == 0:
            if at0 >= 0:
                return False
        elif step > 0:
            hi = min(hi, Fraction(-at0, step))
        else:
            lo = max(lo, Fraction(-at0, step))
    return lo < hi


def card_line(a, b):
    """The pixels of a line on the card, from its cut ends. Along the longer axis (X at 45 degrees), a pixel is drawn if the line passes its middle or starts
    inside its diamond, and doesn't end inside it. On the other axis it's the one the line is in there; exactly between two, the lower
    number, but the higher if the line is level or upright."""
    dx, dy = b[0] - a[0], b[1] - a[1]
    m = 0 if abs(dx) >= abs(dy) else 1
    dm, dn = (dx, dy)[m], (dx, dy)[1 - m]
    if not dm:
        return set()
    d, out = 1 if dm > 0 else -1, set()
    inside = lambda q, p, n: abs(q[m] - p * ONE - ONE // 2) + abs(q[1 - m] - n * ONE - ONE // 2) < ONE // 2         # noqa: E731
    for p in range(a[m] // ONE, b[m] // ONE + d, d):
        middle = p * ONE + ONE // 2
        v = a[1 - m] + Fraction((middle - a[m]) * dn, dm)
        n = int(v // ONE) - (1 if dn and v % ONE == 0 else 0)
        passes = (middle - a[m]) * d > 0 and (b[m] - middle) * d >= 0
        if (passes or inside(a, p, n)) and not inside(b, p, n):
            out.add((p, n) if m == 0 else (n, p))
    return {(x, y) for x, y in out if 0 <= x < SIZE and 0 <= y < SIZE}


def line_pixels(rule, start, end):
    """The pixels rule says a line has, inside the picture."""
    snap, along, across, diagonal = rule.split(", ")
    a, b = [tuple(SNAPS[snap](v) for v in p) for p in (start, end)]
    dx, dy = b[0] - a[0], b[1] - a[1]
    if along == "card":
        return card_line(a, b)
    if along == "diamond":
        box = [range(max(min(a[k], b[k]) // ONE - 1, 0), min(max(a[k], b[k]) // ONE + 1, P.EDGE) + 1) for k in (0, 1)]
        return {(x, y) for x in box[0] for y in box[1] if in_diamond((x, y), a, b)}
    m = 0 if abs(dx) > abs(dy) or abs(dx) == abs(dy) and diagonal.endswith("x") else 1
    dm, dn, m0, m1, n0, n1 = (b[m] - a[m], b[1 - m] - a[1 - m], a[m], b[m], a[1 - m], b[1 - m])
    d = 1 if dm >= 0 else -1
    if along == "centres":
        if d > 0:
            places = range(-((ONE // 2 - m0) // ONE), -((ONE // 2 - m1) // ONE))
        else:
            places = range((m0 - ONE // 2) // ONE, (m1 - ONE // 2) // ONE, -1)
    else:
        places = range(m0 // ONE, m1 // ONE + (d if along == "floor+" else 0), d)
    out = set()
    for p in places:
        if across.startswith("bresenham"):
            k, pm, pn = abs(p - m0 // ONE), abs(m1 // ONE - m0 // ONE), n1 // ONE - n0 // ONE
            v = Fraction(k * pn, pm) + Fraction(1, 2) if pm else Fraction(1, 2)
            n = n0 // ONE + (v // 1 if across.endswith("up") else -(-v // 1) - 1)
        else:
            if across == "dda":
                v = n0 + Fraction(abs(p - m0 // ONE) * ONE * dn, abs(dm)) if dm else Fraction(n0)
            else:
                v = n0 + Fraction((p * ONE + ONE // 2 - m0) * dn, dm) if dm else Fraction(n0)
            v /= ONE
            n = -(-v // 1) - 1 if across.endswith("down") else v // 1
        out.add((p, int(n)) if m == 0 else (int(n), p))
    return {(x, y) for x, y in out if 0 <= x < SIZE and 0 <= y < SIZE}


def judge_lines(t, lines, drawn):
    """Log each line and the rules that fit them all, and check that they are roughly there."""
    wrong = {rule: sum(line_pixels(rule, a, b) != got for (a, b), got in zip(lines, drawn)) for rule in RULES}
    best = min(wrong.values())
    t.result("rules that fit", [r for r, n in wrong.items() if not n], closest=[r for r, n in wrong.items() if n == best][:12], lines_wrong=best)
    t.result("lines", [[list(a), list(b), sorted(map(list, got))] for (a, b), got in zip(lines, drawn)])
    away = missing = 0
    for (a, b), got in zip(lines, drawn):
        length = max(abs(b[0] - a[0]), abs(b[1] - a[1]), 1e-9)
        for x, y in got:                # the distance from the segment, the longer of the two axes
            k = min(max(((x + .5 - a[0]) * (b[0] - a[0]) + (y + .5 - a[1]) * (b[1] - a[1])) / ((b[0] - a[0]) ** 2 + (b[1] - a[1]) ** 2 + 1e-12), 0), 1)
            away += max(abs(x + .5 - a[0] - k * (b[0] - a[0])), abs(y + .5 - a[1] - k * (b[1] - a[1]))) > 1.5
        whole = all(0 <= v <= SIZE for p in (a, b) for v in p)
        missing += whole and not length - 2 <= len(got) <= length + 2
    t.check("pixels away from their line", 0, away)
    t.check("lines of the wrong length", 0, missing)


def cells(t, near, quantum=None):
    """Sixteen lines, one in each 16x16 cell, from near(rng) twice: positions inside the cell."""
    out = []
    for i in range(16):
        x, y = i % 4 * 16, i // 4 * 16
        line = [near(t.rng), near(t.rng)]
        if quantum:
            line = [[int(v * quantum) / quantum for v in p] for p in line]
        out.append([(x + p[0], y + p[1]) for p in line])
    return out


COMPASS = [(12, 0), (12, 5), (10, 10), (4, 12), (0, 12), (-5, 12), (-10, 10), (-12, 4), (-12, 0), (-12, -5), (-10, -10), (-4, -12), (0, -12), (5, -12),
           (10, -10), (12, -4)]


def compass(offset):
    """The sixteen directions, from the point offset into a pixel."""
    out = []
    for i, (dx, dy) in enumerate(COMPASS):
        x, y = i % 4 * 16 + (1 if dx > 0 else 14 if dx < 0 else 7), i // 4 * 16 + (1 if dy > 0 else 14 if dy < 0 else 7)
        out.append([(x + offset, y + offset), (x + offset + dx, y + offset + dy)])
    return out


def lines_of(t, kind):
    inside = lambda rng: [rng.uniform(1, 15), rng.uniform(1, 15)]           # noqa: E731
    if kind.startswith("compass"):
        return compass({"corner": 0, "centre": .5, "low": .25, "high": .75}[kind.split("-")[1]])
    if kind == "sixteenths":
        return cells(t, inside, 16)
    if kind == "quarters":
        return cells(t, inside, 4)
    if kind == "short":                 # under two pixels, some of no length
        out = []
        for i in range(16):
            x, y = i % 4 * 16 + 4 + t.rng.randrange(16) / 16, i // 4 * 16 + 4 + t.rng.randrange(16) / 16
            far = (0, .5, 1, 2)[i // 4]
            out.append([(x, y), (x + t.rng.randrange(-16, 17) / 16 * far, y + t.rng.randrange(-16, 17) / 16 * far)])
        return out
    if kind == "axis":                  # level and upright ones at every sub-pixel place
        return [[(i % 4 * 16 + 2 + i / 16, i // 4 * 16 + 3 + i / 16), (i % 4 * 16 + (12 + i / 16 if i & 1 else 2 + i / 16), i // 4 * 16 + (3 + i / 16 if i & 1 else 13 + i / 16))]
                for i in range(16)]
    if kind == "long":                  # few, so that they hardly cross
        return [[(t.rng.uniform(1, 63), 6 * i + t.rng.uniform(1, 4)), (t.rng.uniform(1, 63), 6 * i + t.rng.uniform(1, 4))] for i in range(10)]
    if kind == "outside":
        return [[(t.rng.uniform(-30, -1), 7 * i + t.rng.uniform(1, 6)), (t.rng.uniform(65, 90), 7 * i + t.rng.uniform(1, 6))][::1 if i & 1 else -1] for i in range(9)]
    return cells(t, inside)


LINE_KINDS = ["compass-corner", "compass-centre", "compass-low", "compass-high", "axis", "quarters", "sixteenths", "any", "any-2", "short", "long", "outside"]
LINE_CASES = [f"{k}/{n}" for k in LINE_KINDS for n in ("4bit", "4bit-last")] + [f"{k}/2bit" for k in ("compass-centre", "sixteenths", "any", "short")] \
    + ["any/4bit-round", "compass-low/4bit-round"]


@test(requires=RAGE128_GL, reboot="test", cases=LINE_CASES, seed=1)
def r128_geom_line(t, case):
    """A line list. The case says where the ends are, then the sub-pixel bits; last: SETUP_CNTL SU_POLY_LINE_NOT_LAST clear; round:
    PM4_VC_FPU_SETUP bit 15. compass: sixteen directions from a pixel's corner, its centre and a quarter away from either."""
    kind, how = case.split("/")
    lines = lines_of(t, kind)
    drawn = things(t, lines, LINES, setups(2 if how == "2bit" else 4, last="last" in how, rounded="round" in how))
    judge_lines(t, lines, drawn)


ZIGZAG = [(4.3, 8.6), (24.7, 12.2), (30.1, 40.8), (55.6, 44.3), (50.2, 9.9), (8.8, 57.4)]


@test(requires=RAGE128_GL, cases=[f"{p}-{v}{e}" for p in ("list", "strip") for v in ("first", "last") for e in ("", "-end")], seed=1)
def r128_geom_strip(t, case):
    """Five joined lines, flat shaded by the first or last vertex, as a list or a strip. Each pixel is blended ONE and ONE onto black, so one that
    is drawn twice shows. end: SETUP_CNTL SU_POLY_LINE_NOT_LAST clear."""
    prim, which, *end = case.split("-")
    colours = [0x010000, 0x000100, 0x000001, 0x100000, 0x001000, 0x000010]
    at = list(range(6)) if prim == "strip" else [k for i in range(5) for k in (i, i + 1)]
    vs = [S.vertex(S.ARGB, *ZIGZAG[k], argb=colours[k]) for k in at]
    regs = {**setups(last=bool(end), ogl=which == "last"), "MISC_3D": S.MISC & ~0xFF0000 | 1 << 16 | 1 << 20, "TEX_CNTL_C": S.TEX_CNTL | 1 << 9}
    got = P.run(t, S.state(S.FLAT, **regs) + [S.draw(S.ARGB, vs, LINE_STRIP if prim == "strip" else LINES)], before=bytes(SIZE * SIZE * 4))
    t.save("after", got.after)
    t.check("in step", True, got.in_step and not got.stuck)
    after = R.Surface(got.after, SIZE * 4, 4)
    count = [{} for _ in colours]       # {pixel: times} for each vertex's colour
    for y in range(SIZE):
        for x in range(SIZE):
            c = after.get(x, y)
            for i, one in enumerate(colours):
                n = (c & one * 15) // one
                if n:
                    count[i][x, y] = n
    t.result("pixels in each vertex's colour", [len(c) for c in count])
    corners = {}
    for i, p in enumerate(ZIGZAG):
        around = {(int(p[0]) + dx, int(p[1]) + dy) for dx in (-1, 0, 1) for dy in (-1, 0, 1)}
        corners[f"vertex {i + 1}"] = {f"{x},{y}": f"{after.get(x, y) & 0xFFFFFF:06x}" for x, y in sorted(around) if after.get(x, y) & 0xFFFFFF}
    t.result("at the joints", corners)
    t.result("drawn twice in one colour", sum(n > 1 for c in count for n in c.values()))
    t.check("something drawn", True, sum(map(len, count)) > 100)


RAMPS = {"late": [(3.9, 20.8), (60.2, 20.8)], "late-back": [(60.1, 20.2), (3.8, 20.2)], "late-steep": [(20.8, 60.05), (35.4, 2.8)], "outside": [(-20.3, 20.4), (60.8, 25.6)],
         "short": [(10.2, 20.4), (15.7, 22.9)], "level": [(3.3, 20.4), (60.8, 20.4)], "back": [(60.8, 20.4), (3.3, 20.4)], "slanted": [(5.2, 4.7), (58.9, 41.3)], "steep": [(20.6, 60.1), (35.4, 2.8)]}


@test(requires=RAGE128_GL, cases=[f"{k}-{s}" for k in RAMPS for s in ("gouraud", "solid")], seed=1)
def r128_geom_ramp(t, case):
    """One line from one colour to another. Logged for each channel: drawn minus the ramp (least, most, mean) with the place along the longer axis
    taken at the pixel's centre, at its start, and counted in pixels from the first one drawn or from the one the line starts in. late: the first
    vertex's own pixel isn't drawn. outside: the line starts left of the picture."""
    kind, shade = case.rsplit("-", 1)
    a, b = RAMPS[kind]
    colours = [S.argb(240, 10, 128, 255), S.argb(20, 220, 90, 30)]
    vs = [S.vertex(S.BGR | S.A, *p, bgr=S.unit(c), a=(c >> 24) / 255) for p, c in zip((a, b), colours)]
    solid = shade == "solid"
    got = P.run(t, S.state(S.SOLID if solid else S.GOURAUD, 0xFF336699, **setups(shade=S.SOLID if solid else S.GOURAUD)) + [S.draw(S.BGR | S.A, vs, LINES)])
    t.save("after", got.after)
    t.check("in step", True, got.in_step and not got.stuck)
    m = 0 if abs(b[0] - a[0]) >= abs(b[1] - a[1]) else 1
    drawn = sorted(S.drawn_pixels(got).items(), key=lambda kv: kv[0][m] * (1 if b[m] > a[m] else -1))
    t.result("pixels", [[x, y, f"{c:08x}"] for (x, y), c in drawn])
    t.check("something drawn", True, len(drawn) > (3 if kind == "short" else 40))
    if solid:
        t.check("one colour", ["ff336699"], sorted({f"{c:08x}" for _, c in drawn}))
        return
    q = S.SNAPS["4 bits, down"]
    lo, hi = q(a[m]) / ONE, q(b[m]) / ONE
    for name, place in (("steps from its start", lambda i, p: abs(p - int(lo // 1)) / abs(hi - lo)),
                        ("centre", lambda i, p: (p + .5 - lo) / (hi - lo)), ("start", lambda i, p: (p - lo) / (hi - lo)), ("steps", lambda i, p: i / abs(hi - lo))):
        rows = {}
        for ch, shift in (("r", 16), ("g", 8), ("b", 0), ("a", 24)):
            u, v = (min((c >> shift & 255) / 255 * 256 // 1, 255) for c in colours)
            err = [(c >> shift & 255) - (u + (v - u) * place(i, p[m])) for i, (p, c) in enumerate(drawn)] or [999.0]
            rows[ch] = [round(min(err), 3), round(max(err), 3), round(sum(err) / len(err), 3)]
        t.result(f"error, {name}", rows)


# ------------------------------------------------------------ points

@test(requires=RAGE128_GL, cases=["x", "y", "any", "2bit", "round", "edges"], seed=1)
def r128_geom_point(t, case):
    """64 points, one in each 8x8 cell. x, y: at every sixteenth of a pixel, the other coordinate at the centre. edges: around the picture's edges and the
    corners of pixels. Logged: the pixels of each, counted from the one it's in."""
    at = []
    for i in range(64):
        fx, fy = {"x": (i % 32 / 16, .5), "y": (.5, i % 32 / 16)}.get(case, (t.rng.uniform(0, 2), t.rng.uniform(0, 2)))
        at.append((i % 8 * 8 + 3 + fx, i // 8 * 8 + 3 + fy))
    if case == "edges":
        steps = (-1.0, -.51, -.5, -1 / 16, 0.0, 1 / 16, .49, .5)
        at = [(s, 4.5 + 6 * i) for i, s in enumerate(steps)] + [(64 + s, 4.5 + 6 * i) for i, s in enumerate(steps)] \
            + [(8.5 + 6 * i, s) for i, s in enumerate(steps)] + [(8.5 + 6 * i, 64 + s) for i, s in enumerate(steps)]
    drawn = things(t, [[p] for p in at], POINTS, setups(2 if case == "2bit" else 4, rounded=case == "round"))
    rows, seen = [], {}
    for (x, y), got in zip(at, drawn):
        rel = sorted([px - int(x // 1), py - int(y // 1)] for px, py in got)
        rows.append([x, y, rel])
        seen[str(rel)] = seen.get(str(rel), 0) + 1
    t.result("pixels, from the point's own", seen)
    t.result("points", rows)
    t.check("more than a pixel away", 0, sum(max(map(abs, r)) > 1 for _, _, rel in rows for r in rel))
    if case != "edges":
        t.result("points not drawn", sum(not rel for _, _, rel in rows))


@test(requires=RAGE128_GL, cases=[f"{m}-{side}-{w}" for m in ("lines", "points") for side in ("front", "back") for w in ("clockwise", "counter")], seed=1)
def r128_geom_face(t, case):
    """The case names the function given to one side, the side, and the winding on the screen; the other side is culled. Shown triangles are drawn a second
    time as lines or points, in the triangle's order, to compare. Only a counter-clockwise front counts as front (rage128_3d_tri.py)."""
    how, side, winding = case.split("-")
    tris = [S.LEFT, S.RIGHT] if winding == "clockwise" else [[p[0], p[2], p[1]] for p in (S.LEFT, S.RIGHT)]
    fn = 1 if how == "points" else 2
    regs = setups(front=fn if side == "front" else 0, back=fn if side == "back" else 0)
    faces = things(t, tris, S.LIST, regs)
    t.result("drawn", [len(f) for f in faces])
    t.check("shown", (side == "front") == (winding == "counter"), all(faces))
    if any(faces):
        parts = [[p] for tri in tris for p in tri] if how == "points" else [[tri[i], tri[(i + 1) % 3]] for tri in tris for i in range(3)]
        alone = things(t, parts, POINTS if how == "points" else LINES, setups())
        both = [set().union(*alone[3 * i:3 * i + 3]) for i in range(2)]
        t.result("against the parts alone", [{"only here": sorted(map(list, f - b)), "only alone": sorted(map(list, b - f))} for f, b in zip(faces, both)])


# ------------------------------------------------------------ triangles

def toward_zero(bits):
    return lambda v: (1 if v >= 0 else -1) * int(abs(v) * (1 << bits) // 1) * (ONE >> bits)


S.SNAPS.update({"4 bits, to zero": toward_zero(4), "2 bits, to zero": toward_zero(2)})
COVER = ["negative", "negative-2bit", "any-2bit", "round", "round-2bit", "far", "edges", "edges-2bit", "offset", "offset-negative"]


@test(requires=RAGE128_GL, cases=[f"{k}/{i}" for k in COVER for i in range(4)], seed=1)
def r128_geom_cover(t, case):
    """One triangle; "roundings" that give exactly its pixels, sampled at their centres, with an edge's own centres on the top and left only. The
    triangles are chosen so that the roundings differ. negative: some vertices left of and above the picture. far: up to 1500 pixels away. edges: corners on
    pixel centres. offset: WINDOW_XY_OFFSET, X in bits 31:16 and Y in 15:0, in sixteenths; the pixels are compared with the triangle moved by both."""
    kind = case.split("/")[0]
    sub, rounded = 2 if kind.endswith("2bit") else 4, kind.startswith("round")
    move = (0, 0) if not kind.startswith("offset") else (t.rng.randrange(1, 20), t.rng.randrange(1, 20)) if kind == "offset" else (-t.rng.randrange(1, 20), -t.rng.randrange(1, 20))
    names = [n for n in S.SNAPS if n != "none"]
    for _ in range(5000):
        lo, hi = {"negative": (-25, 60), "far": (-1500, 1500)}.get(kind.split("-")[0], (1, 62))
        tri = [(t.rng.uniform(lo, hi), t.rng.uniform(lo, hi)) for _ in range(3)]
        if kind.startswith("edges"):
            tri = [(int(x) + .5, int(y) + .5) for x, y in tri]
        tri = [(x - move[0], y - move[1]) for x, y in tri] if kind.startswith("offset") else tri
        moved = [(x + move[0], y + move[1]) for x, y in tri]
        want = {n: S.pixels(S.spans([[S.SNAPS[n](v) / ONE + m for v, m in zip(p, move)] for p in tri], snap="none")) for n in names}     # cut, then moved
        few = 150 < len(want["4 bits, down"]) < 3500
        if few and (kind.startswith(("edges", "offset", "far")) or sum(want[a] != want[b] for i, a in enumerate(names) for b in names[:i] if a[0] == b[0]) == (
                6 if kind.startswith("negative") and min(v for p in tri for v in p) < 0 else 4 if not kind.startswith("negative") else 99)):
            break
    else:
        raise RuntimeError("no such triangle found")
    regs = setups(sub, rounded=rounded, shade=S.SOLID)
    packets = S.state(S.SOLID, 0xFF123456, **regs) + [C.type0(S.WINDOW_XY_OFFSET, [(move[0] * 16 & 0xFFFF) << 16 | move[1] * 16 & 0xFFFF])]     # after SETUP_CNTL
    got = P.run(t, packets + [S.draw(0, S.positions(tri))])
    t.save("after", got.after)
    t.check("in step", True, got.in_step and not got.stuck)
    drawn = set(S.drawn_pixels(got))
    t.result("roundings", [n for n in names if want[n] == drawn], wrong={n: len(want[n] ^ drawn) for n in names}, triangle=[list(p) for p in tri], pixels=len(drawn), moved=list(move))


@test(requires=RAGE128_GL, cases=[3, 4, 5, 6, 7, 9], seed=1)
def r128_geom_type2(t, case):
    """n vertices as primitive 7, each colour its own, flat shaded by the last vertex. Logged: the triples of vertices whose triangle has pixels of the third one's
    colour throughout."""
    at = [(4.3, 5.2), (28.6, 8.4), (7.1, 30.7), (58.4, 6.9), (33.2, 33.8), (60.1, 29.3), (5.7, 59.6), (25.8, 41.2), (47.3, 60.1)][:case]
    vs = [S.vertex(S.ARGB, x, y, argb=tag(i)) for i, (x, y) in enumerate(at)]
    got = P.run(t, S.state(S.FLAT, **setups()) + [S.draw(S.ARGB, vs, TYPE2)])
    t.save("after", got.after)
    if case % 3 == 0:                   # the others leave the CCE waiting for more
        t.check("in step", True, got.in_step and not got.stuck)
    drawn = {p: untag(c) for p, c in S.drawn_pixels(got).items()}
    found = []
    for i in range(case):
        for j in range(i):
            for k in range(case):
                if k not in (i, j):
                    inside = S.inner([at[i], at[j], at[k]])
                    if len(inside) > 20 and all(drawn.get(p) == k for p in inside):
                        found.append([j, i, k])
    t.result("triangles", found, pixels=len(drawn), colours=sorted({str(v) for v in drawn.values()}))


# ------------------------------------------------------------ stipple

FULL = [(0, 0), (0, SIZE), (SIZE, 0), (SIZE, 0), (0, SIZE), (SIZE, SIZE)]
BRUSH_DATA0, BRUSH_Y_X = R.BRUSH_DATA0, R.BRUSH_Y_X
ORIGINS = {"none": 0, "4:0": 5, "12:8": 3 << 8, "20:16": 7 << 16, "28:24": 11 << 24, "all": 9 | 6 << 8 | 13 << 16 | 21 << 24}
BIT_ORDERS = {"bit x": lambda x: x, "bit 31 - x": lambda x: 31 - x, "bytes first to last, each from bit 7": lambda x: x ^ 7, "bytes last to first, each from bit 0": lambda x: x ^ 24}


def brush_state(brush, data, origin=0, lsb=False, shade=S.SOLID):
    """The context with a brush in DP_GUI_MASTER_CNTL_C and a raster operation that draws just the pattern, and the brush's registers."""
    gmc = S.GMC_3D & ~0xFF00F0 | 0xF0 << 16 | brush << 4 | (R.GMC_BYTE_PIX_ORDER if lsb else 0)
    regs = setups(shade=shade)
    return S.state(shade, 0xFF123456, DP_GUI_MASTER_CNTL_C=gmc, **regs) + [C.type0(R.DP_BRUSH_BKGD_CLR, [0xFF808000, 0xFF00C0C0]), C.type0(BRUSH_DATA0, data), C.type0(BRUSH_Y_X, [origin])]


def stipple_shifts(rows, drawn):
    """[(order, x shift, y shift, rows upside down)] with which the rows say exactly what's drawn."""
    found = []
    for name, order in BIT_ORDERS.items():
        for down in (False, True):
            for sy in range(32):
                for sx in range(32):
                    if all((rows[(31 - y if down else y) + sy & 31] >> order(x + sx & 31) & 1) == ((x, y) in drawn) for y in range(SIZE) for x in range(SIZE)):
                        found.append([name, sx, sy, "last row first" if down else "first row first"])
    return found


@test(requires=RAGE128_GL, cases=[f"{o}/{b}" for o in ORIGINS for b in ("msb", "lsb")], seed=1)
def r128_geom_stipple(t, case):
    """Brush type 9 with random rows under a rectangle as large as the picture. The case names the field of BRUSH_Y_X that isn't 0, and GMC_BYTE_PIX_ORDER.
    "pattern": bit order, and what is added to X and to Y before looking up a pixel."""
    where, order = case.split("/")
    rows = [t.rng.getrandbits(32) for _ in range(32)]
    got = P.run(t, brush_state(R.BRUSH_32X32_MONO_FG_LA, rows, ORIGINS[where], order == "lsb") + [S.draw(0, S.positions(FULL))])
    t.save("after", got.after)
    t.check("in step", True, got.in_step and not got.stuck)
    drawn = S.drawn_pixels(got)
    t.result("pattern", stipple_shifts(rows, set(drawn)), pixels=len(drawn), rows=rows, origin=ORIGINS[where], colours=sorted({f"{c:08x}" for c in drawn.values()})[:4])


@test(requires=RAGE128_GL, cases=[f"triangles-{b}" for b in range(16)] + [f"{p}-{b}" for p in ("lines", "points") for b in (1, 7, 9)], seed=1)
def r128_geom_brush(t, case):
    """Brush type n with random data in all 64 registers, drawn instead of the triangle's colour. triangles: the smallest step across and down after which the pattern repeats.
    lines: level, upright and at 45 degrees, for each pixel whether it's drawn; points: a row of 32."""
    kind, brush = case.split("-")
    data = [t.rng.getrandbits(32) for _ in range(64)]
    if kind == "triangles":
        packets = [S.draw(0, S.positions(FULL))]
    elif kind == "lines":
        packets = [S.draw(0, S.positions([(0, 10.5), (64, 10.5), (20.5, 12), (20.5, 64), (22, 12), (62, 52)]), LINES)]
    else:
        packets = [S.draw(0, S.positions([(8 + i + .5, y + .5) for y in (20, 21) for i in range(32)]), POINTS)]
    got = P.run(t, brush_state(int(brush), data) + packets)
    t.save("after", got.after)
    t.check("in step", True, got.in_step and not got.stuck)
    drawn = S.drawn_pixels(got)
    t.result("drawn", len(drawn), data=data, colours=sorted({f"{c:08x}" for c in drawn.values()})[:4])
    here = [[(x, y) in drawn for x in range(SIZE)] for y in range(SIZE)]
    if kind == "triangles":
        t.result("repeats after", {"across": next(n for n in (1, 2, 4, 8, 16, 32, 64) if all(r[x] == r[x - n] for r in here for x in range(n, SIZE))),
                                   "down": next(n for n in (1, 2, 4, 8, 16, 32, 64) if all(here[y] == here[y - n] for y in range(n, SIZE)))})
        return
    show = lambda cells_: "".join(".#"[here[y][x]] for x, y in cells_)      # noqa: E731
    if kind == "lines":
        t.result("pixels", {"level": show([(x, 10) for x in range(64)]), "upright": show([(20, y) for y in range(12, 64)]), "slanted": show([(22 + i, 12 + i) for i in range(40)])})
    else:
        t.result("pixels", {f"row {y}": show([(8 + i, y) for i in range(32)]) for y in (20, 21)})


STIPPLE_GMC = S.GMC_3D & ~0xF0 | R.BRUSH_32X32_MONO_FG_LA << 4
ROPS = {"rop-s": 0xCC, "rop-p": 0xF0, "rop-ps": 0xC0, "rop-pxs": 0x3C, "rop-pd": 0xA0}
WAYS = ["as-before", "data-first", "gmc-again", "2d-gmc", "datatype", "sources-foreground", "every-default", "no-trap-bits", "gouraud", "textured", "z-on",
        "rop-p", "rop-ps", "rop-pxs", "rop-pd", "opaque-p", "opaque-ps", "solid-p", "solid-pxs"]


@test(requires=RAGE128_GL, cases=WAYS, seed=1)
def r128_geom_unstipple(t, case):
    """The 32x32 stipple in Mesa's way and others, on a rectangle as large as the picture. data-first: the brush before the context; gmc-again:
    DP_GUI_MASTER_CNTL_C once more at the end; 2d-gmc, datatype: the 2D engine's own register with the brush type; sources-foreground: DP_SRC_SOURCE 7; every-default: GMC bits 0-3 clear;
    rop-x: the raster operation; opaque: type 8, with a background colour; solid: type 13, to see whether raster operations with a pattern do
    anything in 3D. Logged: the pattern, if there is one, the colours and what the 2D registers hold."""
    rows = [t.rng.getrandbits(32) for _ in range(32)]
    shade = S.GOURAUD if case == "gouraud" else S.SOLID
    gmc, regs, texture_ = STIPPLE_GMC, setups(shade=shade), None
    kind, _, rop = case.partition("-")
    if kind == "rop" or kind in ("opaque", "solid"):
        gmc = gmc & ~0xFF0000 | ROPS["rop-" + rop] << 16
    if kind in ("opaque", "solid"):
        gmc = gmc & ~0xF0 | {"opaque": R.BRUSH_32X32_MONO_FG_BG, "solid": R.BRUSH_SOLID_COLOR}[kind] << 4
    if kind == "sources":
        gmc |= 7 << 24
    if case == "every-default":
        gmc &= ~0xF
    if case == "no-trap-bits":
        regs["PM4_VC_FPU_SETUP"] &= ~(1 << 9)
    if case == "z-on":
        regs.update(TEX_CNTL_C=S.TEX_CNTL | 3, Z_OFFSET_C=0x80000)
    if case == "textured":
        texture_ = S.texture(S.SOURCE, size=3)
    brush = [C.type0(R.DP_BRUSH_BKGD_CLR, [0xFF808000, 0xFF00C0C0]), C.type0(BRUSH_DATA0, rows), C.type0(BRUSH_Y_X, [0])]
    context = S.state(shade, 0xFF123456, texture_, DP_GUI_MASTER_CNTL_C=gmc, **regs)
    packets = brush + context if case == "data-first" else context + brush
    if case in ("gmc-again", "2d-gmc"):
        packets += [C.type0(S.DP_GUI_MASTER_CNTL_C if case == "gmc-again" else R.DP_GUI_MASTER_CNTL, [gmc])]
    if case == "every-default":         # which moved the picture to the default surface: the same one, but for its scissor
        packets += [C.type0(S.DST_PITCH_OFFSET_C, [P.pitch_offset(0, SIZE)]), C.type0(S.SC_TOP_LEFT_C, [0, P.pair(P.EDGE, P.EDGE)])]
    if case == "datatype":
        packets += [C.type0(R.DP_DATATYPE, [R.dp_datatype(6, R.BRUSH_32X32_MONO_FG_LA)])]
    packets += [C.type0(S.MISC_3D, [S.MISC])]                   # a GMC without its 3D bit turns SCALE_3D_FN off
    fmt = S.BGR | S.ST
    corners = [S.vertex(fmt, x, y, bgr=(.2, .5, .8), st=(.1, .1)) for x, y in FULL]
    got = P.run(t, packets + [S.draw(fmt, corners)], sources=[(S.SOURCE, b"\x60" * 256)], regs=[R.DP_DATATYPE, R.DP_MIX, R.DP_CNTL, S.MISC_3D])
    t.save("after", got.after)
    t.check("in step", True, got.in_step and not got.stuck)
    drawn = S.drawn_pixels(got)
    counts = {}
    for c in drawn.values():
        counts[f"{c:08x}"] = counts.get(f"{c:08x}", 0) + 1
    main = max(counts, key=counts.get) if counts else ""
    here = {p for p, c in drawn.items() if f"{c:08x}" == main}
    t.result("pattern", stipple_shifts(rows, here) if len(here) < SIZE * SIZE else "none", pixels=len(drawn), rows=rows,
             colours=dict(sorted(counts.items(), key=lambda kv: -kv[1])[:4]))
