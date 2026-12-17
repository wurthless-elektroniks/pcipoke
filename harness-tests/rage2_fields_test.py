#!/usr/bin/env python3
"""device-tests/rage2_fields.py and tools/rage2_fields_report.py against a small mach64 model (no agent
needed): the suite runs every case, and the report recovers the model's field widths.

    python3 harness-tests/rage2_fields_test.py

The model is a guess at the card, not a reference: 13-bit signed X and horizontal scissors (2D and 3D),
15-bit signed Y and vertical scissors, registers masked to their fields, GUI_STAT scissor flags at bits
8-11 following DST at all times, a scaler that ignores the scissors, vertical-edge trapezoids drawing
lead to trail - 1. A second pass gives the 2D engine 14-bit scissors, as 86Box does.
"""
import importlib.util
import json
import os
import struct
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(ROOT, "client"))
import mach64_dump_test as dt  # noqa: E402
from pcipoke import AgentError  # noqa: E402
from pcipoke.runner import Runner, load_tests  # noqa: E402

failures = 0


def check(cond, what):
    global failures
    print(("ok   " if cond else "FAIL ") + what)
    if not cond:
        failures += 1


def load(path, name):
    spec = importlib.util.spec_from_file_location(name, path)
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


REGS = dt.APER + 0x7FFC00
VRAM = 4 << 20


def sext(v, bits):
    v &= (1 << bits) - 1
    return v - (1 << bits) if v >> (bits - 1) else v


class Model:
    def __init__(self, sc_x_bits=None):
        self.sc_x = sc_x_bits or {"2d": 13, "3d": 13, "scaler": None}
        self.vram = bytearray(VRAM)
        self.r = {}
        self.dst_y_x = self.hw = self.lnth = self.sc_lr = self.sc_tb = 0
        self.trail = 0
        self.draws = []
        bits = max(b for b in self.sc_x.values() if b)
        self.sc_mask = (1 << bits) - 1                  # the scissors store as many bits as any engine uses

    # ---- registers
    def write(self, off, v):
        if off == 0x104:
            self.dst_y_x = (self.dst_y_x & 0x7FFF) | ((v & 0x1FFF) << 16)
        elif off == 0x108:
            self.dst_y_x = (self.dst_y_x & 0x1FFF0000) | (v & 0x7FFF)
        elif off in (0x10C, 0x134):
            self.dst_y_x = v & 0x1FFF7FFF
        elif off == 0x2E8:
            self.dst_y_x = ((v & 0x1FFF) << 16) | ((v >> 16) & 0x7FFF)
        elif off == 0x2A0:
            self.sc_lr = (self.sc_lr & (self.sc_mask << 16)) | (v & self.sc_mask)
        elif off == 0x2A4:
            self.sc_lr = (self.sc_lr & self.sc_mask) | ((v & self.sc_mask) << 16)
        elif off == 0x2A8:
            self.sc_lr = v & (self.sc_mask * 0x10001)
        elif off == 0x2AC:
            self.sc_tb = (self.sc_tb & 0x7FFF0000) | (v & 0x7FFF)
        elif off == 0x2B0:
            self.sc_tb = (self.sc_tb & 0x7FFF) | ((v & 0x7FFF) << 16)
        elif off == 0x2B4:
            self.sc_tb = v & 0x7FFF7FFF
        elif off in (0x118, 0x2EC):
            if off == 0x2EC:
                v = ((v & 0xFFFF) << 16) | (v >> 16)
            self.hw = v & 0x9FFF7FFF
            if not v & 0x80000000:
                self.rect()
        elif off == 0x120:
            self.lnth = v
            if v & 0x80000000:
                self.trail = sext(v >> 16, 13)
            if v & 0x8000 and (self.r.get(0x1FC, 0) >> 6) & 3:
                self.trap()
        else:
            self.r[off] = v

    def read(self, off):
        # as the card (run 20261216-090050): the packed registers read 0, DST_BRES_LNTH 0x7fff7fff
        return {0x104: self.dst_y_x >> 16, 0x108: self.dst_y_x & 0x7FFF, 0x10C: 0, 0x134: 0, 0x2E8: 0,
                0x2A0: self.sc_lr & self.sc_mask, 0x2A4: self.sc_lr >> 16, 0x2A8: 0,
                0x2AC: self.sc_tb & 0x7FFF, 0x2B0: self.sc_tb >> 16, 0x2B4: 0,
                0x110: self.hw >> 16, 0x114: self.hw & 0x7FFF, 0x118: 0, 0x2EC: 0,
                0x120: self.lnth & 0x7FFF7FFF, 0x338: self.gui_stat(), 0x310: 0}.get(off, self.r.get(off, 0))

    def gui_stat(self):
        x, y = sext(self.dst_y_x >> 16, 13), sext(self.dst_y_x, 15)
        left, right = sext(self.sc_lr, 13), sext(self.sc_lr >> 16, 13)
        top, bottom = sext(self.sc_tb, 15), sext(self.sc_tb >> 16, 15)
        return 0x00100000 | ((x < left) << 8) | ((x > right) << 9) | ((y < top) << 10) | ((y > bottom) << 11)

    # ---- drawing
    def scissor(self, engine):
        bits = self.sc_x[engine]
        if bits is None:
            return None
        return (sext(self.sc_lr, bits), sext(self.sc_lr >> 16, bits), sext(self.sc_tb, 15), sext(self.sc_tb >> 16, 15))

    def plot(self, engine, x, y, colour):
        sc = self.scissor(engine)
        if sc and not (sc[0] <= x <= sc[1] and sc[2] <= y <= sc[3]):
            return
        if self.r.get(0x2C8, 0xFFFFFFFF) == 0 or (self.r.get(0x2D4, 0) >> 16) & 0x1F == 3:
            return
        op = self.r.get(0x100, 0)
        bpp = {3: 2, 4: 2, 6: 4, 15: 2}[self.r.get(0x2D0, 0) & 0xF]
        addr = ((op & 0xFFFFF) * 8 + y * ((op >> 22) * 8) * bpp + x * bpp) % VRAM
        self.vram[addr:addr + bpp] = (colour & ((1 << (8 * bpp)) - 1)).to_bytes(bpp, "little")

    def rect(self):
        x0, y0 = sext(self.dst_y_x >> 16, 13), sext(self.dst_y_x, 15)
        w, h = (self.hw >> 16) & 0x1FFF, self.hw & 0x7FFF
        scaler = (self.r.get(0x1FC, 0) >> 6) & 3 == 1 and (self.r.get(0x2D8, 0) >> 8) & 7 == 5
        engine, colour = ("scaler", 0x7FFF) if scaler else ("2d", self.r.get(0x2C4, 0))
        self.draws.append((engine, x0, y0, w, h))
        for j in range(h):
            for i in range(w):
                self.plot(engine, x0 + i, y0 + j, colour)
        self.dst_y_x = (self.dst_y_x & 0x1FFF0000) | ((y0 + h) & 0x7FFF)

    def trap(self):
        lead, y0, rows = sext(self.dst_y_x >> 16, 13), sext(self.dst_y_x, 15), self.lnth & 0x7FFF
        self.draws.append(("3d", lead, y0, self.trail, rows))
        for j in range(rows):
            for x in range(lead, self.trail):
                self.plot("3d", x, y0 + j, 0x7FFF)
        self.dst_y_x = (self.dst_y_x & 0x1FFF0000) | ((y0 + rows) & 0x7FFF)


class Rig(dt.MockRig):
    def __init__(self, model):
        super().__init__(dt.MockCard())
        self.m = model
        self.info.devices[0].device = 0x4755

    def read(self, addr, width=4):
        if addr >= REGS:
            off = addr - REGS
            word = self.m.read(off & ~3)
            return (word >> (8 * (off & 3))) & ((1 << (8 * width)) - 1)
        a = addr - dt.APER
        return int.from_bytes(self.m.vram[a:a + width], "little")

    def write(self, addr, value, width=4):
        if addr >= REGS and addr - REGS < 0x100 and (addr - REGS) & ~3 in (0xC0, 0xC4, 0xE4):
            return                                          # DAC ports, CONFIG_STAT0: not modelled
        assert addr >= REGS and width == 4 and not addr & 3, (hex(addr), width)
        self.m.write(addr - REGS, value)

    def write32(self, addr, value):
        self.write(addr, value, 4)

    def read_block(self, addr, length, width=4):
        a = addr - dt.APER
        assert 0 <= a and a + length <= VRAM
        return bytes(self.m.vram[a:a + length])

    def write_block(self, addr, data, width=4):
        a = addr - dt.APER
        assert 0 <= a and a + len(data) <= VRAM and not len(data) % width
        self.m.vram[a:a + len(data)] = bytes(data)

    def delay(self, us):
        pass

    def poll(self, addr, mask, expect, timeout_us=100000, width=4):
        v = self.read(addr, width)
        if v & mask != expect:
            raise AgentError(5, v, "POLL")
        return v


def run(model):
    rig = Rig(model)
    res = tempfile.mkdtemp()
    runner = Runner(rig, res, out=open(os.devnull, "w"))
    runner.boot_state = {rig.info.devices[0].name: {"gu_init": {"ok": True, "vram_bytes": 4 << 20}}}
    runner.booted_for = runner._boot_key(rig.info)
    tests = load_tests([os.path.join(ROOT, "device-tests", "rage2_fields.py")])
    for t in tests:
        runner.run_test(t)
    runner.close()
    return runner, res


def main():
    rep = load(os.path.join(ROOT, "tools", "rage2_fields_report.py"), "rep")
    model = Model()
    runner, res = run(model)
    outcomes = {name: s for name, s in runner.summary.items()}
    check(all(set(k for k, v in s.items() if v) <= {"pass"} for s in outcomes.values()),
          f"every case passes (ran {sum(s.get('pass', 0) for s in outcomes.values())})")
    a = rep.analyse(res)
    text = rep.report(a)
    check("## Scissor cases" in text and "## Comparator sweep" in text and "## Readback" in text, "report renders")

    rb = a["readback"]
    check(rb["DST_Y_X"]["reads"]["0xffffffff"] == 0 and rb["DST_X"]["reads"]["0xffffffff"] == 0x1FFF,
          "readback: DST_Y_X reads 0, DST_X 13 bits")
    check(rb["DST_Y_X"]["also_changed"] == ["DST_X", "DST_Y"], "readback: DST_Y_X's halves found")
    check(rb["DST_BRES_LNTH"]["reads"]["0xffff7fff"] == 0x7FFF7FFF, "readback: DST_BRES_LNTH 0x7fff7fff")

    fl = a["flags"]
    check(fl["follow_dst"] and fl["bits"] == {"left": 0x100, "right": 0x200, "top": 0x400, "bottom": 0x800},
          "flags: bits 8-11 found")
    cmp_ = a["compare"]
    check(cmp_["x_right"]["best_mismatches"] == 0 and ("13s", "13s") in [tuple(b) for b in cmp_["x_right"]["best"]],
          "compare: x_right fits 13s/13s exactly")
    check(cmp_["x_right"]["86box"] > 0, "compare: 86Box's 14-bit scissor doesn't fit a 13-bit card")
    check(("15s", "15s") in [tuple(b) for b in cmp_["y_top"]["best"]] and cmp_["y_top"]["best_mismatches"] == 0,
          "compare: y_top fits 15s/15s")
    check(all(c["best_mismatches"] == 0 for c in cmp_.values()), "compare: every sweep fits some model")

    sc = a["scissors"]
    check(sc["matches"]["2d horizontal"] == ["13s"] and sc["matches"]["3d horizontal"] == ["13s"],
          f"scissors: 2D and 3D horizontal are 13s only ({sc['matches']['2d horizontal']})")
    check(sc["matches"]["scaler horizontal"] == ["none"] and sc["matches"]["scaler vertical"] == ["none"],
          "scissors: the scaler unscissored")
    check("15s" in sc["matches"]["2d vertical"], "scissors: 2D vertical 15s")
    check(sc["counts"]["2d control"] == 256 and sc["counts"]["3d control"] == 256
          and sc["counts"]["scaler control"] == 256, "scissors: all three controls draw 256")

    co = a["coords"]
    check(co["rage2_coord_2d x_wrap13"]["rows"] == {"2": "5-8"}, "coords: X 0x2005 wraps to 5")
    check(co["rage2_coord_2d x_neg"]["rows"] == {"2": "0-4"}, "coords: X 0x1ffb is -5")
    check(co["rage2_coord_2d x_neg_open"]["rows"] == {"1": "59-63", "2": "0-4"}, "coords: negative X at row 1's end")
    check(co["rage2_coord_2d x_past_pitch"]["rows"] == {"2": "60-63", "3": "0-5"}, "coords: past the pitch into row 3")
    check(co["rage2_coord_2d y_neg_open"]["rows"]["-5"] == "2-5", "coords: negative Y rows above the surface")
    check(co["rage2_coord_2d via_x_y"]["rows"] == {"2": "3-6", "3": "3-6"}, "coords: DST_X_Y/DST_WIDTH_HEIGHT fill")
    check(co["rage2_coord_2d h_4008"]["pixels"] == 41 * 4 and co["rage2_coord_2d h_2008"]["pixels"] == 41 * 4,
          "coords: 15-bit heights cut by the scissor at 40")
    tr = a["trail_x"]
    check(tr["rage2_trail_x trail_2010"]["rows"] == {str(r): "0-15" for r in range(2, 6)}, "trail: 0x2010 is 16")
    check(tr["rage2_trail_x trail_1010"]["pixels"] == 0, "trail: 0x1010 is negative, crossed: nothing")
    check(tr["rage2_trail_x keep"]["rows"] == {"2": "0-15", "3": "0-15", "6": "0-15", "7": "0-15"},
          "trail: kept without bit 31")

    engines = {d[0] for d in model.draws}
    check(engines == {"2d", "3d", "scaler"}, "all three engines drew")

    # 86Box's 2D scissors (14 bits): the report must say so
    _, res14 = run(Model({"2d": 14, "3d": 13, "scaler": None}))
    sc14 = rep.analyse(res14)["scissors"]
    check(sc14["matches"]["2d horizontal"] == ["14s"], f"14-bit 2D scissors recognised ({sc14['matches']['2d horizontal']})")
    if "-v" in sys.argv:
        print(text)
    print(f"\n{failures} failure(s)")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
