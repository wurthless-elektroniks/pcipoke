"""Rage 128 GL 3D, first triangles: does the card draw what a 3D_RNDR_GEN_PRIM (0x25) packet
asks for, with the vertices inline, in PIO mode 7?

This is the groundwork for the other 3D suites: how a triangle is asked for, not how exactly
its pixels come out. Checked is what drivers rely on, within a pixel and a few colour levels.
Finer results are logged.

  r128_tri_first    solid, flat and Gouraud triangles in one colour; two packets in a row
  r128_tri_cover    random triangles, logging which sample points and vertex roundings give
                    exactly the pixels drawn ("sample points")
  r128_tri_face     PM4_VC_FPU_SETUP's front direction and culling
  r128_tri_flat     which vertex flat shading takes, by PM4_VC_FPU_SETUP and by SETUP_CNTL
  r128_tri_colour   how a float colour becomes 8 bits, 64 colours a case
  r128_tri_gouraud  colour ramps against the plane through the vertices
  r128_tri_tex      a texture whose texels say where they are: mapping, RHW, perspective
  r128_tri_slot     which TEX_n_OFFSET a texture without mipmaps comes from
  r128_tri_format   the vertex formats drivers send, plus the packed colours: two triangles, so
                    that a wrong vertex size moves the second one
  r128_tri_prim     strips and fans, and the vertex that gives each triangle its flat colour
  r128_tri_state    how a context has to be loaded: what is lost while SCALE_3D_FN is 0, and
                    the registers that share fields
  r128_3d_regs      each 3D register by direct writes: the bits that read back, whether it is
                    locked while SCALE_3D_FN is 0, and which other registers it changes
  r128_tri_mode     the other PIO modes. Last: ATI's guide has vertex buffers (0x23) in modes 5, 7
                    and 15 only, so the others might have got stuck

Register fields are named as in X.Org's r128_reg.h. The state is the one Mesa's r128 driver
starts from (r128DDInitState), without Z, blending and dithering.

Run 20261227-130040 passed all of it. What it says:

  - Positions are cut to 1/16 pixel and pixels sampled at their centre. That gives every pixel of r128_tri_cover;
    no pixel centre there is exactly on an edge, so the rule for that is still open.
  - A float colour is multiplied by 256, cut to a whole number and clamped. Interpolated colours are the plane at
    the pixel's centre, cut.
  - Solid shading takes SOLID_COLOR. The vertex walker writes SETUP_CNTL's colour function itself, so what a
    driver puts there does nothing.
  - SETUP_CNTL_PM4 writes bits 21:14, 8:7 and 5:3 of SETUP_CNTL. An earlier run cleared it after setting SETUP_CNTL, so
    the sub-pixel bits of SETUP_CNTL (2) and PM4_VC_FPU_SETUP (4) disagreed, and triangles came out at four times
    their position.
  - SCALE_3D_CNTL and MISC_3D_STATE_CNTL_REG share their fields: SCALE_3D_FN, replicate, alpha combine, table fog,
    blending and the alpha test.
  - Only SOLID_COLOR and WINDOW_XY_OFFSET are locked while SCALE_3D_FN is 0.
  - Flat shading's first vertex is Direct3D's: v[i] in a strip, v[i + 1] in a fan (r128_tri_prim). 86Box takes others.
  - Culling, the texture slot without mipmaps, perspective and all the vertex formats are as 86Box has them, and inline vertices work in every PIO mode.

Surfaces are 64x64 pixels of random ARGB8888 at offset 0; a pixel that changed was drawn. The
packets go through rage128_cce_2d.py's run(), so the same rules apply: "in step" says whether the
packets took the dwords they were sent, and the microcode is the one rage128_cce_pio.py describes.
The first test reboots the rig.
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
R = C.R
P = C.models_from("rage128_cce_2d")
REGISTER_NAMES = R.REGISTER_NAMES       # for tools/compare.py
RAGE128_GL = C.RAGE128_GL
SIZE, SOURCE = P.SIZE, P.SOURCE

PM4_VC_FPU_SETUP = 0x071C
SCALE_3D_CNTL = R.SCALE_3D_CNTL
COMPOSITE_SHADOW_ID = 0x1A0C            # counts 3D primitives, says the manual
SETUP_CNTL = 0x1BC4
SOLID_COLOR = 0x1BC8
WINDOW_XY_OFFSET = 0x1BCC
SETUP_CNTL_PM4 = 0x1BD4
DST_PITCH_OFFSET_C = 0x1C80
DP_GUI_MASTER_CNTL_C = 0x1C84
SC_TOP_LEFT_C = 0x1C88
SC_BOTTOM_RIGHT_C = 0x1C8C
Z_OFFSET_C = 0x1C90
Z_PITCH_C = 0x1C94
Z_STEN_CNTL_C = 0x1C98
TEX_CNTL_C = 0x1C9C
MISC_3D = P.MISC_3D_STATE_CNTL_REG
TEXTURE_CLR_CMP_CLR_C = 0x1CA4
TEXTURE_CLR_CMP_MSK_C = 0x1CA8
FOG_COLOR_C = 0x1CAC
PRIM_TEX_CNTL_C = 0x1CB0
PRIM_TEXTURE_COMBINE_CNTL_C = 0x1CB4
TEX_SIZE_PITCH_C = 0x1CB8
PRIM_TEX_0_OFFSET_C = 0x1CBC            # eleven of them
SEC_TEX_CNTL_C = 0x1D00
SEC_TEX_COMBINE_CNTL_C = 0x1D04
SEC_TEX_0_OFFSET_C = 0x1D08
CONSTANT_COLOR_C = 0x1D34
PRIM_TEXTURE_BORDER_COLOR_C = 0x1D38
SEC_TEXTURE_BORDER_COLOR_C = 0x1D3C
STEN_REF_MASK_C = 0x1D40
PLANE_3D_MASK_C = 0x1D44
NAMED = ("PM4_VC_FPU_SETUP", "SCALE_3D_CNTL", "COMPOSITE_SHADOW_ID", "SETUP_CNTL", "SOLID_COLOR", "WINDOW_XY_OFFSET",
         "SETUP_CNTL_PM4", "DST_PITCH_OFFSET_C", "DP_GUI_MASTER_CNTL_C", "SC_TOP_LEFT_C", "SC_BOTTOM_RIGHT_C",
         "Z_OFFSET_C", "Z_PITCH_C", "Z_STEN_CNTL_C", "TEX_CNTL_C", "TEXTURE_CLR_CMP_CLR_C", "TEXTURE_CLR_CMP_MSK_C",
         "FOG_COLOR_C", "PRIM_TEX_CNTL_C", "PRIM_TEXTURE_COMBINE_CNTL_C", "TEX_SIZE_PITCH_C", "SEC_TEX_CNTL_C",
         "SEC_TEX_COMBINE_CNTL_C", "CONSTANT_COLOR_C", "PRIM_TEXTURE_BORDER_COLOR_C", "SEC_TEXTURE_BORDER_COLOR_C",
         "STEN_REF_MASK_C", "PLANE_3D_MASK_C")
R.NAMES.update({globals()[n]: n for n in NAMED})
R.NAMES.update({PRIM_TEX_0_OFFSET_C + 4 * i: f"PRIM_TEX_{i}_OFFSET_C" for i in range(11)})
R.NAMES.update({SEC_TEX_0_OFFSET_C + 4 * i: f"SEC_TEX_{i}_OFFSET_C" for i in range(11)})
R.NAMES[MISC_3D] = "MISC_3D_STATE_CNTL_REG"
P.R.NAMES.update(R.NAMES)               # it has its own copy

FN_MISC, FN_SCALE = 2 << 8, 2 << 6      # SCALE_3D_FN = texture and shade, in MISC_3D and in SCALE_3D_CNTL
GMC_3D_FCN_EN = 1 << 27
GMC_3D = R.gmc(6, rop=R.ROP_SRCCOPY,
               flags=R.GMC_DEFAULT_FLAGS | R.GMC_DST_PITCH_OFFSET_CNTL | R.GMC_DST_CLIPPING | GMC_3D_FCN_EN)
MISC = FN_MISC | 1 << 10 | 1 << 16 | 7 << 24                    # replicate, blend ONE/ZERO, alpha test always
SCALE = 1 << 31 | 1 << 30 | 7 << 24 | 1 << 16 | 1 << 8 | FN_SCALE | 1 << 3 | 1 << 1
TEX_CNTL = 0x3F << 24 | 1 << 23                                 # Mesa's LOD bias, texture cache flush
TEXMAP_ENABLE, FOG_ENABLE, SPEC_LIGHT_ENABLE = 1 << 4, 1 << 7, 1 << 11
SOLID, FLAT, GOURAUD = 0, 1, 2                                  # PM4_VC_FPU_SETUP 6:5
FLAT_OGL = 1 << 14                                              # flat shading takes the last vertex
SETUP = 1 << 19 | 1 << 18 | 3 << 16 | 1 << 14                   # 4 sub-pixel bits, line ends; colour function in 5:3
ST_DIRECT = 1 << 9
TEXEL_ONLY = 1 | 4 << 4 | 4 << 10 | 1 << 14 | 6 << 18 | 2 << 25  # both combiners copy the texel
PERSPECTIVE_DIS = 1 << 14

RHW, BGR, A, ARGB, SPEC_BGR, SPEC_F, SPEC_FRGB, ST, ST2, RHW2 = (1 << i for i in range(10))     # the vertex format
FLOATS = ((RHW, "rhw", 1), (BGR, "bgr", 3), (A, "a", 1), (ARGB, "argb", 0), (SPEC_BGR, "spec_bgr", 3), (SPEC_F, "spec_f", 1),
          (SPEC_FRGB, "spec_frgb", 0), (ST, "st", 2), (ST2, "st2", 2), (RHW2, "rhw2", 1))
LIST, FAN, STRIP = 4, 5, 6


def setup(t):
    """Nothing: every case starts from stop()."""


# ------------------------------------------------------------ packets

def fpu(shade=GOURAUD, back=3, front=3, ccw=1, ogl=True):
    """PM4_VC_FPU_SETUP: a face function of 0 culls and 3 draws; 4 sub-pixel bits, 3D mode, truncate."""
    return (FLAT_OGL if ogl else 0) | 1 << 9 | 1 << 8 | 1 << 7 | shade << 5 | front << 3 | back << 1 | ccw


def state(shade=GOURAUD, constant=0, texture=None, **regs):
    """Type 0 packets for the whole context. texture: writes for the unit, see texture(). regs: other values, by register name.
    The order matters at both ends. SCALE_3D_FN goes on first: SOLID_COLOR and WINDOW_XY_OFFSET can't be written without it.
    SETUP_CNTL goes last: SETUP_CNTL_PM4 is another way to write it."""
    v = {
        DST_PITCH_OFFSET_C: P.pitch_offset(0, SIZE), DP_GUI_MASTER_CNTL_C: GMC_3D,
        SC_TOP_LEFT_C: 0, SC_BOTTOM_RIGHT_C: P.pair(P.EDGE, P.EDGE),
        Z_OFFSET_C: 0x80000, Z_PITCH_C: SIZE // 8, Z_STEN_CNTL_C: 7 << 12 | 7 << 4,
        TEX_CNTL_C: TEX_CNTL | (TEXMAP_ENABLE if texture else 0), MISC_3D: MISC,
        TEXTURE_CLR_CMP_CLR_C: 0, TEXTURE_CLR_CMP_MSK_C: 0xFFFFFFFF, FOG_COLOR_C: 0,
        SEC_TEX_CNTL_C: 0, SEC_TEX_COMBINE_CNTL_C: 0, CONSTANT_COLOR_C: constant, SOLID_COLOR: constant, PRIM_TEXTURE_BORDER_COLOR_C: 0,
        STEN_REF_MASK_C: 0xFFFF0000, PLANE_3D_MASK_C: 0xFFFFFFFF,
        WINDOW_XY_OFFSET: 0, SETUP_CNTL_PM4: 0, PM4_VC_FPU_SETUP: fpu(shade),
    }
    v.update(texture or {})
    v.update({globals()[name]: value for name, value in regs.items()})
    first = [(DP_GUI_MASTER_CNTL_C, v[DP_GUI_MASTER_CNTL_C]), (MISC_3D, v[MISC_3D]), (SCALE_3D_CNTL, regs.get("SCALE_3D_CNTL", SCALE))]
    return writes(first + sorted((r, x) for r, x in v.items() if r != SETUP_CNTL) + [(SETUP_CNTL, v.get(SETUP_CNTL, SETUP | 4 << 3))])


def writes(pairs):
    """Type 0 packets, neighbouring registers in one."""
    out, regs = [], []
    for reg, value in pairs:
        if regs and reg == regs[0] + 4 * len(regs[1:]):
            regs.append(value)
        else:
            if regs:
                out.append(C.type0(regs[0], regs[1:]))
            regs = [reg, value]
    return out + [C.type0(regs[0], regs[1:])]


def bits(value):
    return struct.unpack("<I", struct.pack("<f", value))[0]


def vertex(fmt, x, y, z=0.5, **fields):
    """One vertex: X, Y, Z, then the format's fields in bit order. Colours are (r, g, b) from 0 to 1."""
    out = [bits(x), bits(y), bits(z)]
    for bit, name, n in FLOATS:
        if fmt & bit:
            value = fields[name]
            if name in ("bgr", "spec_bgr"):
                value = value[::-1]
            out += [value] if not n else [bits(value)] if n == 1 else [bits(f) for f in value]
    return out


def draw(fmt, vertices, prim=LIST):
    """3D_RNDR_GEN_PRIM; vertices are what vertex() returns."""
    return C.type3(0x25, [fmt, len(vertices) << 16 | 3 << 4 | prim] + [d for v in vertices for d in v])


def argb(r, g, b, a=255):
    return a << 24 | r << 16 | g << 8 | b


def rgb(c):
    return c >> 16 & 255, c >> 8 & 255, c & 255


def unit(c):
    """ARGB8888 as floats (r, g, b)."""
    return tuple(v / 255 for v in rgb(c))


# ------------------------------------------------------------ coverage

ONE = 256                               # coordinates in 1/256 pixel
SNAPS = {"4 bits, down": lambda v: int(v * 16 // 1) * 16, "4 bits, nearest": lambda v: int((v * 16 + .5) // 1) * 16,
         "2 bits, down": lambda v: int(v * 4 // 1) * 64, "2 bits, nearest": lambda v: int((v * 4 + .5) // 1) * 64,
         "none": lambda v: round(v * 256)}


def spans(tri, ox=.5, oy=.5, snap="4 bits, down"):
    """{y: (first x, last x)} of the pixels whose sample point (x + ox, y + oy) is in the triangle; points on an edge
    count on the top and left ones only."""
    q, ox, oy = SNAPS[snap], int(ox * ONE), int(oy * ONE)
    a, b, c = [(q(x), q(y)) for x, y in tri]
    area = (b[0] - a[0]) * (c[1] - a[1]) - (b[1] - a[1]) * (c[0] - a[0])
    if not area:
        return {}
    if area < 0:
        b, c = c, b
    edges = []
    for (x0, y0), (x1, y1) in ((a, b), (b, c), (c, a)):
        dx, dy = x1 - x0, y1 - y0
        edges.append((dx, dy, x0, y0, 0 if dy < 0 or dy == 0 and dx > 0 else 1))
    out = {}
    for y in range(max(min(p[1] for p in (a, b, c)) // ONE - 1, 0), min(max(p[1] for p in (a, b, c)) // ONE + 1, P.EDGE) + 1):
        lo, hi = 0, P.EDGE
        for dx, dy, x0, y0, bias in edges:      # -dy * px + k >= 0
            k = dx * (y * ONE + oy - y0) + dy * x0 - bias - dy * ox
            if dy < 0:
                lo = max(lo, -(k // (-dy * ONE)))
            elif dy > 0:
                hi = min(hi, k // (dy * ONE))
            elif k < 0:
                hi = -1
        if lo <= hi:
            out[y] = (lo, hi)
    return out


def pixels(rows):
    return {(x, y) for y, (a, b) in rows.items() for x in range(a, b + 1)}


def inner(tri):
    """Pixels wholly inside."""
    corners = [pixels(spans(tri, ox, oy, "none")) for ox in (0, 1) for oy in (0, 1)]
    return set.intersection(*corners)


def outer(tri):
    """Every pixel that could be drawn, give or take one."""
    some = set().union(*(pixels(spans(tri, ox / 4, oy / 4, "none")) for ox in range(5) for oy in range(5)))
    return {(x + i, y + j) for x, y in some for i in (-1, 0, 1) for j in (-1, 0, 1)}


def drawn_pixels(got):
    """{(x, y): colour} of the pixels that changed."""
    after = R.Surface(got.after, got.before.pitch, got.before.bpp)
    return {(x, y): after.get(x, y) for y in range(SIZE) for x in range(SIZE) if after.get(x, y) != got.before.get(x, y)}


def check_place(t, got, tris):
    """The triangles are where they should be, to a pixel. Returns {(x, y): colour}. The picture is always kept."""
    t.save("before", bytes(got.before.data))
    t.save("after", got.after)
    drawn = drawn_pixels(got)
    must = set().union(*map(inner, tris)) if tris else set()
    may = set().union(*map(outer, tris)) if tris else set()
    t.check("in step", True, got.in_step and not got.stuck)
    t.check("pixels missing inside", 0, len(must - set(drawn)), inputs={"triangles": repr(tris)})
    t.check("pixels drawn outside", 0, len(set(drawn) - may), inputs={"triangles": repr(tris)})
    return drawn


def off(a, b):
    """The largest difference of a colour channel, alpha left out."""
    return max(abs(x - y) for x, y in zip(rgb(a), rgb(b)))


def check_colour(t, what, drawn, tri, expected, tol=0):
    """One colour inside the triangle. Logs what's there."""
    seen = {}
    for p in inner(tri):
        if p in drawn:
            seen[drawn[p]] = seen.get(drawn[p], 0) + 1
    top = sorted(seen.items(), key=lambda kv: -kv[1])[:4]
    t.result(what, [{"colour": f"{c:08x}", "pixels": n} for c, n in top], colours=len(seen),
             expected=None if expected is None else f"{expected:08x}")
    if expected is not None:
        t.check(what, True, bool(seen) and max(off(c, expected) for c in seen) <= tol,
                inputs={"expected": f"{expected:08x}", "seen": [f"{c:08x}" for c, _ in top]})


BIG = [(8.3, 5.2), (55.6, 20.4), (20.1, 58.7)]                  # clockwise on the screen
LEFT = [(4.3, 6.2), (28.6, 9.4), (9.1, 52.7)]
RIGHT = [(34.3, 8.2), (59.6, 12.4), (40.1, 57.7)]


def positions(tri, fmt=0, **fields):
    """The triangle's vertices with the same fields in each."""
    return [vertex(fmt, x, y, **fields) for x, y in tri]


# ------------------------------------------------------------ shading

@test(requires=RAGE128_GL, reboot="test", cases=["solid", "flat-packed", "flat-floats", "gouraud-floats", "two-packets"], seed=1)
def r128_tri_first(t, case):
    """solid takes CONSTANT_COLOR_C or SOLID_COLOR (logged), the others the vertices' colour. Logs what COMPOSITE_SHADOW_ID and
    SETUP_CNTL hold afterwards: the second is changed by drawing."""
    colour, other, third = argb(200, 100, 50), argb(40, 220, 130), argb(90, 30, 240)
    flat = lambda tri, c: draw(BGR | A, positions(tri, BGR | A, bgr=unit(c), a=1.0))  # noqa: E731
    packets = {
        "solid": lambda: state(SOLID, colour, SOLID_COLOR=third) + [draw(BGR, positions(BIG, BGR, bgr=unit(other)))],
        "flat-packed": lambda: state(FLAT) + [draw(ARGB, positions(BIG, ARGB, argb=colour))],
        "flat-floats": lambda: state(FLAT) + [flat(BIG, colour)],
        "gouraud-floats": lambda: state() + [flat(BIG, colour)],
        "two-packets": lambda: state(FLAT) + [flat(LEFT, colour), flat(RIGHT, other)],
    }[case]()
    tris = [LEFT, RIGHT] if case == "two-packets" else [BIG]
    got = P.run(t, packets, regs=[COMPOSITE_SHADOW_ID, SETUP_CNTL])
    drawn = check_place(t, got, tris)
    if case == "solid" and any(off(drawn[p], third) <= 1 for p in inner(BIG) if p in drawn):
        colour = third
    if case == "solid":
        t.result("solid colour from", "SOLID_COLOR" if colour == third else "CONSTANT_COLOR_C")
    check_colour(t, "colour", drawn, tris[0], colour, tol=1)
    if len(tris) > 1:
        check_colour(t, "second colour", drawn, tris[1], other, tol=1)


@test(requires=RAGE128_GL, cases=range(16), seed=1)
def r128_tri_cover(t, case):
    """Logged: for each way to round the vertices, the sample points (x, y in sixteenths) that give exactly these pixels."""
    while True:
        tri = [(t.rng.uniform(1, 62), t.rng.uniform(1, 62)) for _ in range(3)]
        if len(inner(tri)) > 150:
            break
    got = P.run(t, state(SOLID, 0xFF123456) + [draw(0, positions(tri))])
    drawn = set(check_place(t, got, [tri]))
    fits = {name: [[ox, oy] for oy in range(17) for ox in range(17) if pixels(spans(tri, ox / 16, oy / 16, name)) == drawn]
            for name in SNAPS}
    t.result("sample points", fits, triangle=[list(p) for p in tri],
             centre_misses=len(pixels(spans(tri)) ^ drawn))


@test(requires=RAGE128_GL, cases=[f"{w}-{f}-{c}" for w in ("clockwise", "counter") for f in ("cw", "ccw") for c in ("front", "back")])
def r128_tri_face(t, case):
    """The case names the winding on the screen, the front direction set and the side that is culled. Mesa and 86Box mean the
    winding as OpenGL does, with Y up; positions are Y down, but a triangle looks the same either way."""
    winding, front, cull = case.split("-")
    tri = BIG if winding == "clockwise" else [BIG[0], BIG[2], BIG[1]]
    is_front = (winding == "clockwise") == (front == "cw")
    shown = is_front != (cull == "front")
    setup_ = fpu(SOLID, back=0 if cull == "back" else 3, front=0 if cull == "front" else 3, ccw=front == "ccw")
    got = P.run(t, state(SOLID, 0xFF00FF80, PM4_VC_FPU_SETUP=setup_) + [draw(0, positions(tri))])
    drawn = check_place(t, got, [BIG] if shown else [])
    t.result("drawn", bool(drawn), front=is_front)


@test(requires=RAGE128_GL, cases=["first", "last", "setup-1", "setup-2", "setup-3", "setup-solid"])
def r128_tri_flat(t, case):
    """first, last: PM4_VC_FPU_SETUP flat, its bit 14 clear or set. setup-n: PM4_VC_FPU_SETUP Gouraud and SETUP_CNTL's colour
    function 1-3; setup-solid 0, said to use SOLID_COLOR. 86Box has the first two from ATI's guide and the last as no flattening."""
    colours = [argb(230, 20, 40), argb(30, 210, 60), argb(50, 70, 190)]
    vs = [vertex(BGR, x, y, bgr=unit(c)) for (x, y), c in zip(BIG, colours)]
    fn = {"setup-1": 1, "setup-2": 2, "setup-3": 3, "setup-solid": 0}.get(case, 4)
    regs = {"SETUP_CNTL": SETUP | fn << 3, "SOLID_COLOR": 0xFF808080}
    if fn == 4:
        regs["PM4_VC_FPU_SETUP"] = fpu(FLAT, ogl=case == "last")
    got = P.run(t, state(**regs) + [draw(BGR, vs)])
    drawn = check_place(t, got, [BIG])
    seen = [c for p, c in drawn.items() if p in inner(BIG)]
    one = bool(seen) and all(c == seen[0] for c in seen)
    names = ["vertex 1", "vertex 2", "vertex 3", "SOLID_COLOR"]
    took = next((n for n, c in zip(names, colours + [0x808080]) if one and off(seen[0], c) <= 1), "one other colour" if one else "a ramp")
    t.result("took", took, colour=f"{seen[0]:08x}" if one else None)
    if case in ("first", "last"):
        t.check("took", "vertex 1" if case == "first" else "vertex 3", took)


COLOUR_ROUNDINGS = {
    "x 255, down": lambda f: int(f * 255 // 1), "x 255, nearest": lambda f: int((f * 255 + .5) // 1),
    "x 256, down": lambda f: int(f * 256 // 1), "x 256, nearest": lambda f: int((f * 256 + .5) // 1),
    "x 255, up": lambda f: -int(-f * 255 // 1),
}


@test(requires=RAGE128_GL, cases=["codes", "halves", "256ths", "random", "range"], seed=1)
def r128_tri_colour(t, case):
    """64 flat triangles in four float channels each. "fits": the roundings that explain all of them, clamped to 0-255.
    Alpha is only logged: whether it reaches the surface isn't known."""
    values = {
        "codes": [k / 255 for k in range(256)],
        "halves": [(k + .5) / 255 for k in range(256)],
        "256ths": [k / 256 for k in range(256)],
        "random": [t.rng.random() for _ in range(256)],
        "range": [t.rng.uniform(-3, 4) for _ in range(224)] + [-1e-3, -1 / 512, 1 + 1e-3, 1 + 1 / 512, 255.0, 256.0, -255.0, 1e6] * 4,
    }[case]
    values = [struct.unpack("<f", struct.pack("<f", v))[0] for v in values]
    vs = []
    for i in range(64):
        x, y, (r, g, b, a) = i % 8 * 8, i // 8 * 8, values[4 * i:4 * i + 4]
        vs += positions([(x + .1, y + .1), (x + 7.7, y + .2), (x + .2, y + 7.7)], BGR | A, bgr=(r, g, b), a=a)
    got = P.run(t, state(FLAT) + [draw(BGR | A, vs[k:k + 24]) for k in range(0, len(vs), 24)])
    t.check("in step", True, got.in_step and not got.stuck)
    after = R.Surface(got.after, SIZE * 4, 4)
    seen = []
    for i in range(64):
        c = after.get(i % 8 * 8 + 2, i // 8 * 8 + 2)
        seen += [c >> 16 & 255, c >> 8 & 255, c & 255, c >> 24]
    clamp = lambda v: min(max(v, 0), 255)  # noqa: E731
    pairs = list(zip(values, seen))
    for what, part in (("colour", [p for i, p in enumerate(pairs) if i % 4 != 3]), ("alpha", pairs[3::4])):
        wrong = {name: sum(clamp(f(v)) != s for v, s in part) for name, f in COLOUR_ROUNDINGS.items()}
        t.result(f"{what} fits", [n for n, k in wrong.items() if not k], wrong=wrong)
        if what == "colour":
            t.check("colours, to one level", 0, sum(abs(clamp(round(v * 255)) - s) > 1 for v, s in part))
    t.result("values", [[v, s] for v, s in pairs])


def plane(tri, values):
    """The function (x, y) -> value through three points, positions rounded as SETUP_CNTL asks."""
    q = SNAPS["4 bits, down"]
    (ax, ay), (bx, by), (cx, cy) = [(q(x) / ONE, q(y) / ONE) for x, y in tri]
    a, b, c = values
    area = (bx - ax) * (cy - ay) - (by - ay) * (cx - ax)
    dx = ((b - a) * (cy - ay) - (c - a) * (by - ay)) / area
    dy = ((c - a) * (bx - ax) - (b - a) * (cx - ax)) / area
    return lambda x, y: a + dx * (x - ax) + dy * (y - ay)


@test(requires=RAGE128_GL, cases=["floats", "packed", "steep", "shallow"], seed=1)
def r128_tri_gouraud(t, case):
    """Logged for each channel: drawn minus the plane at the pixel's centre and at its corner (least, most, mean). Rounding down
    at the right point gives -1 to 0, rounding to nearest -0.5 to 0.5."""
    colours = {"steep": [argb(250, 5, 10, 240), argb(5, 250, 128, 20), argb(10, 8, 245, 130)],
               "shallow": [argb(100, 200, 50, 128), argb(103, 198, 57, 131), argb(98, 207, 51, 120)]}.get(
        case, [argb(220, 40, 90, 255), argb(60, 200, 120, 100), argb(30, 90, 230, 30)])
    if case == "packed":
        vs, fmt = [vertex(ARGB, x, y, argb=c) for (x, y), c in zip(BIG, colours)], ARGB
    else:
        vs, fmt = [vertex(BGR | A, x, y, bgr=unit(c), a=(c >> 24) / 255) for (x, y), c in zip(BIG, colours)], BGR | A
    got = P.run(t, state() + [draw(fmt, vs)])
    drawn = check_place(t, got, [BIG])
    inside, worst = inner(BIG), {}
    for name, at in (("centre", .5), ("corner", 0)):
        rows = {}
        for ch, shift in (("r", 16), ("g", 8), ("b", 0), ("a", 24)):
            f = plane(BIG, [c >> shift & 255 for c in colours])
            err = [(c >> shift & 255) - f(x + at, y + at) for (x, y), c in drawn.items() if (x, y) in inside]
            rows[ch] = [min(err), max(err), sum(err) / len(err)] if err else [999.0, 999.0, 999.0]
        worst[name] = max(max(-r[0], r[1]) for ch, r in rows.items() if ch != "a")
        t.result(f"error at the {name}", {ch: [round(v, 3) for v in r] for ch, r in rows.items()})
    t.check("within 2 levels of the plane", True, min(worst.values()) <= 2, inputs=worst)


# ------------------------------------------------------------ textures

def texture(offsets, size=6, least=None, cntl=0, datatype=6):
    """The primary unit's registers: size is log2 of a square texture's side, least that of its smallest level. Nearest texel, no
    mipmaps, wrapping. offsets: one for all eleven slots, or a list."""
    offsets = offsets if isinstance(offsets, list) else [offsets] * 11
    half = (size if least is None else least) << 12 | size << 8 | size << 4 | size
    out = {PRIM_TEX_CNTL_C: datatype << 16 | 1 << 7 | cntl, PRIM_TEXTURE_COMBINE_CNTL_C: TEXEL_ONLY, TEX_SIZE_PITCH_C: half << 16 | half}
    out.update({PRIM_TEX_0_OFFSET_C + 4 * i: v for i, v in enumerate(offsets)})
    return out


def locator():
    """64x64 ARGB8888: red is the column, green the row, blue a check on both."""
    return b"".join(struct.pack("<I", argb(u, v, u ^ v ^ 0x5A)) for v in range(64) for u in range(64))


def texel_error(colour, u, v):
    """How far the texel drawn is from texel (u, v), wrapping round; None for a colour that isn't a texel."""
    r, g, b = rgb(colour)
    if r > 63 or g > 63 or b != r ^ g ^ 0x5A:
        return None
    return max(abs((r - int(u // 1) + 32) % 64 - 32), abs((g - int(v // 1) + 32) % 64 - 32))


TEX_CASES = ["one-to-one", "no-rhw", "rhw-half", "wrap", "perspective", "premultiplied", "perspective-off", "disabled-combiner"]


@test(requires=RAGE128_GL, cases=TEX_CASES, seed=1)
def r128_tri_tex(t, case):
    """The first four give each pixel its own texel, with S and T a quarter of a texel off so that sampling at the centre or the
    corner makes no difference. perspective: RHW from 1 to 1/4. premultiplied: the same with S and T times RHW and TEXTURE_ST_DIRECT.
    perspective-off: PERSPECTIVE_DISABLE with the same vertices. Logged: the share of pixels within a texel, for each reading."""
    rhws = [1.0, .25, .5] if case.startswith("p") else [.5] * 3 if case == "rhw-half" else [1.0] * 3
    shift = 40 if case == "wrap" else 0
    fmt = ST if case == "no-rhw" else RHW | ST
    st = [((x + .25 + shift) / 64, (y + .25 + shift) / 64) for x, y in BIG]
    by = rhws if case == "premultiplied" else [1.0] * 3
    vs = [vertex(fmt, x, y, rhw=w, st=(s * m, q * m)) for (x, y), (s, q), w, m in zip(BIG, st, rhws, by)]
    tex = texture(SOURCE, cntl=PERSPECTIVE_DIS if case == "perspective-off" else 0)
    if case == "disabled-combiner":
        tex[PRIM_TEXTURE_COMBINE_CNTL_C] = 0
    regs = {"SETUP_CNTL": SETUP | 4 << 3 | ST_DIRECT} if case == "premultiplied" else {}
    got = P.run(t, state(texture=tex, **regs) + [draw(fmt, vs)], sources=[(SOURCE, locator())])
    drawn = check_place(t, got, [BIG])
    one = plane(BIG, rhws)
    over = [plane(BIG, [p[i] * w for p, w in zip(st, rhws)]) for i in (0, 1)]
    flat = [plane(BIG, [p[i] for p in st]) for i in (0, 1)]
    readings = {
        "perspective": lambda x, y: [f(x, y) / one(x, y) for f in over],
        "S and T as sent": lambda x, y: [f(x, y) for f in flat],
        "S and T times RHW, not divided": lambda x, y: [f(x, y) for f in over],
    }
    inside, share = inner(BIG), {}
    for name, f in readings.items():
        errors = []
        for (x, y), c in drawn.items():
            if (x, y) in inside:
                u, v = f(x + .5, y + .5)
                errors.append(texel_error(c, u * 64, v * 64))
        good = [sum(e is not None and e <= k for e in errors) / max(len(errors), 1) for k in (0, 1)]
        share[name] = good[1]
        t.result(name, {"exact": round(good[0], 4), "within one": round(good[1], 4), "not a texel": errors.count(None)})
    if case == "perspective-off":
        t.check("some reading fits", True, max(share.values()) > .99)
    else:
        t.check("texels", True, share["perspective"] > .99, inputs=share)


@test(requires=RAGE128_GL, cases=["single", "chain", "chain-256"])
def r128_tri_slot(t, case):
    """Eleven textures of one colour each, one a slot. single: 8x8 with 8x8 as its smallest level, so slot 0 in 86Box's reading; chain:
    down to 1x1, slot 3; chain-256: 256x256 down to 1x1, slot 8. MIP_MAP_DISABLE is set, and S and T stay in one texel's corner."""
    size, least, slot = {"single": (3, 3, 0), "chain": (3, 0, 3), "chain-256": (8, 0, 8)}[case]
    step = 0x4000
    colours = [argb(20 + 20 * i, 250 - 20 * i, 90) for i in range(11)]
    sources = [(SOURCE + step * i, struct.pack("<I", c) * 1024) for i, c in enumerate(colours)]
    near = .3 / (1 << size)
    tex = texture([SOURCE + step * i for i in range(11)], size, least)
    got = P.run(t, state(texture=tex) + [draw(ST, positions(BIG, ST, st=(near, near)))], sources=sources)
    drawn = check_place(t, got, [BIG])
    seen = {drawn[p] & 0xFFFFFF for p in inner(BIG) if p in drawn}
    slots = sorted(colours.index(c | 0xFF << 24) if c | 0xFF << 24 in colours else -1 for c in seen)
    t.result("slots", slots)
    t.check("slot", [slot], slots)


# ------------------------------------------------------------ vertex formats and primitives

FORMATS = [0x0, 0x2, 0x6, 0x26, 0x36, 0x8, 0x48, 0x85, 0x87, 0x95, 0x97, 0xA5, 0xB5, 0xC9, 0x16, 0x187, 0x385, 0x3B7]


@test(requires=RAGE128_GL, cases=FORMATS)
def r128_tri_format(t, case):
    """Every field at a value of its own: texel or diffuse, plus specular, then fogged. A format without any colour is only logged."""
    fmt = case
    diffuse, texel, specular, fog, f = argb(120, 60, 30), argb(25, 85, 145), argb(15, 45, 70), argb(16, 200, 90), 102 / 255
    fields = dict(rhw=.75, bgr=unit(diffuse), a=.5, argb=diffuse, spec_bgr=unit(specular), spec_f=f, spec_frgb=102 << 24 | specular & 0xFFFFFF,
                  st=(.4, .3), st2=(.9, .8), rhw2=.6)
    textured, spec, fogged = fmt & ST, fmt & (SPEC_BGR | SPEC_FRGB), fmt & (SPEC_F | SPEC_FRGB)
    regs = {"TEX_CNTL_C": TEX_CNTL | (TEXMAP_ENABLE if textured else 0) | (SPEC_LIGHT_ENABLE if spec else 0) | (FOG_ENABLE if fogged else 0),
            "FOG_COLOR_C": fog & 0xFFFFFF}
    got = P.run(t, state(texture=texture(SOURCE, size=3) if textured else None, **regs)
                + [draw(fmt, positions(LEFT, fmt, **fields) + positions(RIGHT, fmt, **fields))],
                sources=[(SOURCE, struct.pack("<I", texel) * 64)])
    base = texel if textured else diffuse if fmt & (BGR | ARGB) else None
    if base is not None:
        c = [min(v + s, 255) for v, s in zip(rgb(base), rgb(specular) if spec else (0, 0, 0))]
        if fogged:
            c = [round(v * f + w * (1 - f)) for v, w in zip(c, rgb(fog))]
        base = argb(*c)
    drawn = check_place(t, got, [LEFT, RIGHT])
    check_colour(t, "first", drawn, LEFT, base, tol=3)
    check_colour(t, "second", drawn, RIGHT, base, tol=3)


@test(requires=RAGE128_GL, cases=["strip-first", "strip-last", "fan-first", "fan-last", "strip-culled"])
def r128_tri_prim(t, case):
    """A strip or fan of three triangles, flat shaded by the first or last vertex, each vertex its own colour. strip-culled: with back
    faces culled, so that a strip that doesn't swap every other triangle's winding loses one."""
    fan, which = case.startswith("fan"), case.split("-")[1]
    at = [(6.2, 6.3), (30.3, 4.1), (57.4, 14.2), (59.1, 40.3), (32.6, 58.7)] if fan else \
        [(5.3, 6.2), (9.4, 57.1), (30.2, 7.3), (34.7, 55.4), (58.6, 9.1)]
    colours = [argb(220, 30, 30), argb(30, 220, 30), argb(30, 30, 220), argb(200, 200, 20), argb(20, 200, 200)]
    order = [(0, 1, 2), (0, 2, 3), (0, 3, 4)] if fan else [(0, 1, 2), (1, 2, 3), (2, 3, 4)]
    tris = [[at[i] for i in o] for o in order]
    culled = which == "culled"
    setup_ = fpu(FLAT, back=0 if culled else 3, ccw=1, ogl=which != "first")
    got = P.run(t, state(PM4_VC_FPU_SETUP=setup_) + [
        draw(BGR, [vertex(BGR, x, y, bgr=unit(c)) for (x, y), c in zip(at, colours)], FAN if fan else STRIP)])
    drawn = check_place(t, got, tris)
    took = []
    for tri in tris:
        seen = {drawn[p] for p in inner(tri) if p in drawn}
        took.append([next((i for i, c in enumerate(colours) if off(s, c) <= 1), -1) for s in sorted(seen)])
    t.result("vertex each triangle took its colour from", took, triangles=[list(o) for o in order])
    # Direct3D's first vertex: a strip's oldest, and the one after the middle of a fan. The last is always the newest
    t.check("vertices", [[i + (1 if fan else 0) if which == "first" else i + 2] for i in range(3)], took)


# ------------------------------------------------------------ loading the state

STATE_CASES = ["solid-off", "solid-on", "misc-last", "scale-first", "scale-only", "misc-only", "setup-pm4"]


@test(requires=RAGE128_GL, cases=STATE_CASES, seed=1)
def r128_tri_state(t, case):
    """Drawing's side of what r128_3d_regs reads back. The triangle is red if the write in question took effect, else blue.

      solid-off    SOLID_COLOR written with SCALE_3D_FN = 0: ignored; solid-on with it set
      misc-last    after a 2D GMC write (which clears SCALE_3D_FN), the context block 0x1C80-0x1CAC in one burst: TEX_CNTL_C, which
                   turns the texture (blue) off, comes before MISC_3D_STATE_CNTL_REG
      scale-first  the same after SCALE_3D_CNTL with its own function field set, as Mac OS 9 and Linux do it
      scale-only   after a 2D GMC write, only SCALE_3D_CNTL turns 3D on again; misc-only the other way round
      setup-pm4    SETUP_CNTL written through SETUP_CNTL_PM4 alone: right if the triangle is where it should be"""
    red, blue = argb(230, 10, 20), argb(10, 20, 230)
    gmc_2d = [(R.DP_GUI_MASTER_CNTL, R.gmc(6))]
    back = [(DST_PITCH_OFFSET_C, P.pitch_offset(0, SIZE)), (DP_GUI_MASTER_CNTL_C, GMC_3D), (SC_TOP_LEFT_C, 0),
            (SC_BOTTOM_RIGHT_C, P.pair(P.EDGE, P.EDGE))]
    block = back + [(Z_OFFSET_C, 0x80000), (Z_PITCH_C, SIZE // 8), (Z_STEN_CNTL_C, 7 << 12 | 7 << 4), (TEX_CNTL_C, TEX_CNTL), (MISC_3D, MISC),
                    (TEXTURE_CLR_CMP_CLR_C, 0), (TEXTURE_CLR_CMP_MSK_C, 0xFFFFFFFF), (FOG_COLOR_C, 0)]
    textured = case in ("misc-last", "scale-first")
    start = state(SOLID if case.startswith("solid") else FLAT, blue, texture(SOURCE, size=3) if textured else None)
    then = {
        "solid-off": [(MISC_3D, MISC & ~(3 << 8)), (SOLID_COLOR, red), (CONSTANT_COLOR_C, red), (MISC_3D, MISC)],
        "solid-on": [(SOLID_COLOR, red), (CONSTANT_COLOR_C, red)],
        "misc-last": gmc_2d + block,
        "scale-first": gmc_2d + [(SCALE_3D_CNTL, SCALE)] + block,
        "scale-only": gmc_2d + back + [(SCALE_3D_CNTL, SCALE)],
        "misc-only": [(SCALE_3D_CNTL, SCALE & ~(3 << 6))] + gmc_2d + back + [(MISC_3D, MISC)],
        "setup-pm4": [(SETUP_CNTL, 0), (SETUP_CNTL_PM4, SETUP | 4 << 3)],
    }[case]
    got = P.run(t, start + writes(then) + [draw(BGR | ST, positions(BIG, BGR | ST, bgr=unit(red), st=(.1, .1)))],
                sources=[(SOURCE, struct.pack("<I", blue) * 64)], regs=[MISC_3D, SCALE_3D_CNTL, SETUP_CNTL])
    drawn = check_place(t, got, [BIG])
    seen = {drawn[p] for p in inner(BIG) if p in drawn}
    name = lambda c: "red" if off(c, red) <= 1 else "blue" if off(c, blue) <= 1 else f"{c:08x}"  # noqa: E731
    colours = sorted({name(c) for c in seen})[:8]
    t.result("triangle", colours or "not drawn", pixels=len(drawn))
    t.check("triangle", ["blue" if case == "solid-off" else "red"], colours)


# the _C copies at 0x1C80-0x1C8C are in rage128_2d_gmc.py
REGS = [PM4_VC_FPU_SETUP, SCALE_3D_CNTL, SETUP_CNTL, SOLID_COLOR, WINDOW_XY_OFFSET, SETUP_CNTL_PM4, Z_OFFSET_C, Z_PITCH_C, Z_STEN_CNTL_C,
        TEX_CNTL_C, MISC_3D, TEXTURE_CLR_CMP_CLR_C, TEXTURE_CLR_CMP_MSK_C, FOG_COLOR_C, PRIM_TEX_CNTL_C, PRIM_TEXTURE_COMBINE_CNTL_C,
        TEX_SIZE_PITCH_C, PRIM_TEX_0_OFFSET_C, PRIM_TEX_0_OFFSET_C + 40, SEC_TEX_CNTL_C, SEC_TEX_COMBINE_CNTL_C, SEC_TEX_0_OFFSET_C,
        CONSTANT_COLOR_C, PRIM_TEXTURE_BORDER_COLOR_C, SEC_TEXTURE_BORDER_COLOR_C, STEN_REF_MASK_C, PLANE_3D_MASK_C]
WATCH = REGS + [COMPOSITE_SHADOW_ID, R.DP_GUI_MASTER_CNTL, R.DP_DATATYPE, R.DP_MIX, R.DP_WRITE_MASK, R.CLR_CMP_CNTL, R.CLR_CMP_MASK]


@test(requires=RAGE128_GL, cases=[R.NAMES[r] for r in REGS], seed=1)
def r128_3d_regs(t, case):
    """With the CCE off. "reads back": the bits that follow what's written, SCALE_3D_FN being 2. "write with SCALE_3D_FN 0": taken,
    ignored, or can't tell because nothing reads back. "also changed": other registers, by name."""
    reg = next(r for r in REGS if R.NAMES[r] == case)
    card = R.card_for(t)
    C.stop(t, card)

    def put(*pairs):
        with t.rig.batch() as b:
            card.queue_writes(b, list(pairs))
            card.wait_idle(b)

    def get(regs):
        with t.rig.batch() as b:
            got = [b.read32(card.regs + r) for r in regs]
        return {r: v.value for r, v in zip(regs, got)}

    def function(n):
        if reg != MISC_3D:
            put((MISC_3D, MISC & ~(3 << 8) | n << 8))

    function(2)
    before = get(WATCH)
    one = t.rng.getrandbits(32)
    values = [one, one ^ 0xFFFFFFFF]
    try:
        seen, after = [], []
        for v in values:
            put((reg, v))
            after.append(get(WATCH))
            seen.append(after[-1][reg])
        kept = ~(seen[0] ^ values[0]) & ~(seen[1] ^ values[1]) & 0xFFFFFFFF
        others = {R.NAMES.get(r, hex(r)): [f"{s[r]:08x}" for s in [before] + after]
                  for r in WATCH if r != reg and any(s[r] != before[r] for s in after)}
        t.result("reads back", kept, written=values, read=seen, before=before[reg])
        t.result("also changed", others)
        if reg == MISC_3D:
            return
        function(2)
        put((reg, values[0]))
        function(0)
        held = get([reg])[reg]
        put((reg, values[1]))
        under = get([reg])[reg]
        function(2)
        end = get([reg])[reg]
        first, second = seen
        verdict = "can't tell" if first == second else "taken" if end == second else "ignored" if end == first else "something else"
        t.result("write with SCALE_3D_FN 0", verdict, read_before=held, read_after=under, with_fn_2=end)
    finally:
        put((MISC_3D, MISC), (reg, before[reg]), (MISC_3D, before[MISC_3D]))


@test(requires=RAGE128_GL, cases=[5, 15, 3, 1])
def r128_tri_mode(t, case):
    """The first test's flat triangle in PIO mode n. Log-only."""
    got = P.run(t, state(FLAT) + [draw(ARGB, positions(BIG, ARGB, argb=argb(200, 100, 50)))], mode=case)
    t.result("drawn as in mode 7", got.in_step and not got.stuck and inner(BIG) <= set(drawn_pixels(got)), pixels=len(drawn_pixels(got)))
