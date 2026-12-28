"""Rage 128 GL 3D: when does a stencil operation reach the buffer?

Mac OS X's Chess marks its board in the stencil buffer with Z test and Z write off and a plane mask of 0, then draws the
pieces' reflections where the mark is. Drawn from MAME's capture by the card (rage128_scenes.py, run 20261227-132428), the mark
isn't there. This finds the reason: the plane mask.

  r128_stencil_grid    Z test, Z write, plane mask, and a stencil test that passes or fails
  r128_stencil_chess   Chess's own registers, then with one thing changed at a time
  r128_stencil_func    the eight stencil functions
  r128_stencil_op      the operations' codes, each as the one for stencil failed, Z passed and Z failed
  r128_stencil_mask    which bits of the plane mask let Z and stencil through, for 32 and 16 bpp pictures

A rectangle at Z 0.5 (0x800000) is drawn over a buffer whose columns hold a Z before, just before, at, just behind and behind it, and
whose rows hold different stencils. Logged for each Z ("Z 7fffff"): the one operation that explains the stencils, whether Z
was written, and whether the colour was. Nothing about that is checked, only that the card took the packets.

What run 20261227-133539 says:

  - Z and stencil are only written if PLANE_3D_MASK_C has a bit set for the pixel's top byte: 31:24 for ARGB8888, 15:8 for
    RGB565 and ARGB1555. Any bit will do, and the Z buffer's width doesn't matter.
  - That's all that is wrong with Chess's draw: with the mask open it leaves its mark, with any other change it doesn't.
  - Z is only written with the test on: Z_WRITE_ENABLE without Z_ENABLE does nothing. The stencil needs neither.
  - Without the Z test, the operation is the one for Z passed.
  - Functions compare (reference AND mask) with (stored AND mask), in OpenGL's order: 1 less, 2 less or equal, 3 equal,
    4 greater or equal, 5 greater, 6 not equal. Z LESS fails for equal Z, and Z 0.5 is 0x800000.
  - Operations 0 to 5 are keep, zero, replace, increment, decrement, invert; the two in the middle stop at the ends. 6 gives 4 OR 2 and 7 gives 5 OR 3,
    no driver's business.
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


C = _sibling("_rage128_cce")
S = C.models_from("rage128_3d_tri")
R, P = S.R, S.P
REGISTER_NAMES = S.REGISTER_NAMES       # for tools/compare.py
RAGE128_GL, SIZE = C.RAGE128_GL, S.SIZE

Z_AT = SIZE * SIZE * 4                  # the Z buffer, right behind the picture
DEPTHS = (0x100000, 0x7FFFFF, 0x800000, 0x800001, 0xF00000)
STENCILS = (0x00, 0x01, 0x0F, 0x10, 0x35, 0x80, 0xFE, 0xFF)
BOX = (3, 2, 60, 61)                    # first column and row, last column and row
COLOUR, REF = 0xFF3CA5C6, 0x0F
Z_EN, Z_WRITE, STENCIL_EN = 1, 2, 8
LESS, ALWAYS, NEVER = 1, 7, 0
KEEP, ZERO, REPLACE, INCR, DECR, INVERT = range(6)
OPS = {"keep": lambda s, ref: s, "zero": lambda s, ref: 0, "replace": lambda s, ref: ref, "increment": lambda s, ref: min(s + 1, 255),
       "decrement": lambda s, ref: max(s - 1, 0), "invert": lambda s, ref: s ^ 255, "increment, wrap": lambda s, ref: s + 1 & 255,
       "decrement, wrap": lambda s, ref: s - 1 & 255}


def setup(t):
    """Nothing: every case starts from stop()."""


def z_sten(func=ALWAYS, z=LESS, fail=INVERT, zpass=REPLACE, zfail=INCR):
    """Z_STEN_CNTL_C for Z24 S8. Three operations that can be told apart."""
    return zfail << 24 | zpass << 20 | fail << 16 | func << 12 | z << 4 | 1 << 1


def rectangle(fmt=0, **fields):
    """Counter-clockwise on the screen, which is Chess's front."""
    x0, y0, x1, y1 = BOX[0], BOX[1], BOX[2] + 1, BOX[3] + 1
    corner = lambda x, y: S.vertex(fmt, x, y, z=.5, **fields)       # noqa: E731
    return S.draw(fmt, [corner(x0, y0), corner(x0, y1), corner(x1, y0), corner(x1, y0), corner(x0, y1), corner(x1, y1)])


def measure(t, packets, ref=REF, fmt="argb8888", wide=True):
    """Draw, and log what became of each stored Z. fmt: the picture's format; wide: False for a 16-bit Z buffer, without stencil."""
    before = bytearray(t.rng.getrandbits(8) for _ in range(Z_AT))
    for y in range(SIZE):
        for x in range(SIZE):
            before += (STENCILS[y % 8] << 24 | DEPTHS[x % 5]).to_bytes(4, "little") if wide else (DEPTHS[x % 5] >> 8).to_bytes(2, "little")
    got = P.run(t, packets, fmt, before=bytes(before), sources=[(S.SOURCE, b"\xff" * 1024)])
    t.save("after", got.after)
    t.check("in step", True, got.in_step and not got.stuck)
    bpp, zbytes = R.DATATYPE_BY_NAME[fmt][1], 4 if wide else 2
    at = lambda data, x, y, n: int.from_bytes(data[n * (y * SIZE + x):n * (y * SIZE + x) + n], "little")  # noqa: E731
    old, old_z, new, new_z = before, before[Z_AT:], got.after, got.after[Z_AT:]
    for depth in DEPTHS:
        stored, drawn = (depth, 0x800000) if wide else (depth >> 8, 0x8000)
        cells = [(x, y) for y in range(BOX[1], BOX[3] + 1) for x in range(BOX[0], BOX[2] + 1) if DEPTHS[x % 5] == depth]
        z = {at(new_z, *c, zbytes) & 0xFFFFFF for c in cells}
        same = [at(new, *c, bpp) == at(old, *c, bpp) for c in cells]
        row = {"Z": "kept" if z == {stored} else "written" if z == {drawn} else sorted(f"{v:06x}" for v in z)[:6],
               "colour": "kept" if all(same) else "drawn" if not any(same) else "some drawn"}
        if wide:
            stencil = {(at(old_z, *c, 4) >> 24, at(new_z, *c, 4) >> 24) for c in cells}
            ops = [name for name, f in OPS.items() if all(f(s, ref) == n for s, n in stencil)]
            row["stencil"] = ops[0] if ops else sorted(f"{s:02x}>{n:02x}" for s, n in stencil)
        t.result(f"Z {depth:06x}", row)
    outside = [(x, y) for y in range(SIZE) for x in range(SIZE) if not (BOX[0] <= x <= BOX[2] and BOX[1] <= y <= BOX[3])]
    t.result("outside", sum(at(new_z, *c, zbytes) != at(old_z, *c, zbytes) or at(new, *c, bpp) != at(old, *c, bpp) for c in outside))


def state(tex_cntl, sten, ref=REF, mask=0xFFFFFFFF, **regs):
    return S.state(S.SOLID, COLOUR, Z_OFFSET_C=Z_AT, Z_PITCH_C=SIZE // 8, Z_STEN_CNTL_C=sten, STEN_REF_MASK_C=0xFFFF0000 | ref,
                   PLANE_3D_MASK_C=mask, TEX_CNTL_C=S.TEX_CNTL | tex_cntl, **regs)


MASKS = {"all": 0xFFFFFFFF, "rgb": 0x00FFFFFF, "alpha": 0xFF000000, "none": 0}
GRID = [f"{z}-{w}-{m}-{s}" for m in MASKS for z in ("test", "notest") for w in ("write", "nowrite") for s in ("pass", "fail")]


@test(requires=RAGE128_GL, reboot="test", cases=GRID, seed=1)
def r128_stencil_grid(t, case):
    """Z test LESS on or off; Z write on or off; plane mask; stencil function always or never. Stencil failed inverts, Z passed
    replaces, Z failed increments."""
    z, w, m, s = case.split("-")
    bits = STENCIL_EN | (Z_EN if z == "test" else 0) | (Z_WRITE if w == "write" else 0)
    measure(t, state(bits, z_sten(ALWAYS if s == "pass" else NEVER), mask=MASKS[m]) + [rectangle()])


CHESS = {"as-is": {}, "z-write": {"TEX_CNTL_C": 0x0100081A}, "z-test": {"TEX_CNTL_C": 0x01000819}, "z-always": {"Z_STEN_CNTL_C": 0x00207072},
         "zfail-replace": {"Z_STEN_CNTL_C": 0x02207012}, "mask-all": {"PLANE_3D_MASK_C": 0xFFFFFFFF}, "mask-alpha": {"PLANE_3D_MASK_C": 0xFF000000},
         "no-texture": {"TEX_CNTL_C": 0x01000808}, "alpha-test-always": {"MISC_3D": 0x07540200}, "trap-bits": {"PM4_VC_FPU_SETUP": 0x43D9},
         "mask-all-z-test": {"PLANE_3D_MASK_C": 0xFFFFFFFF, "TEX_CNTL_C": 0x01000819}, "gmc-mesa": {"DP_GUI_MASTER_CNTL_C": S.GMC_3D}}


@test(requires=RAGE128_GL, cases=list(CHESS), seed=1)
def r128_stencil_chess(t, case):
    """The draw that marks the board. as-is has its registers, all but the surfaces and the texture, which is white."""
    regs = {"TEX_CNTL_C": 0x01000818, "Z_STEN_CNTL_C": 0x00207012, "STEN_REF_MASK_C": 0xFFFF0001, "PLANE_3D_MASK_C": 0, "MISC_3D": 0x00540200,
            "SCALE_3D_CNTL": 0xC0000000, "PM4_VC_FPU_SETUP": 0x41D9, "SETUP_CNTL": 0x00080220, "PRIM_TEX_CNTL_C": 0x01060092,
            "PRIM_TEXTURE_COMBINE_CNTL_C": 0x0418D043, "TEX_SIZE_PITCH_C": 0x3333, "DP_GUI_MASTER_CNTL_C": 0x28CC36DB,
            "Z_OFFSET_C": Z_AT, "Z_PITCH_C": SIZE // 8}
    regs.update(CHESS[case])
    fmt = S.RHW | S.BGR | S.A | S.ST
    packets = S.state(texture={S.PRIM_TEX_0_OFFSET_C + 4 * i: S.SOURCE for i in range(11)}, **regs)
    measure(t, packets + [rectangle(fmt, rhw=1.0, bgr=(1.0, 1.0, 1.0), a=.5395, st=(.5, .5))], ref=1)


@test(requires=RAGE128_GL, cases=range(8), seed=1)
def r128_stencil_func(t, case):
    """Z test and write on. The stencils are 00 to ff, the reference 0f and the mask 3f: 0f, 35 and 01 are equal, above and
    below. Passed is replaced, failed is inverted, so what each stencil became is logged where Z passes."""
    measure(t, S.state(S.SOLID, COLOUR, Z_OFFSET_C=Z_AT, Z_PITCH_C=SIZE // 8, Z_STEN_CNTL_C=z_sten(case), STEN_REF_MASK_C=0xFF3F0000 | REF,
                       TEX_CNTL_C=S.TEX_CNTL | STENCIL_EN | Z_EN | Z_WRITE) + [rectangle()])


@test(requires=RAGE128_GL, cases=[f"{w}-{n}" for w in ("fail", "zpass", "zfail") for n in range(8)], seed=1)
def r128_stencil_op(t, case):
    """The other two keep."""
    which, code = case.split("-")
    ops = {"fail": KEEP, "zpass": KEEP, "zfail": KEEP, which: int(code)}
    measure(t, state(STENCIL_EN | Z_EN | Z_WRITE, z_sten(NEVER if which == "fail" else ALWAYS, **ops)) + [rectangle()])


BITS = [0xFFFFFFFF, 0xFFFF0000, 0x0000FFFF, 0x00FF0000, 0x0000FF00, 0x000000FF, 0x7F000000, 0x00800000, 0x00008000, 0] + [1 << i for i in range(24, 32)]
SURFACES = {"8888-z24": ("argb8888", 6, True), "565-z24": ("rgb565", 4, True), "565-z16": ("rgb565", 4, False), "1555-z16": ("argb1555", 3, False),
            "8888-z16": ("argb8888", 6, False)}


@test(requires=RAGE128_GL, cases=[f"{s}-{m:08x}" for s in SURFACES for m in BITS], seed=1)
def r128_stencil_mask(t, case):
    """The picture's format, the Z buffer's and the plane mask. Z test LESS, Z write, stencil passed is replaced."""
    surface, mask = case.rsplit("-", 1)
    fmt, code, wide = SURFACES[surface]
    sten = z_sten() if wide else ALWAYS << 12 | LESS << 4
    bits = Z_EN | Z_WRITE | (STENCIL_EN if wide else 0)
    gmc = S.GMC_3D & ~0xF00 | code << 8
    measure(t, state(bits, sten, mask=int(mask, 16), DP_GUI_MASTER_CNTL_C=gmc) + [rectangle()], fmt=fmt, wide=wide)
