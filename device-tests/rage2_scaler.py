"""mach64 GT-B (RAGE II+DVD, RAGE IIC): the front-end scaler, SCALE_3D_FCN 1: a stretched copy started like a 2D rectangle.

The source is SCALE_OFF, SCALE_WIDTH x SCALE_HEIGHT in rows of SCALE_PITCH; two accumulators walk it, from RED_START (across)
and SCALE_VACC (down) by SCALE_X_INC and SCALE_Y_INC, 16 fraction bits each. rage2_fields.py drew with it, but only white on
black: these cases ask which source pixel, or which mix of four, every destination pixel gets.

  rage2_scaler_position  SCALE_PIX_REP set (no filter), a source that holds its own coordinates: the accumulators' width,
                         sign and low bits, starts below 0 and past the source, negative increments
  rage2_scaler_edge      a source smaller than what is walked, inside known pixels: does the last pixel repeat, or does
                         the scaler read on; filtered too
  rage2_scaler_filter    SCALE_PIX_REP clear: a slow walk across black and white stripes shows the weights themselves,
                         noise the rounding and which way comes first
  rage2_scaler_wide      sources and destinations of 320 to 1024 pixels, a screen doubled among them: is there a line
                         buffer that runs out
  rage2_scaler_direction DST_X_DIR and DST_Y_DIR clear
  rage2_scaler_format    source formats; ARGB1555 and RGB565 destinations in each dither mode
  rage2_scaler_mode      what else applies to a scaled pixel: DP_MIX, DP_WRITE_MASK, DP_SRC, blending, the alpha mask, fog, Z
  rage2_scaler_start     the registers that start it, two draws in a row without new starts, and noise in the registers
                         only a YUV source should need

Runs 20261222-091435 and -092943 settled all of it, both cards alike; the report has the rules. The registers are read back after every draw. Unless a case says otherwise source and destination are ARGB8888, without
dither, so a pixel is the scaler's 8-bit result. Destination at 2 MB, source at 3 MB, Z at 2.5 MB. Log-only;
tools/rage2_scaler_report.py RUN fits the rules.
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

SURF, ZBUF, SRC = 0x200000, 0x280000, 0x300000
CODES = {"555": 3, "565": 4, "8888": 6, "332": 7, "4444": 15}
BYTES = {"555": 2, "565": 2, "8888": 4, "332": 1, "4444": 2}
BACKGROUND = {"8888": 0x00405060, "555": 0x3DEF3DEF, "565": 0x7BEF7BEF}     # 32 bits at a time
FOG_COLOUR = 0xFF4C99E6
ONE = 1 << 16                               # one source pixel

EXPAND, FCN_SCALE, REPLICATE = 1, 1 << 6, 1 << 8
ORDERED, DITHER_EN, DITHER_INIT = 1 << 1, 1 << 2, 1 << 3
BLEND, FOG = 1 << 11 | 4 << 16 | 5 << 19, 2 << 11 | 4 << 16 | 5 << 19        # SRCALPHA / INVSRCALPHA
MASK, MAP_AEN = 1 << 28, 1 << 30
FILTERED = FCN_SCALE | EXPAND
NEAREST = FILTERED | REPLICATE
Z_LESS = 0x11                               # test on, no write; the buffer holds 0x8000

AFTER = ("DST_X", "DST_Y", "DST_WIDTH", "DST_HEIGHT", "SCALE_WIDTH", "SCALE_HEIGHT", "SCALE_PITCH", "SCALE_X_INC", "SCALE_Y_INC",
         "SCALE_VACC", "RED_START", "GREEN_START", "BLUE_START", "ALPHA_START", "GUI_STAT")

# A case: src (width, height) and pitch of the source; kind of texels; inc and start (across, down); out (width, height);
# see _draw() for the rest
BASE = dict(src=(48, 48), pitch=64, kind="coords", fmt="8888", dst="8888", inc=(ONE, ONE), start=(0, 0), out=(40, 40), at=(4, 2),
            cntl=NEAREST, surface=256)


def _of(**defaults):
    return lambda **kw: dict(BASE, **{**defaults, **kw})


near, soft = _of(), _of(cntl=FILTERED, kind="noise")

POSITION = {
    "one": near(),
    "half": near(inc=(ONE // 2, ONE // 2), out=(96, 96)),
    "third": near(inc=(0x5555, 0x5555), out=(140, 120)),
    "odd": near(inc=(0xB3C0, 0x6E50), out=(64, 100)),
    "shrink": near(inc=(0x1B450, 0x2A1F0), out=(27, 18)),
    # the low 4 bits: over 256 pixels an increment of 0x1F or 0x10 crosses a source pixel or doesn't
    "low_bits": near(inc=(0x1F, 0x1F), start=(0xF000, 0xF000), out=(252, 252), at=(0, 0)),
    "low_bits_start": near(inc=(0x10, 0x10), start=(0xF80F, 0xF80F), out=(252, 252), at=(0, 0)),
    "low_bits_filtered": soft(inc=(0x2B7F, 0x3A5F), start=(0x800F, 0x800F), out=(240, 160)),
    "start_half": near(start=(ONE // 2, ONE // 2)),
    "start_3_25": near(start=(0x34000, 0x54000)),
    "start_below": near(start=(-0x38000, -0x58000)),
    "start_past": near(start=(40 * ONE, 44 * ONE)),
    # bit 20, 21 and 24 of a start: signs at different widths
    "start_bit20": near(src=(500, 100), pitch=512, start=(16 * ONE, 16 * ONE)),
    "start_bit21": near(src=(500, 100), pitch=512, start=(33 * ONE, 33 * ONE)),
    "start_bit24": near(src=(500, 100), pitch=512, start=(257 * ONE, 0)),
    "inc_minus": near(inc=(-ONE // 2, -ONE // 2), start=(40 * ONE, 40 * ONE), out=(60, 60)),
    "inc_bit23": near(src=(500, 100), pitch=512, inc=(130 * ONE, 0), out=(4, 8)),
    # how many integer bits an increment has. From 16 on (bit 20, its sign) the walk stops at every other pixel or more
    "inc_4": near(src=(500, 100), pitch=512, inc=(0x44000, 0x44000), out=(60, 20)),
    "inc_9": near(src=(500, 100), pitch=512, inc=(0x98000, 0x98000), out=(40, 9)),
    "inc_20": near(src=(500, 100), pitch=512, inc=(0x144000, 0x144000), out=(20, 4)),
    "inc_36": near(src=(500, 100), pitch=512, inc=(0x244000, 0x244000), out=(12, 2)),
    "inc_70": near(src=(500, 100), pitch=512, inc=(0x464000, 0x464000), out=(6, 2)),
}

EDGE = {
    "nearest": near(src=(20, 10), out=(56, 40)),
    "nearest_half": near(src=(21, 11), inc=(ONE // 2, ONE // 2), out=(60, 40)),
    "nearest_below": near(src=(20, 10), start=(-6 * ONE, -4 * ONE)),
    "filtered": soft(src=(20, 10), inc=(0x6000, 0x6000), out=(90, 50)),
    "filtered_below": soft(src=(20, 10), inc=(0x6000, 0x6000), start=(-3 * ONE, -2 * ONE), out=(90, 50)),
    "width_0": near(src=(0, 10)),
    "height_0": near(src=(20, 0)),
}

FILTER = {
    # 1/64 of a pixel a step
    "stripes_across": soft(kind="stripes", inc=(0x400, 0), out=(250, 4)),
    "stripes_down": soft(kind="stripes", inc=(0, 0x400), out=(4, 250)),
    "stripes_both": soft(kind="stripes", inc=(0x400, 0x400), out=(130, 130)),
    "one": soft(),
    "double": soft(inc=(ONE // 2, ONE // 2), out=(92, 92)),
    "double_centred": soft(inc=(ONE // 2, ONE // 2), start=(-0x4000, -0x4000), out=(92, 92)),
    "odd": soft(inc=(0x5F30, 0x9C50), out=(120, 70)),
    "across_only": soft(inc=(0x2B70, ONE), out=(200, 40)),
    "down_only": soft(inc=(ONE, 0x2B70), out=(40, 200)),
    "shrink": soft(inc=(0x1B450, 0x2A1F0), out=(27, 18)),
}

WIDE = {
    "320_to_640": soft(src=(320, 24), pitch=320, inc=(ONE // 2, ONE // 2), out=(640, 40), at=(0, 0), surface=640),
    "320_to_640_nearest": near(src=(320, 24), pitch=320, inc=(ONE // 2, ONE // 2), out=(640, 40), at=(0, 0), surface=640),
    "320_to_640_555": soft(src=(320, 24), pitch=320, inc=(ONE // 2, ONE // 2), out=(640, 40), at=(0, 0), surface=640, fmt="555",
                           dst="555"),
    "640_to_640": soft(src=(640, 24), pitch=640, start=(0x6000, 0x6000), out=(640, 20), at=(0, 0), surface=640),
    "800_to_640": soft(src=(800, 24), pitch=800, inc=(0x14000, 0x8000), out=(640, 40), at=(0, 0), surface=640),
    "1024_to_1024": soft(src=(1024, 24), pitch=1024, start=(0x6000, 0x6000), out=(1024, 20), at=(0, 0), surface=1024),
}

DIRECTION = {f"{name}_{d}": dict(c, x_dir=x, y_dir=y, at=(150 if x < 0 else 4, 150 if y < 0 else 2))
             for name, c in (("nearest", near(inc=(0xB3C0, 0x6E50), out=(60, 90))), ("filtered", soft(inc=(0x5F30, 0x9C50), out=(110, 60))))
             for d, x, y in (("left", -1, 1), ("up", 1, -1), ("left_up", -1, -1))}

HALF = dict(inc=(ONE // 2, ONE // 2), out=(92, 92))
FORMAT = {f"{f}_{how}": soft(fmt=f, cntl=cntl, **HALF) for f in ("555", "565", "4444", "332")
          for how, cntl in (("nearest", NEAREST), ("filtered", FILTERED))}
FORMAT["555_no_expand"] = soft(fmt="555", cntl=NEAREST & ~EXPAND, **HALF)
FORMAT.update({f"to_{d}_{how}": soft(dst=d, cntl=cntl, **HALF) for d in ("555", "565")
               for how, cntl in (("plain", FILTERED), ("diffused", FILTERED | DITHER_EN),
                                 ("restarted", FILTERED | DITHER_EN | DITHER_INIT), ("ordered", FILTERED | DITHER_EN | ORDERED))})
FORMAT["8888_diffused"] = soft(cntl=FILTERED | DITHER_EN, **HALF)
FORMAT["555_to_555_nearest"] = soft(fmt="555", dst="555", cntl=NEAREST, **HALF)
FORMAT["555_to_555_diffused"] = soft(fmt="555", dst="555", cntl=FILTERED | DITHER_EN, **HALF)

PLAIN = dict(kind="noise", inc=(0xB3C0, 0x6E50), out=(60, 90))
# DP_SRC's foreground source has to be 5 (the scaler) or a colour: 3, a copy, stalls the engine until it's reset
MODE = {
    "mix_xor": near(mix=0x00050005, **PLAIN),
    "mix_leave": near(mix=0x00030003, **PLAIN),
    "write_mask": near(write_mask=0x00FF0FF0, **PLAIN),
    "src_colour": near(dp_src=0x100, **PLAIN),
    "blend": near(cntl=NEAREST | BLEND, **PLAIN),           # ALPHA_START 0x93
    "blend_map_aen": near(cntl=NEAREST | BLEND | MAP_AEN, **PLAIN),
    "blend_filtered": near(cntl=FILTERED | BLEND | MAP_AEN, **PLAIN),
    "mask": near(cntl=NEAREST | MASK | MAP_AEN, fmt="555", **PLAIN),
    "mask_filtered": near(cntl=FILTERED | MASK | MAP_AEN, fmt="555", **PLAIN),
    "fog": near(cntl=NEAREST | FOG, **PLAIN),
    "mask_blend": near(cntl=NEAREST | BLEND | MASK | MAP_AEN, fmt="4444", **PLAIN),
    "mask_blend_filtered": near(cntl=FILTERED | BLEND | MASK | MAP_AEN, fmt="4444", **PLAIN),
    "z_near": near(z=0x4000, **PLAIN),
    "z_far": near(z=0xC000, **PLAIN),
}

TWICE = dict(again=(4, 100), kind="noise", inc=(0xB3C0, 0x6E50), out=(30, 31))
START = {
    "dst_width": near(via="DST_WIDTH", **PLAIN),
    "dst_x_width": near(via="DST_X_WIDTH", **PLAIN),
    "dst_height": near(via="DST_HEIGHT", **PLAIN),          # shouldn't start anything
    "again": near(**TWICE),                                 # a second draw below, only DST_Y_X and the size written anew
    "yuv_registers": near(junk=True, **PLAIN),
}


def setup(t):
    """Engine reset only (no VRAM access): also what the runner reruns after a hang."""
    init = t.boot.get(t.device.name, {}).get("gu_init") if t.device else None
    if init and init["ok"]:
        M.Card(t).engine_reset()


def source(c):
    """The source's bytes: rows of its pitch, 16 more than its height (a source never ends in unknown memory)."""
    pitch, rows, n = c["pitch"], c["src"][1] + 16, BYTES[c["fmt"]]
    if c["kind"] == "noise":
        return random.Random(5).randbytes(pitch * rows * n)
    assert n == 4
    if c["kind"] == "coords":               # X in blue (bits 7:0) and red (9:8), Y in green
        px = [0xFF000000 | (x >> 8) << 16 | (y & 0xFF) << 8 | x & 0xFF for y in range(rows) for x in range(pitch)]
    else:                                   # stripes: red 0/255 and blue 200/55 across, green 0/255 down
        px = [0xFF000000 | (x & 1) * 0xFF0000 | (y & 1) * 0xFF00 | (55 if x & 1 else 200) for y in range(rows) for x in range(pitch)]
    return struct.pack(f"<{len(px)}I", *px)


def _state(w, c):
    w.regs_(((M.DST_OFF_PITCH, M.off_pitch(SURF, c["surface"])),
             (M.DP_PIX_WIDTH, CODES[c["fmt"]] << 28 | CODES[c["dst"]] * 0x10101), (M.SC_LEFT_RIGHT, lr(0, c["surface"] - 1)),
             (M.SC_TOP_BOTTOM, tb(0, 255)), (M.DP_WRITE_MASK, c.get("write_mask", 0xFFFFFFFF)), (M.DP_MIX, c.get("mix", 0x00070007)),
             (M.DP_SRC, c.get("dp_src", 0x500)), (M.DP_FRGD_CLR, FOG_COLOUR), (M.CLR_CMP_CNTL, 0),
             (M.Z_OFF_PITCH, M.off_pitch(ZBUF, c["surface"])), (M.Z_CNTL, Z_LESS if "z" in c else 0),
             # before the accumulators: they ignore writes while SCALE_3D_FCN is 0
             (M.SCALE_3D_CNTL, c["cntl"]), (M.SCALE_OFF, SRC), (M.SCALE_WIDTH, c["src"][0]), (M.SCALE_HEIGHT, c["src"][1]),
             (M.SCALE_PITCH, c["pitch"]), (M.SCALE_X_INC, c["inc"][0]), (M.SCALE_Y_INC, c["inc"][1]), (M.RED_START, c["start"][0]),
             (M.SCALE_VACC, c["start"][1]), (M.ALPHA_X_INC, 0), (M.ALPHA_Y_INC, 0), (M.ALPHA_START, 0x93 << 16),
             (M.Z_X_INC, 0), (M.Z_Y_INC, 0), (M.Z_START, c.get("z", 0) << 12)))
    if c.get("junk"):
        w.regs_(((M.RED_Y_INC, 0x123450), (M.GREEN_Y_INC, 0x0F1230), (M.GREEN_START, 0x456780), (M.BLUE_X_INC, 0x1ABC0),
                 (M.BLUE_Y_INC, 0x234560), (M.BLUE_START, 0x567890)))
    w.reg(M.GUI_TRAJ_CNTL, (1 if c.get("x_dir", 1) > 0 else 0) | (2 if c.get("y_dir", 1) > 0 else 0))


def _start(w, c, at):
    width, height = c["out"]
    via = c.get("via", "DST_HEIGHT_WIDTH")
    if via == "DST_HEIGHT_WIDTH":
        w.regs_(((M.DST_Y_X, yx(*at)), (M.DST_HEIGHT_WIDTH, lr(height, width))))
    elif via == "DST_X_WIDTH":
        w.regs_(((M.DST_Y, at[1]), (M.DST_HEIGHT, height), (M.DST_X_WIDTH, lr(at[0], width))))
    else:                                   # the register named last
        w.regs_(((M.DST_Y_X, yx(*at)), (M.DST_HEIGHT, height)))
        if via == "DST_WIDTH":
            w.reg(M.DST_WIDTH, width)


def _case(t, c):
    n = BYTES[c["dst"]]
    rows = max(at[1] + (1 if c.get("y_dir", 1) < 0 else c["out"][1]) for at in (c["at"], c.get("again", c["at"]))) + 2
    pixels, texels = c["surface"] * rows, source(c)
    texels += bytes(-len(texels) % 4)
    card = M.Card(t)
    card.engine_reset()

    def prep(w):
        M.base_state(w)
        M.clear(w, SURF, pixels * n, BACKGROUND[c["dst"]])
        if "z" in c:
            M.clear(w, ZBUF, pixels * 2, 0x80008000)
        w.drain()
        w.b.write_block(card.ap + SRC, texels, 4)

    def draw(w):
        w = M.Recorder(w)
        _state(w, c)
        after = []
        for at in [c["at"]] + ([c["again"]] if "again" in c else []):
            _start(w, c, at)
            w.drain()
            after.append({r: w.b.read(w.regs + getattr(M, r), 4) for r in AFTER})
        return w.log, after

    t.result("setup", dict(c, rows=rows, background=BACKGROUND[c["dst"]]))
    _, stuck = card.run(prep)
    if stuck is None:
        card.engine_reset()                 # the dither carry starts at 0
        out, stuck = card.run(draw)
    t.result("done", None, stuck=stuck)
    if stuck is not None:
        return
    log, after = out
    t.result("after", [{k: r.value for k, r in one.items()} for one in after])
    t.save("writes.zlib", zlib.compress(struct.pack(f"<{2 * len(log)}I", *(v for pair in log for v in pair)), 9))
    t.save("source.zlib", zlib.compress(texels, 6))
    t.save("surface.zlib", zlib.compress(t.rig.read_block(card.ap + SURF, pixels * n, 4), 6))


@test(requires=M.RAGE2, cases=list(POSITION))
def rage2_scaler_position(t, case):
    _case(t, POSITION[case])


@test(requires=M.RAGE2, cases=list(EDGE))
def rage2_scaler_edge(t, case):
    _case(t, EDGE[case])


@test(requires=M.RAGE2, cases=list(FILTER))
def rage2_scaler_filter(t, case):
    _case(t, FILTER[case])


@test(requires=M.RAGE2, cases=list(WIDE))
def rage2_scaler_wide(t, case):
    _case(t, WIDE[case])


@test(requires=M.RAGE2, cases=list(DIRECTION))
def rage2_scaler_direction(t, case):
    _case(t, DIRECTION[case])


@test(requires=M.RAGE2, cases=list(FORMAT))
def rage2_scaler_format(t, case):
    _case(t, FORMAT[case])


@test(requires=M.RAGE2, cases=list(MODE))
def rage2_scaler_mode(t, case):
    _case(t, MODE[case])


@test(requires=M.RAGE2, cases=list(START))
def rage2_scaler_start(t, case):
    _case(t, START[case])
