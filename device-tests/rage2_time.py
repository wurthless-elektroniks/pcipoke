"""mach64 GT-B (RAGE II+DVD, RAGE IIC): how long the engine takes for a pixel, by mode.

rage2_clocks.py found the walk of a pixel outside the scissor to take one engine clock. These cases time everything
else the 3D engine does with a pixel, and the 2D engine's fills and copies:

  rage2_time_shade    untextured: 16 and 32 bpp, the dither modes, Z in every combination of pass, fail and write,
                      blending and fog
  rage2_time_tex      textures: magnified, 1:1 and minified, along the map's rows and down its columns, the texel
                      formats, bilinear, mip-mapped, two levels blended, all texels masked; and the Mac OS
                      driver's usual modes with Z
  rage2_time_cut      the same modes for pixels outside the scissor
  rage2_time_width    spans of 1 to 64 pixels, and rows without any: what a row costs
  rage2_time_2d       fills, screen to screen copies and the front-end scaler

How a time is taken: a plug, a long walk outside the scissor, is started and its reply noted. While it runs, a second
batch queues the mode's state and n draws behind it and waits for idle. So sending the draws costs nothing, and the
difference between a short and a long run (n and 4 n draws, three times each) is the draws alone. Each run is
about 0.3 s longer than its plug, which makes a reply a millisecond late 0.3%. Every drawn case is 512 pixels wide
unless its name says otherwise, colour at 1 MB, Z at 2 MB, texture at 3 MB. The first rows are read back afterwards to
show that the mode drew. Log-only; tools/rage2_time_report.py RUN.
"""
import importlib.util
import os
import random
import struct
import time

from pcipoke.testing import test


def _sibling(name):
    path = os.path.join(os.path.dirname(os.path.abspath(__file__)), name + ".py")
    spec = importlib.util.spec_from_file_location(f"pcipoke_dt_{name}", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


M = _sibling("_mach64")
lr, tb, yx = M.lr, M.tb, M.yx

SURF, ZBUF, TEX = 0x100000, 0x200000, 0x300000
PITCH = 512
FMT = {"555": 3, "565": 4, "8888": 6}                   # DP_PIX_WIDTH codes, destination and texture
TEXEL_CODES = {"cl8": 2, "555": 3, "565": 4, "8888": 6, "4444": 15}
BACKGROUND = 0x12345678
SRC_Y_X = 0x18C

PLUG_ROWS = 2000                                        # 8,191 pixels each: about a quarter of a second
LONG_S, REPEATS, MAX_DRAWS = 0.3, 3, 2000
WAIT_US = 8_000_000                                     # the client gives up on a reply after 10 s

now = time.monotonic                                    # the mock check replaces this

# SCALE_3D_CNTL, as the Mac OS driver sets it (macrun): fcn 3 shaded or fcn 2 textured, error diffusion, factors ONE,
# ZERO, blending off
SHADE, TEXTURE = 0x002902C5 & ~0x00380000, 0x00010285
DITHER_TABLE, DITHER_EN = 1 << 1, 1 << 2
BLEND, FOG = 1 << 11, 2 << 11
MIP_OFF, BILINEAR, AMASK, MAP_AEN = 1 << 24, 1 << 25, 1 << 28, 1 << 30
MAC_TEXTURE = TEXTURE | MIP_OFF | AMASK | MAP_AEN       # 0x51010285


def factors(src, dst):
    return src << 16 | dst << 19


def level_blend(n):
    return n << 26


# Z_CNTL: bit 0 test, 6:4 function, 8 write. The buffer holds 0x8000; NEAR passes LESS, FAR fails it
Z_LESS, Z_LEQUAL, Z_ALWAYS, Z_NEVER, Z_WRITE = 0x11, 0x21, 0x71, 0x01, 0x100
NEAR, FAR = 0x4000 << 12, 0xC000 << 12

FACTOR_MASK = 7 << 16 | 7 << 19


def blended(cntl, mode, src, dst):
    return cntl & ~FACTOR_MASK | mode | factors(src, dst)


SHADED = {
    "555": dict(),
    "555_ordered": dict(cntl=SHADE | DITHER_TABLE),
    "555_no_dither": dict(cntl=SHADE & ~DITHER_EN),
    "565": dict(fmt="565"),
    "8888": dict(fmt="8888", cntl=SHADE & ~DITHER_EN),
    "z_pass": dict(z=Z_LESS),
    "z_fail": dict(z=Z_LESS, z_start=FAR),
    "z_never": dict(z=Z_NEVER),
    "z_pass_write": dict(z=Z_LEQUAL | Z_WRITE),
    "z_fail_write": dict(z=Z_LESS | Z_WRITE, z_start=FAR),
    "z_always_write": dict(z=Z_ALWAYS | Z_WRITE),
    "8888_z_pass_write": dict(fmt="8888", cntl=SHADE & ~DITHER_EN, z=Z_LEQUAL | Z_WRITE),
    "blend": dict(cntl=blended(SHADE, BLEND, 4, 5)),
    "blend_one_zero": dict(cntl=blended(SHADE, BLEND, 1, 0)),
    "blend_one_one": dict(cntl=blended(SHADE, BLEND, 1, 1)),
    "blend_8888": dict(fmt="8888", cntl=blended(SHADE & ~DITHER_EN, BLEND, 4, 5)),
    "blend_z_pass": dict(cntl=blended(SHADE, BLEND, 4, 5), z=Z_LEQUAL),
    "blend_z_fail": dict(cntl=blended(SHADE, BLEND, 4, 5), z=Z_LESS, z_start=FAR),
    "fog": dict(cntl=blended(SHADE, FOG, 4, 5)),
}

POINT = TEXTURE | MIP_OFF
# step: texels a pixel; down: S follows the rows and T the pixels, so each pixel is on another row of the map
TEXTURED = {
    "mag": dict(step=0.25),
    "1to1": dict(step=1),
    "min4": dict(step=4),
    "1to1_down": dict(step=1, down=True),
    "min4_down": dict(step=4, down=True),
    "1to1_cl8": dict(step=1, texels="cl8"),
    "1to1_565": dict(step=1, texels="565"),
    "1to1_4444": dict(step=1, texels="4444"),
    "1to1_8888": dict(step=1, texels="8888"),
    "1to1_to_8888": dict(step=1, fmt="8888", cntl=POINT & ~DITHER_EN),
    "bilinear_mag": dict(step=0.25, cntl=POINT | BILINEAR),
    "bilinear_0.75": dict(step=0.75, cntl=POINT | BILINEAR),
    "bilinear_0.75_down": dict(step=0.75, cntl=POINT | BILINEAR, down=True),
    "bilinear_0.75_8888": dict(step=0.75, cntl=POINT | BILINEAR, texels="8888"),
    "bilinear_min4": dict(step=4, cntl=POINT | BILINEAR | level_blend(2)),
    "mip4": dict(step=4, cntl=TEXTURE),
    "mip4_bilinear": dict(step=4, cntl=TEXTURE | BILINEAR | level_blend(2)),
    "mip3_fcn1": dict(step=3, cntl=TEXTURE | level_blend(1)),
    "mip3_fcn3": dict(step=3, cntl=TEXTURE | BILINEAR | level_blend(3)),
    "all_masked": dict(step=1, cntl=MAC_TEXTURE, opaque=False),
    "blend": dict(step=1, cntl=blended(POINT, BLEND, 4, 5)),
    "mac": dict(step=1, cntl=MAC_TEXTURE),
    "mac_z": dict(step=1, cntl=MAC_TEXTURE, z=Z_LEQUAL | Z_WRITE),
    "mac_z_fail": dict(step=1, cntl=MAC_TEXTURE, z=Z_LESS | Z_WRITE, z_start=FAR),
    "mac_bilinear_z": dict(step=0.75, cntl=MAC_TEXTURE | BILINEAR | level_blend(2), z=Z_LEQUAL | Z_WRITE),
    "mac_bilinear_blend_z": dict(step=0.75, cntl=blended(MAC_TEXTURE | BILINEAR | level_blend(2), BLEND, 4, 5), z=Z_LEQUAL),
}

CUT = {
    "555": dict(),
    "z": dict(z=Z_LESS),
    "z_write": dict(z=Z_LEQUAL | Z_WRITE),
    "z_fail": dict(z=Z_LESS, z_start=FAR),
    "blend": dict(cntl=blended(SHADE, BLEND, 4, 5)),
    "tex": dict(step=1),
    "tex_bilinear": dict(step=0.75, cntl=POINT | BILINEAR),
    "tex_mac_bilinear_z": dict(step=0.75, cntl=MAC_TEXTURE | BILINEAR | level_blend(2), z=Z_LEQUAL | Z_WRITE),
}

WIDTHS = {f"555_{n}": dict(width=n, rows=16000) for n in (0, 1, 2, 3, 4, 5, 6, 8, 12, 16, 32, 64)}
WIDTHS.update({f"z_{n}": dict(width=n, z=Z_LEQUAL | Z_WRITE) for n in (1, 2, 4, 8, 16, 64)})
WIDTHS.update({f"mac_z_{n}": dict(width=n, step=1, cntl=MAC_TEXTURE, z=Z_LEQUAL | Z_WRITE) for n in (1, 2, 4, 8, 16, 64)})

TWO_D = {
    "fill_555": dict(op="fill"),
    "fill_8888": dict(op="fill", fmt="8888"),
    "copy_555": dict(op="copy"),
    "copy_8888": dict(op="copy", fmt="8888"),
    "fill_555_16": dict(op="fill", width=16),
    # the front-end scaler (rage2_scaler.py): a source at 3 MB drawn at its own size, and doubled as a game's half-size
    # picture is
    "scale_1to1_555": dict(op="scale", rows=480),
    "scale_double_555": dict(op="scale", rows=480, zoom=2),
    "scale_double_8888": dict(op="scale", rows=480, zoom=2, fmt="8888"),
    "scale_double_nearest_555": dict(op="scale", rows=480, zoom=2, nearest=True),
}


def setup(t):
    """Engine reset only (no VRAM access): also what the runner reruns after a hang."""
    init = t.boot.get(t.device.name, {}).get("gu_init") if t.device else None
    if init and init["ok"]:
        M.Card(t).engine_reset()


# ---------------------------------------------------------------- textures

def _texture(texels, opaque, mip):
    """A 256 x 256 map (and its levels) of noise: [(VRAM offset, bytes)], {log2 size: VRAM offset}."""
    rng, ups, offsets, off = random.Random(1), [], {}, TEX
    for level in range(9 if mip else 1):
        n = 256 >> level
        if texels == "cl8":
            data = rng.randbytes(n * n)
        elif texels == "8888":
            data = struct.pack(f"<{n * n}I", *(rng.getrandbits(24) | 0xFF000000 for _ in range(n * n)))
        else:
            top = {"555": 0x8000, "4444": 0xF000}.get(texels, 0)
            data = struct.pack(f"<{n * n}H", *(rng.getrandbits(16) & ~top | (top if opaque else 0) for _ in range(n * n)))
        ups.append((off, data + bytes(-len(data) % 4)))
        offsets[8 - level] = off
        off += max(len(data), 0x1000)
    return ups, offsets


# ---------------------------------------------------------------- drawing

def _shape(c, cut):
    """(lead, trail, rows, pixels a row, scissor bottom) of a case's trapezoid or rectangle."""
    if cut:
        return 41, 40, 250, 8191, 0                     # crossed by one: once round the 13-bit X range
    width = c.get("width", PITCH)
    rows = c.get("rows", 512 if c.get("fmt") == "8888" else 1024)
    return 0, width, rows, width, 16383


def _edges(w):
    cntl = M.DST_X_DIR | M.DST_Y_DIR | M.DST_LAST_PEL | M.TRAIL_X_DIR | M.TRAP_FILL_DIR
    w.regs_(((M.SRC_HEIGHT1, 0), (M.DST_BRES_ERR, 0xFFFFFFFF), (M.DST_BRES_INC, 0), (M.DST_BRES_DEC, 0xFFFFFFFE),
             (M.TRAIL_BRES_ERR, 0xFFFFFFFF), (M.TRAIL_BRES_INC, 0), (M.TRAIL_BRES_DEC, 0xFFFFFFFE), (M.DST_CNTL, cntl)))


def _state(w, c, cut, offsets):
    """Everything a mode's draws need; each then takes the writes of _kick()."""
    fmt = c.get("fmt", "555")
    if "op" in c:
        w.regs_(((M.SCALE_3D_CNTL, 0), (M.Z_CNTL, 0), (M.DST_OFF_PITCH, M.off_pitch(SURF, PITCH)),
                 (M.DP_PIX_WIDTH, FMT[fmt] * 0x10101), (M.DP_MIX, 0x00070007), (M.DP_WRITE_MASK, 0xFFFFFFFF),
                 (M.DP_SRC, 0x300 if c["op"] == "copy" else 0x100), (M.DP_FRGD_CLR, 0x00C0A080), (M.CLR_CMP_CNTL, 0),
                 (M.SC_LEFT_RIGHT, lr(0, PITCH - 1)), (M.SC_TOP_BOTTOM, tb(0, 16383)), (M.GUI_TRAJ_CNTL, 3), (M.SRC_CNTL, 0),
                 (M.SRC_OFF_PITCH, M.off_pitch(ZBUF, PITCH)), (SRC_Y_X, 0), (M.SRC_WIDTH1, PITCH), (M.SRC_HEIGHT1, 1024)))
        if c["op"] == "scale":
            zoom = c.get("zoom", 1)
            w.regs_(((M.DP_SRC, 0x500), (M.DP_PIX_WIDTH, FMT[fmt] << 28 | FMT[fmt] * 0x10101),
                     (M.SCALE_3D_CNTL, M.SCALE_FCN_1 | 1 | (0x100 if c.get("nearest") else 0)), (M.SCALE_OFF, TEX),
                     (M.SCALE_WIDTH, PITCH // zoom), (M.SCALE_HEIGHT, c["rows"] // zoom), (M.SCALE_PITCH, PITCH),
                     (M.SCALE_X_INC, 0x10000 // zoom), (M.SCALE_Y_INC, 0x10000 // zoom), (M.RED_START, 0)))
        return
    M.trap_state(w, SURF, PITCH, lr(0, PITCH - 1), tb(0, _shape(c, cut)[4]))
    step, cntl = c.get("step"), c.get("cntl", POINT if "step" in c else SHADE)
    w.regs_(((M.DP_PIX_WIDTH, TEXEL_CODES[c.get("texels", "555")] << 28 | M.PIX_3D_DRIVER & 0x0FFFFFF0 | FMT[fmt]),
             (M.DP_WRITE_MASK, 0xFFFFFFFF), (M.SCALE_3D_CNTL, cntl), (M.DP_FRGD_CLR, 0xFF4C99E6),
             (M.Z_OFF_PITCH, M.off_pitch(ZBUF, PITCH)), (M.Z_CNTL, c.get("z", 0))))
    if step is not None:
        w.reg(M.TEX_SIZE_PITCH, 0x888)
        for k, off in offsets.items():
            w.reg(M.TEX_0_OFF + 4 * k, off)
        inc = int(step * (1 << 18))                     # S and T run over the whole map in 1 << 26
        along, across = ("T", "S") if c.get("down") else ("S", "T")
        names = [f"{a}_{r}" for a in "ST" for r in ("X_INC2", "Y_INC2", "XY_INC2")]
        w.regs_([(getattr(M, n), 0) for n in names]
                + [(getattr(M, f"{along}_XINC_START"), inc), (getattr(M, f"{along}_Y_INC"), 0),
                   (getattr(M, f"{across}_XINC_START"), 0), (getattr(M, f"{across}_Y_INC"), inc),
                   (M.S_START, 0x4000), (M.T_START, 0x4000)])
    w.regs_([(getattr(M, f"{n}_{r}_INC"), 0) for n in ("RED", "GREEN", "BLUE", "ALPHA", "Z") for r in "XY"]
            + [(M.RED_START, 0xC00000), (M.GREEN_START, 0x600000), (M.BLUE_START, 0x300000), (M.ALPHA_START, 0x800000),
               (M.Z_START, c.get("z_start", NEAR))])
    _edges(w)


def _kick(c, cut):
    """The writes of a draw, two or (the scaler, whose start down moves on) three. Nothing else changes from one to the next: the colours and Z have no increments,
    and S and T carry on, which wraps round the map at the same steps."""
    lead, trail, rows, _, _ = _shape(c, cut)
    if "op" in c:
        start = ((M.SCALE_VACC, 0),) if c["op"] == "scale" else ()
        return *start, (M.DST_Y_X, yx(0, 0)), (M.DST_HEIGHT_WIDTH, lr(rows, trail))
    return ((M.DST_Y_X_ALIAS, yx(lead, 100 if cut else 0)),
            (M.DST_BRES_LNTH, M.LOAD_TRAIL | (trail & 0x7FFF) << 16 | M.DRAW_TRAP | rows))


def _time(card, c, cut, offsets, n):
    """(seconds from the plug's reply until n draws behind it are done, whether the plug was still running when they
    were queued: the time means nothing if it wasn't), or None if the engine got stuck."""
    def plug(w):
        M.trap_state(w, SURF, PITCH, lr(0, 63), tb(0, 0))
        _edges(w)
        w.drain()
        w.regs_(((M.DST_Y_X_ALIAS, yx(41, 100)),
                 (M.DST_BRES_LNTH, M.LOAD_TRAIL | 40 << 16 | M.DRAW_TRAP | PLUG_ROWS)))

    def draws(w):
        poll = lambda: w.b.poll(w.regs + M.FIFO_STAT, 0xFF00, 0, WAIT_US)    # noqa: E731
        w.wait_fifo = lambda: (poll(), setattr(w, "pending", 0))            # the plug outlasts the usual wait
        busy = w.b.read(w.regs + M.GUI_STAT)
        _state(w, c, cut, offsets)
        kick = _kick(c, cut)
        for i in range(n):
            if not i % (8 // len(kick)):
                poll()
            for off, value in kick:
                w.b.write(w.regs + off, value & 0xFFFFFFFF)
        w.drain(WAIT_US)
        return busy

    _, stuck = card.run(plug)
    if stuck is None:
        t0 = now()
        busy, stuck = card.run(draws)
        if stuck is None:
            return now() - t0, bool(busy.value & M.GUI_ACTIVE)
    return None


def _case(t, c, cut=False):
    card = M.Card(t)
    card.engine_reset()
    _, _, rows, row_pixels, _ = _shape(c, cut)
    ups, offsets = _texture(c.get("texels", "555"), c.get("opaque", True), not c.get("cntl", POINT) & MIP_OFF) if "step" in c \
        else ([], {})
    t.result("pll", M.plls(t))
    t.result("setup", dict(c, cut=cut, rows=rows, row_pixels=row_pixels, plug_rows=PLUG_ROWS))

    def prep(w):
        M.base_state(w)
        M.clear(w, SURF, 0x100000, BACKGROUND)
        M.clear(w, ZBUF, 0x100000, 0x80008000)
        w.drain()
        for off, data in ups:
            w.b.write_block(card.ap + off, data, 4)

    _, stuck = card.run(prep)
    if stuck is not None:
        t.result("times", None, stuck=stuck)
        return
    # how many draws fill LONG_S
    pilot = [_time(card, c, cut, offsets, n) for n in (1, 5)]
    if None in pilot:
        t.result("times", None, stuck=True)
        return
    each = max((pilot[1][0] - pilot[0][0]) / 4, 1e-5)
    n = max(1, min(MAX_DRAWS // 4, round(LONG_S / each / 4)))
    times = []
    for k in (n, 4 * n) * REPEATS:
        got = _time(card, c, cut, offsets, k)
        if got is None:
            t.result("times", times, stuck=True)
            return
        times.append([k, *got])
    t.result("times", times, stuck=None, pilot=pilot)
    head = struct.unpack("<1024I", t.rig.read_block(card.ap + SURF, 4096, 4))
    t.result("drawn", dict(changed_dwords=sum(v != BACKGROUND for v in head), of=len(head), first=list(head[:4])))


@test(requires=M.RAGE2, cases=list(SHADED))
def rage2_time_shade(t, case):
    _case(t, SHADED[case])


@test(requires=M.RAGE2, cases=list(TEXTURED))
def rage2_time_tex(t, case):
    """A 256 x 256 map of noise, ARGB1555 unless the name says otherwise."""
    _case(t, TEXTURED[case])


@test(requires=M.RAGE2, cases=list(CUT))
def rage2_time_cut(t, case):
    """8,191 pixels a row, every row above or below the scissor."""
    _case(t, CUT[case], cut=True)


@test(requires=M.RAGE2, cases=list(WIDTHS))
def rage2_time_width(t, case):
    """The untextured ones are 16,000 rows tall and wrap through VRAM."""
    _case(t, WIDTHS[case])


@test(requires=M.RAGE2, cases=list(TWO_D))
def rage2_time_2d(t, case):
    _case(t, TWO_D[case])
