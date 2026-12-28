#!/usr/bin/env python3
"""device-tests/rage128_cce_pio.py and tools/r128_ucode.py against a mock CCE, with a
made-up microcode image. It checks the suite's sequences (no direct engine writes while
the CCE has the engine, no VRAM access while it is busy, always left stopped) and that
different cards give different results. It says nothing about the real card.

    python3 harness-tests/rage128_cce_pio_test.py
"""
import json
import os
import random
import struct
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(ROOT, "client"))
sys.path.insert(0, os.path.join(ROOT, "tools"))
import mach64_dump_test as dt  # noqa: E402
import r128_ucode  # noqa: E402
from pcipoke import AgentError  # noqa: E402
from pcipoke.runner import Runner, load_tests  # noqa: E402

failures = 0
VRAM_BASE, REGS, VRAM = 0xD0000000, 0xD9000000, 1 << 20
DEPTH = {0: 0, 1: 192, 2: 192, 3: 128, 4: 128, 5: 64, 6: 64, 7: 64, 8: 64, 15: 64}
FREERUN = 1 << 30


def check(cond, what):
    global failures
    print(("ok   " if cond else "FAIL ") + what)
    if not cond:
        failures += 1


class Cce:
    """needs_freerun: packets wait in the FIFO while it is clear. window: bytes from 0x1000 that take packets.
    pairs: the FIFO only takes a dword once its odd half is written. wedges: a soft reset doesn't clear a waiting packet."""

    def __init__(self, needs_freerun=True, window=0x200, pairs=False, wedges=False):
        self.needs_freerun, self.window, self.pairs, self.wedges = needs_freerun, window, pairs, wedges
        self.reboots = 0
        self.power_on()

    def power_on(self):
        self.r = {}
        self.vram = bytearray(VRAM)
        self.pll = [0] * 64
        rng = random.Random(1)
        self.store = [[rng.getrandbits(5), rng.getrandbits(32)] for _ in range(256)]
        self.fifo, self.half, self.waddr, self.raddr = [], None, 0, 0
        self.micro_written = False

    mode = property(lambda self: self.r.get(0x704, 0) >> 28)

    def busy(self):
        return bool(self.fifo)

    def write(self, off, v):
        if 0x1000 <= off < 0x1400:
            assert self.mode in (1, 3, 5, 7, 15), "packet sent with the CCE off"
            if off < 0x1000 + self.window:
                self.push(off, v)
            return
        if off >= 0x1400:
            assert self.mode == 0, f"direct write to {off:#x} while the CCE has the engine"
            assert not self.busy(), "direct write while busy"
            self.engine(off, v)
        elif off == 0x7D4:
            self.waddr = v & 0xFF
        elif off == 0x7D8:
            self.raddr = v & 0xFF
        elif off == 0x7DC:
            assert not self.r.get(0x7FC, 0) & FREERUN, "microcode written with the CCE running"
            self.store[self.waddr][0] = v & 0x1F
        elif off == 0x7E0:
            self.store[self.waddr][1] = v
            self.waddr = (self.waddr + 1) & 0xFF
        elif off == 0xF0:
            if v & 1 and not self.wedges:
                self.fifo, self.half = [], None
            self.r[off] = v
        else:
            if off == 0x7FC:
                self.micro_written = True
            self.r[off] = v
            self.run()

    def push(self, off, v):
        if self.pairs and not off & 4:
            self.half = v
            return
        if self.pairs:
            self.fifo += [self.half or 0, v]
        else:
            self.fifo.append(v)
        assert len(self.fifo) <= DEPTH[self.mode], "FIFO overflow"
        self.run()

    def run(self):
        if self.mode not in (1, 3, 5, 7, 15) or (self.needs_freerun and not self.r.get(0x7FC, 0) & FREERUN):
            return
        while self.fifo:
            h = self.fifo[0]
            n = {0: (h >> 16 & 0x3FFF) + 1, 1: 2, 2: 0, 3: (h >> 16 & 0x3FFF) + 1}[h >> 30]
            if len(self.fifo) <= n:
                return
            data, self.fifo = self.fifo[1:n + 1], self.fifo[n + 1:]
            if h >> 30 == 0:
                for i, v in enumerate(data):
                    self.engine(((h & 0x7FF) + (0 if h & 0x8000 else i)) << 2, v)
            elif h >> 30 == 1:
                self.engine((h & 0x7FF) << 2, data[0])
                self.engine((h >> 11 & 0x7FF) << 2, data[1])
            elif h >> 30 == 3 and h >> 8 & 0xFF == 0x9A:
                pitch = self.r[0x16E4] * 8 * 4
                for a, b in zip(data[2::2], data[3::2]):
                    for y in range(a & 0xFFFF, (a & 0xFFFF) + (b & 0xFFFF)):
                        at = y * pitch + (a >> 16) * 4
                        self.vram[at:at + (b >> 16) * 4] = struct.pack("<I", data[1]) * (b >> 16)

    def engine(self, off, v):
        self.r[off] = v

    def read(self, off):
        if off == 0x7DC:
            return self.store[self.raddr][0]
        if off == 0x7E0:
            self.raddr = (self.raddr + 1) & 0xFF
            return self.store[(self.raddr - 1) & 0xFF][1]
        free = DEPTH[self.mode] - len(self.fifo)
        return {0x7D4: self.waddr, 0x7D8: self.raddr, 0x7B8: free | (self.busy() << 16), 0x740: min(free, 0xFF),
                0x1740: 0x40 | (self.busy() << 31), 0x184: 0}.get(off, self.r.get(off, 0))


class Rig(dt.MockRig):
    def __init__(self, model):
        super().__init__(None)
        self.m = model
        dev = self.info.devices[0]
        dev.device = 0x5245
        dev.bars[0].start, dev.bars[0].size = VRAM_BASE, 64 << 20
        dev.bars[2].start, dev.bars[2].size, dev.bars[2].flags = REGS, 16 << 10, 0x200

    def read(self, addr, width=4):
        word = self.m.read((addr - REGS) & ~3)
        return word >> 8 * (addr & 3) & (1 << 8 * width) - 1

    def read8(self, addr):
        return self.read(addr, 1)

    def write32(self, addr, value):
        self.m.write(addr - REGS, value)

    def write8(self, addr, value):
        assert addr - REGS == 8                         # CLOCK_CNTL_INDEX
        self.m.r[8] = self.m.r.get(8, 0) & ~0xFF | value

    def read_block(self, addr, length, width=4):
        assert not self.m.busy() and self.m.mode == 0, "VRAM read while the CCE has the engine"
        return bytes(self.m.vram[addr - VRAM_BASE:addr - VRAM_BASE + length])

    def write_block(self, addr, data, width=4):
        assert not self.m.busy() and self.m.mode == 0, "VRAM write while the CCE has the engine"
        self.m.vram[addr - VRAM_BASE:addr - VRAM_BASE + len(data)] = data

    def delay(self, us):
        pass

    def poll(self, addr, mask, expect, timeout_us=100000, width=4):
        v = self.read(addr, width)
        if v & mask != expect:
            raise AgentError(5, v, "POLL")
        return v

    def reboot(self, *args, **kwargs):
        self.m.reboots += 1
        self.m.power_on()

    def reconnect(self, timeout=None):
        return self.info


def run(model):
    rig, res = Rig(model), tempfile.mkdtemp()
    runner = Runner(rig, res, out=open(os.devnull, "w"))
    runner.boot_state = {rig.info.devices[0].name: {"r128_init": {"ok": True}}}
    runner.booted_for = runner._boot_key(rig.info)
    for t in load_tests([os.path.join(ROOT, "device-tests", "rage128_cce_pio.py")]):
        runner.run_test(t)
    runner.close()
    with open(os.path.join(res, "failures.jsonl")) as f:
        failed = [json.loads(line) for line in f]
    with open(os.path.join(res, "results.jsonl")) as f:
        got = {(r["test"], r["case"], r["what"]): r for r in map(json.loads, f)}
    counts = {k: sum(v[k] for v in runner.summary.values()) for k in ("pass", "fail", "error", "hang", "crash", "skip")}
    return counts, failed, got, runner.summary


def made_up_image():
    rng = random.Random(2)
    return ([(0, 0x10803800), (0, 0x10003800), (2, 0xB7), (2, 0xBA)]
            + [(rng.randrange(17), rng.getrandbits(32)) for _ in range(252)])


def main():
    words = made_up_image()
    image = r128_ucode.pack(words)
    flat = [v for w in words for v in w]
    swapped = [v for h, low in words for v in (low, h)]
    for name, blob in {
        "little-endian, high first": struct.pack("<512I", *flat), "little-endian, low first": struct.pack("<512I", *swapped),
        "big-endian, high first": struct.pack(">512I", *flat), "big-endian, low first": struct.pack(">512I", *swapped),
        "C source": ("static u32 t[] = {" + ", ".join(f"{v}U" if v >> 31 else str(v) for v in flat) + "};").encode(),
    }.items():
        found = r128_ucode.find(b"\0" * 36 + blob + b"\0" * 36)
        check(len(found) == 1 and r128_ucode.pack(found[0][1]) == image, f"r128_ucode: {name}")
    check(r128_ucode.name(image) == "not seen before", "r128_ucode: a made-up image isn't a known one")

    path = os.path.join(tempfile.mkdtemp(), "ucode.bin")
    os.environ["PCIPOKE_R128_UCODE"] = path
    counts, _, _, summary = run(Cce())
    check(summary["r128_cce_poweron"]["pass"] == 1 and counts["skip"] == sum(counts.values()) - 1,
          f"without an image only r128_cce_poweron runs ({counts})")
    with open(path, "wb") as f:
        f.write(image)

    model = Cce()
    counts, failed, got, _ = run(model)
    check(counts["pass"] == sum(counts.values()), f"every case passes ({counts}) {[f.get('message') for f in failed[:3]]}")
    check(model.mode == 0 and not model.busy(), "left stopped")
    check(model.reboots == 3, f"only the two power-on tests and the last one reboot ({model.reboots})")
    check(got["r128_cce_untouched", "7", "after a Type 0 packet"]["ran"] is False, "FREERUN needed: seen without it")
    check(got["r128_cce_freerun", "7-clear", "then set"]["ran"] is True, "FREERUN needed: seen once it's set")
    free = [[x["value"] for x in row] for row in got["r128_cce_fifo", "7", "free entries"]["value"]]
    check(free[0] == [0, 64, 64] and free[-1] == [56, 8, 8], f"FIFO fills to 8 entries short ({free[-1]})")
    check(got["r128_cce_window", "7-11f8", "after the packet"]["ran"] is True
          and got["r128_cce_window", "7-1200", "after the packet"]["ran"] is False, "window end found")
    bits = got["r128_cce_ucode", "pattern", "DATAH bits"]["value"]
    check(bits["stored"]["value"] == 0x1F and bits["always 0"]["value"] == 0xFFFFFFE0, "DATAH keeps 5 bits")

    model = Cce(needs_freerun=False)
    counts, _, got, _ = run(model)
    check(counts["pass"] == sum(counts.values()), f"FREERUN not needed: every case passes ({counts})")
    check(all(got["r128_cce_untouched", m, "after a Type 0 packet"]["ran"] for m in ("1", "7", "15")),
          "FREERUN not needed: seen in all three modes, PM4_MICRO_CNTL never written")

    counts, _, got, _ = run(Cce(pairs=True))
    check(counts["pass"] == sum(counts.values()), f"dwords taken in pairs: every case passes ({counts})")
    check(got["r128_cce_packets", "7-odd", "three dwords"]["ran"] is False
          and got["r128_cce_order", "even-only", "after the packet"]["ran"] is False, "dwords taken in pairs: seen")

    model = Cce(wedges=True)
    counts, _, _, _ = run(model)
    check(counts["crash"] and model.reboots > 3 and not counts["error"] and not counts["hang"],
          f"an engine a soft reset can't clear: reboots and carries on ({counts}, {model.reboots} reboots)")
    print(f"\n{failures} failure(s)")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
