#!/usr/bin/env python3
"""Tests for tools/macrun_to_pcipoke.py and device-tests/rage2_macrun.py against a mock card
(no agent needed).

    python3 harness-tests/rage2_macrun_test.py
"""
import gzip
import importlib.util
import json
import os
import struct
import sys
import tempfile
import zlib

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(ROOT, "client"))
import mach64_dump_test as dt  # noqa: E402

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


conv = load(os.path.join(ROOT, "tools", "macrun_to_pcipoke.py"), "conv")
REGS = dt.APER + 0x7FFC00


class Rig(dt.MockRig):
    """Aperture register writes and polls recorded; VRAM reads give a planted picture."""

    def __init__(self):
        super().__init__(dt.MockCard())
        self.log = []
        self.vram = bytearray(4 << 20)

    def write(self, addr, value, width=4):
        self.log.append(("w", addr, value, width))
        if addr < REGS:
            self.vram[addr - dt.APER:addr - dt.APER + width] = value.to_bytes(width, "little")

    def write32(self, addr, value):
        self.write(addr, value, 4)

    def write_block(self, addr, data, width=4):
        self.log.append(("blk", addr, bytes(data), width))

    def poll(self, addr, mask, expect, timeout_us=100000, width=4):
        self.log.append(("poll", addr, mask, expect))

    def read(self, addr, width=4):
        return 0x8 if addr == REGS + 0xD0 else 0

    def read32(self, addr):
        return self.read(addr, 4)

    def read_block(self, addr, length, width=4):
        return bytes(self.vram[addr - dt.APER:addr - dt.APER + length])


def main():
    # ---- converter
    check(conv.relocate(0x100, 0x14060200) == (0x14020200, True), "DST_OFF_PITCH at 3 MB moves to 1 MB")
    check(conv.relocate(0x100, 0x14000200) == (0x14000200, False), "front buffer at 0x1000 stays")
    check(conv.relocate(0x148, 0x14085A00) == (0x14045A00, True), "Z_OFF_PITCH at 0x42D000 moves to 0x22D000")
    check(conv.relocate(0x1C0, 0x42FAA8) == (0x22FAA8, True), "TEX0 byte offset moves")
    check(conv.relocate(0x1DC, 0x27F) == (0x27F, False), "small values in 0x1C0-0x1E4 stay")
    case = {"id": "geom/3A004756/x_1", "group": "geom", "desc": "d", "params": None, "phases": [
        {"op": "TtRegister", "writes": [[0xC4, 0x100, "u"], [0x7C, 0xB, "u"], [0xC0, 0, "b3=00"]]},
        {"op": "DrawTri", "writes": [[0x100, 0x14060200, "u"], [0x2D0, 0x3, "u"], [0x14C, 0x1, "u"],
                                     [0x148, 0x14072E00, "u"], [0x200, 1, "burst"], [0x204, 2, "burst"],
                                     [0x130, 0x5, "b1=7f"], [0x120, 0x10, "u"]]}]}
    out = conv.convert_case(case)
    ops = bytes.fromhex(out["ops"])
    tags = [struct.unpack_from("<HI", ops, 6 * i) for i in range(len(ops) // 6)]
    check(out["skipped"] == {"0c4": 1, "0c0": 1}, "writes below 0x100 dropped except HW_DEBUG")
    check(tags[0] == (0x07C, 0xB), "HW_DEBUG kept")
    check(any(t == (0x2200, 1) for t in tags) and any(t == (0x2204, 2) for t in tags), "bursts tagged")
    check((0x1130 | (1 << 10), 0x7F) in tags, "byte store tagged with its lane")
    check(sorted(out["surfaces"]) == [[0x101000, 640, 3], [0x197000, 640, 3]], "back buffer and Z surfaces found")
    blit = {"id": "geom/3A004756/x_2", "group": "geom", "phases": [{"op": "RenderEnd", "writes": [
        [0x100, 0x14000200, "u"], [0x2D0, 0x30303, "u"], [0x10C, 0x01001996, "u"], [0x118, 0x028001E0, "u"]]}]}
    check(conv.convert_case(blit)["surfaces"] == [[0, 640, 3]],
          "RenderEnd copy to Y 6550 X 256 (byte 0x800000) recorded where it lands, at 0")
    inside = {"id": "geom/3A004756/x_3", "group": "geom", "phases": [{"op": "RenderStart", "writes": [
        [0x100, 0x14020200, "u"], [0x2D0, 0x30303, "u"], [0x10C, 0x00100010, "u"], [0x118, 0x00100010, "u"]]}]}
    check(conv.convert_case(inside)["surfaces"] == [[0x101000, 640, 3]], "a blit inside VRAM keeps the surface base")

    # ---- the test file against a mock, with synthetic data
    data = tempfile.mkdtemp()
    with gzip.open(os.path.join(data, "geom.jsonl.gz"), "wt") as f:
        f.write(json.dumps(out) + "\n")
    with open(os.path.join(data, "index.json"), "w") as f:
        json.dump({"code": 0x206, "groups": {"geom": [out["id"]]}}, f)
    os.environ["MACRUN_DATA"] = data
    from pcipoke.runner import Runner, load_tests
    rig = Rig()
    rig.info.devices[0].device = 0x4755
    # planted drawing in the back buffer: two pixels
    struct.pack_into("<H", rig.vram, 0x101000 + (20 * 640 + 10) * 2, 0x7FFF)
    struct.pack_into("<H", rig.vram, 0x101000 + (30 * 640 + 40) * 2, 0x001F)
    res = tempfile.mkdtemp()
    runner = Runner(rig, res, out=open(os.devnull, "w"))
    runner.boot_state = {rig.info.devices[0].name: {"gu_init": {"ok": True, "vram_bytes": 4 << 20}}}
    runner.booted_for = runner._boot_key(rig.info)
    tests = load_tests([os.path.join(ROOT, "device-tests", "rage2_macrun.py")])
    check([t.name for t in tests] == ["rage2_engine_fill", "macrun_geom"], "tests: canary, then one per group")
    for t in tests:
        runner.run_test(t)
    runner.close()
    lines = [json.loads(x) for x in open(os.path.join(res, "results.jsonl"))]
    by = {(x["test"], x["what"]): x for x in lines}
    check(runner.summary["macrun_geom"]["pass"] == 1 and runner.summary["rage2_engine_fill"]["pass"] == 1,
          "both ran")
    s = by[("macrun_geom", "surface 0x101000")]["value"]
    check(s["nonzero_pixels"]["value"] == 2 and [v["value"] for v in s["bbox"]] == [10, 20, 40, 30],
          "back buffer: 2 pixels, bbox found")
    f = next(x for x in lines if x["what"].startswith("file 101000_10_20_31x11_2"))
    crop = zlib.decompress(open(os.path.join(res, f["value"]), "rb").read())
    check(len(crop) == 31 * 11 * 2 and struct.unpack_from("<H", crop, 0)[0] == 0x7FFF, "crop saved and right")
    check(by[("macrun_geom", "surface 0x197000")]["value"]["bbox"] is None, "empty Z surface: no crop")
    # pacing: never more than 8 register writes between FIFO polls during the stream
    run, worst = 0, 0
    for e in rig.log:
        if e[0] == "poll" and e[1] == REGS + 0x310:
            run = 0
        elif e[0] == "w" and e[1] >= REGS + 0x100 and e[1] - REGS not in (0x310, 0x338):
            run += 1        # engine registers only: the reset's GEN_TEST_CNTL/BUS_CNTL/status writes aren't FIFO commands
            worst = max(worst, run)
        elif e[0] == "blk" and e[1] >= REGS:
            run += len(e[2]) // 4
            worst = max(worst, run)
    check(worst <= 8, f"at most 8 writes between FIFO waits (worst {worst})")
    check(any(e[0] == "blk" and e[1] == REGS + 0x200 and e[2] == struct.pack("<2I", 1, 2) for e in rig.log),
          "burst sent as one block write to HOST_DATA0")
    check(any(e[0] == "w" and e[1] == REGS + 0x131 and e[2] == 0x7F and e[3] == 1 for e in rig.log),
          "byte store written to its lane")
    stream_regs = {e[1] - REGS for e in rig.log if e[0] == "w" and e[1] >= REGS}
    check(not stream_regs & {0xC0, 0xC4, 0xE4}, "no DAC or CONFIG_STAT0 writes")
    check(any(e[0] == "w" and e[1] == REGS + 0xD0 and e[2] == 0x8 for e in rig.log)
          and any(e[0] == "w" and e[1] == REGS + 0xD0 and e[2] == 0x108 for e in rig.log), "engine reset pulse")
    print(f"\n{failures} failure(s)")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
