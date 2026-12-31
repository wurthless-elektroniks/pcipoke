#!/usr/bin/env python3
"""device-tests/rage128_3d_dma_time.py against a mock card with a raster, an engine and a bus that take known times: the suite has to find
them again, and tell a card that fetches while it draws from one that doesn't. Says nothing about the real card.

    python3 harness-tests/rage128_3d_dma_time_test.py [-v]
"""
import contextlib
import io
import json
import os
import struct
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, HERE)
import rage128_3d_time_test as tt  # noqa: E402
import rage128_cce_pio_test as pt  # noqa: E402
import r128_ucode  # noqa: E402
import rage128_capture as cap  # noqa: E402
import rage128_time_report as report  # noqa: E402
from pcipoke.runner import Runner, load_tests  # noqa: E402
from rage128_capture_test import record  # noqa: E402

SUITE = os.path.join(ROOT, "device-tests", "rage128_3d_dma_time.py")
BASE, SIZE, IMAGE = 0x01800000, 0x800000, 2 << 20
DRAWS, UPLOAD, UPLOADS = 40, 8192, 6    # pictures' worth of pixels, dwords, how often
TRIANGLE = 5                            # dwords of a PAINT_MULTI in the capture, header and all
A_LINE = tt.LINE_US / 1000


class Card(tt.Card):
    """bus: bytes a microsecond. ahead: how long before the engine needs a packet its fetch can have started: 0 fetches only what's next."""

    def __init__(self, bus=74.0, ahead=0.0, **options):
        self.bus, self.ahead, self.command = bus, ahead, 3
        self.memory = bytearray(SIZE)
        super().__init__(**options)

    def power_on(self):
        super().power_on()
        self.r.update({0x30: 0x7033A340, 0x17C: 1, 0xA18: 0xFF})
        self.words, self.fetched = [], 0.0

    def fetch(self, address):
        def bus_read(at):
            assert self.command & 4 and not self.r[0x30] & 0x40, "fetch with bus mastering off"
            assert BASE <= at < BASE + SIZE, f"the card reads {at:#x}"
            return struct.unpack_from("<I", self.memory, at - BASE)[0]
        return bus_read((bus_read((self.r[0x17C] & ~0xFFF) + 4 * ((address & 0x1FFFFFF) >> 12)) & ~0xFFF) | address & 0xFFC)

    def work(self):
        while True:
            if self.wait:
                if self.wait & 6 & ~self.seen:
                    if self.words and self.words[0] >> 30 == 3 and self.words[0] >> 8 & 0x7F == 0x10:      # a NOP doesn't wait for the engine
                        del self.words[:(self.words[0] >> 16 & 0x3FFF) + 2]
                        continue
                    if not self.words and not self.taken and len(self.fifo) > 2 and self.fifo[0] == 0x000101CE:                     # nor does firing a buffer
                        self.fire()
                        continue
                    return
                self.wait, self.clock = 0, max(self.clock, self.us)
                self.fetched = max(self.fetched, self.us)       # nothing behind the wait is fetched before it ends
            fetched = bool(self.words)
            source = self.words if fetched else self.fifo
            if not source:
                return
            if not self.taken:
                self.taken.append(source.pop(0))                # packets may be longer than the FIFO
            h = self.taken[0]
            n = 0 if h >> 30 == 2 else 2 if h >> 30 == 1 else (h >> 16 & 0x3FFF) + 1
            more = n + 1 - len(self.taken)
            self.taken += source[:more]
            del source[:more]
            if len(self.taken) <= n:
                assert not fetched, "a packet goes on behind its buffer"
                return
            p, self.taken = self.taken[1:], []
            self.clock = max(self.clock, self.us)
            if fetched:
                self.fetched = max(self.fetched, self.clock - self.ahead) + 4 * (n + 1) / self.bus
                self.clock = max(self.clock, self.fetched)
            if h >> 30 == 0:
                for i, v in enumerate(p):
                    reg = ((h & 0x7FF) + (0 if h & 0x8000 else i)) << 2
                    self.r[reg] = v
                    if reg == 0x1720:
                        self.wait, self.seen = v, 0
                    elif reg == 0x73C:
                        self.words = [self.fetch(self.r[0x738] + 4 * k) for k in range(v)]
            elif h >> 30 == 3 and h >> 8 & 0x7F not in (0x10, 0x14):
                self.draw(h >> 8 & 0xFF, p)

    def fire(self):
        _, self.r[0x738], length = self.fifo[:3]
        del self.fifo[:3]
        self.words = [self.fetch(self.r[0x738] + 4 * k) for k in range(length)]

    def busy(self):
        return bool(self.words) or super().busy()

    def write(self, off, v):
        if off == 0xF0 and v & 1:
            self.words, self.fetched = [], 0.0
        super().write(off, v)

    def read(self, off):
        if off == 0x15E0 and self.busy():
            return 0                    # the canary shows when everything before it is done
        return super().read(off)


class Rig(tt.Rig):
    def __init__(self, model):
        super().__init__(model)
        self.info.dma = (BASE, SIZE)

    def cfg_read(self, bdf, off, width=4):
        return self.m.command if off == 4 else 0

    def cfg_write(self, bdf, off, value, width=4):
        assert off == 4
        self.m.command = value

    def write_block(self, addr, data, width=4):
        if addr >= pt.VRAM_BASE:
            return super().write_block(addr, data, width)
        assert BASE <= addr and addr + len(data) <= BASE + SIZE, f"the PC's memory at {addr:#x} written"
        self.m.memory[addr - BASE:addr - BASE + len(data)] = data


def words(after, uploads=UPLOADS):
    """A capture: a buffer that paints DRAWS pictures of 640x480, one that uploads, and one that writes a register."""
    regs = {0x1C80: 80 << 21, 0x1C84: 3 << 8, 0x1C8C: 479 << 16 | 639, 0x1C9C: 0, 0x1CA0: 0x200}
    out = []

    def state(at, image):
        return (record(cap.BLOCK, at, 2048, *[regs.get(4 * i, 0) for i in range(2048)]) + record(cap.BLOCK, at + 1, 256, *[0] * 256)
                + record(cap.BLOCK, at + 2, 4, 0, 0, 0, 0) + record(cap.BLOCK, at + 3, IMAGE // 4, *struct.unpack(f"<{IMAGE // 4}I", image)))

    def packet(op, payload):
        return record(cap.PACKET, len(payload), 3 << 30 | len(payload) - 1 << 16 | op << 8, *payload)

    out += state(0, bytes(IMAGE))
    out += record(cap.CREG, 0x738, 0x1000) + record(cap.CREG, 0x73C, 5)
    out += packet(0x9A, [0] * (TRIANGLE - 1)) * DRAWS
    vertices = [struct.unpack("<I", struct.pack("<f", v))[0] for v in (0, 0, 0, 8, 0, 0, 0, 8, 0)]
    out += record(cap.DRAW, 2 + len(vertices), 0, 0, 3 << 16 | 0x34, *vertices)
    out += record(cap.CREG, 0x738, 0x2000) + record(cap.CREG, 0x73C, 5) + packet(0x94, [0] * (UPLOAD - 1)) * uploads
    out += record(cap.CREG, 0x738, 0x3000) + record(cap.CREG, 0x73C, 5) + record(cap.CREG, 0x1C9C, 0)
    out += state(cap.AT_END, after)
    return struct.pack(f"<{len(out) + 8}I", cap.MAGIC, cap.VERSIONS[0], 0x10025245, IMAGE, 1, 1, 0, 0, *out)


def run(model, scene, memory=True, only=("r128_time_dma",)):
    res, scenes = tempfile.mkdtemp(), tempfile.mkdtemp()
    with open(os.path.join(scenes, "one.r128cap"), "wb") as f:
        f.write(scene)
    os.environ["RAGE128_SCENES"] = scenes
    tests = [t for t in load_tests([SUITE]) if t.name in only]
    rig = Rig(model)
    if not memory:
        rig.info.dma = None
    runner = Runner(rig, res, out=open(os.devnull, "w"), options={"scenes": "one"})
    runner.boot_state = {rig.info.devices[0].name: {"r128_init": {"ok": True}}}
    runner.booted_for = runner._boot_key(rig.info)
    for t in tests:
        runner.run_test(t)
    runner.close()
    with open(os.path.join(res, "failures.jsonl")) as f:
        failed = [json.loads(line) for line in f]
    path, got = os.path.join(res, "results.jsonl"), {}
    if os.path.exists(path):
        with open(path) as f:
            got = {r["what"]: tt.wt.plain(r["value"]) for r in map(json.loads, f)}
    counts = {k: sum(v[k] for v in runner.summary.values()) for k in ("pass", "fail", "skip")}
    return res, failed, got, counts


def main():
    path = os.path.join(tempfile.mkdtemp(), "ucode.bin")
    with open(path, "wb") as f:
        f.write(r128_ucode.pack(pt.made_up_image()))
    os.environ["PCIPOKE_R128_UCODE"] = path
    check = pt.check
    painted = b"\x11" * (640 * 480 * 2) + bytes(IMAGE - 640 * 480 * 2)
    scene = words(painted)
    drawing = DRAWS * 640 * 480 / 1e3   # Mpixels a second are pixels a microsecond: this over the rate is milliseconds

    for rate, bus in ((1800.0, 74.0), (2500.0, 140.0)):
        model = Card(bus=bus, rate=rate)
        res, failed, got, _ = run(model, scene)
        check(not failed and "time" in got, f"the case runs {str(failed[:1])[-900:]}")
        if "time" not in got:
            break
        ms = {k: v["ms"] for k, v in got["time"].items()}
        if "-v" in sys.argv:
            print("    ", got)
        up = UPLOADS * UPLOAD * 4 / bus / 1e3
        want = {"whole": drawing / rate + up, "no uploads": drawing / rate, "uploads": up, "bus": got["time"]["bus"]["dwords"] * 4 / bus / 1e3}
        check(all(abs(ms[k] - v) < 3 * A_LINE + .01 * v for k, v in want.items()), "one after the other: " + ", ".join(f"{k} {ms[k]:.2f} for {v:.2f}" for k, v in want.items()))
        check(got["scene"]["uploads"] == UPLOADS and got["scene"]["upload dwords"] == UPLOADS * UPLOAD and got["picture"] == 1.0, f"what's in it {got['scene']}")
        check(model.command == 3 and model.r[0x30] & 0x40 and model.r[0x17C] == 1 and not model.mode and model.reboots == 1, "one reboot, at the start; bus mastering and the CCE off at the end")
    _, failed, got, _ = run(Card(ahead=1e6, rate=1800.0), scene)
    ms = {k: v["ms"] for k, v in got["time"].items()}
    check(not failed and ms["whole"] < ms["no uploads"] + 3 * A_LINE and ms["uploads"] > 2, f"side by side: whole {ms['whole']:.2f}, no uploads {ms['no uploads']:.2f}, uploads {ms['uploads']:.2f}")

    with contextlib.redirect_stdout(io.StringIO()) as out:
        sys.argv = ["report", res]
        report.main()
    line = next((x for x in out.getvalue().splitlines() if x.startswith("| one ")), "")
    check(f"{UPLOADS * UPLOAD * 4 / 1024:.0f}" in line, f"the report has it: {line}")

    _, failed, got, _ = run(Card(rate=1800.0), words(bytes(IMAGE)))
    check(len(failed) == 1 and got["picture"] == 0.0, "another picture than MAME's fails")
    _, failed, got, _ = run(Card(rate=1800.0), words(painted, uploads=0))
    check(not failed and got["time"]["uploads"]["dwords"] == 0, f"a picture without uploads {str(failed[:1])[-600:]}")
    _, failed, got, counts = run(Card(rate=1800.0), scene, only=("r128_dma_picture",))
    check(not failed and counts["pass"] == 6, f"every way to draw the picture works {counts} {str(failed[:2])[-900:]}")
    _, failed, _, counts = run(Card(), scene, memory=False)
    check(not failed and counts["skip"] == 1, "skipped without reserved memory")
    print(f"\n{pt.failures} failure(s)")
    return 1 if pt.failures else 0


if __name__ == "__main__":
    sys.exit(main())
