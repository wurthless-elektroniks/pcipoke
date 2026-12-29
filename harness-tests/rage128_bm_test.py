#!/usr/bin/env python3
"""device-tests/rage128_bm.py against a mock card that fetches from a mock PC memory, with a made-up microcode image.
It checks the suite's sequences (nothing outside the reserved memory touched, bus mastering off at the end and never on
with a table that leads elsewhere) and that cards that behave differently give different results. It says nothing about
the real card.

    python3 harness-tests/rage128_bm_test.py [-v]
"""
import json
import os
import random
import struct
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import rage128_cce_pio_test as pt  # noqa: E402
import r128_ucode  # noqa: E402
from rage128_wait_until_test import Batch, plain  # noqa: E402
from pcipoke import AgentError  # noqa: E402
from pcipoke.runner import Runner, load_tests  # noqa: E402

SUITE = os.path.join(pt.ROOT, "device-tests", "rage128_bm.py")
BASE, SIZE, VRAM = 0x01800000, 0x800000, 8 << 20


class Card(pt.Cce):
    """vram_fetch: offsets below 32 MB are VRAM for the CCE. tlb: a translation is kept until PCI_GART_PAGE is written.
    count_bits: of a descriptor's byte count. draws_raw: 2D drawing at 32 MB isn't translated. pointer_raw: nor is
    where the read pointer goes, ever.
    far: pages past 4 MB work. up: GUI DMA copies up with bit 0 clear."""

    def __init__(self, vram_fetch=False, tlb=False, count_bits=21, pointer_raw=False, far=True, up=True, draws_raw=False):
        self.vram_fetch, self.tlb, self.count_bits, self.pointer_raw = vram_fetch, tlb, count_bits, pointer_raw
        self.far, self.up, self.draws_raw = far, up, draws_raw
        self.memory = bytearray(SIZE)
        self.stray = {}                 # writes outside the reserved memory
        self.kept, self.us, self.dma_until = {}, 0.0, 0.0
        self.command = 3
        super().__init__()

    def power_on(self):
        super().power_on()
        self.vram = bytearray(VRAM)
        self.r.update({0x30: 0x7033A340, 0x17C: 1, 0xA18: 0xFF, 0x208: 0x01DF020C, 0x7FC: pt.FREERUN})
        self.waiting = None

    # the PC's memory
    def bus_read(self, address):
        assert self.command & 4 and not self.r[0x30] & 0x40, "fetch with bus mastering off"
        assert BASE <= address < BASE + SIZE, f"the card reads {address:#x}"
        return struct.unpack_from("<I", self.memory, address - BASE)[0]

    def bus_write(self, address, data):
        assert self.command & 4 and not self.r[0x30] & 0x40, "write with bus mastering off"
        if BASE <= address and address + len(data) <= BASE + SIZE:
            self.memory[address - BASE:address - BASE + len(data)] = data
        else:
            self.stray[address] = data

    def translate(self, address):
        page = (address & 0x1FFFFFF) >> 12
        if not self.far:
            page &= 1023
        entry = self.kept.get(page) if self.tlb else None
        if entry is None:
            entry = self.kept[page] = self.bus_read((self.r[0x17C] & ~0xFFF) + 4 * page) & ~0xFFF
        return entry | address & 0xFFF

    def fetch(self, address):
        if self.vram_fetch and address < 1 << 25:
            return struct.unpack_from("<I", self.vram, address)[0]
        return self.bus_read(self.translate(address & ~3))

    def indirect(self, length):
        """In place, as one more burst at the front of the FIFO. Waits while BUS_MASTER_DIS is set."""
        if self.r[0x30] & 0x40:
            self.waiting = length
            return
        words = [self.fetch(self.r[0x738] + 4 * i) for i in range(length)]
        self.fifo = words + self.fifo

    def engine(self, off, v):
        if off == 0x73C:
            self.indirect(v)
        elif off < 0x1000:
            self.r[off] = v
        else:
            super().engine(off, v)
            if off == 0x1598:
                self.rectangle(v >> 16, v & 0xFFFF)

    def card_bytes(self, address, length):
        """The card's memory: VRAM, or the PC's through the GART."""
        if address < 1 << 25:
            return bytes(self.vram[address:address + length])
        return b"".join(struct.pack("<I", self.bus_read(self.translate(a))) for a in range(address, address + length, 4))

    def rectangle(self, w, h):
        """A 32 bpp copy or solid fill."""
        source, target = ((self.r[reg] & 0x1FFFFF) << 5 for reg in (0x1428, 0x142C)) if 0x1428 in self.r else (0, 0)
        target = (self.r[0x142C] & 0x1FFFFF) << 5
        pitch = (self.r[0x142C] >> 21) * 32
        for y in range(h):
            row = struct.pack("<I", self.r[0x147C]) * w
            if self.r[0x146C] >> 16 & 0xFF == 0xCC:
                row = self.card_bytes(source + y * pitch, 4 * w)
            for x in range(0, 4 * w, 4):
                at = target + y * pitch + x
                if at < 1 << 25:
                    self.vram[at:at + 4] = row[x:x + 4]
                else:
                    self.bus_write(at if self.draws_raw else self.translate(at), row[x:x + 4])

    def run(self):
        """The base's, with the packets it doesn't know: a NOP, and triangles, whose picture is just made from their
        vertices."""
        if self.mode not in (1, 3, 5, 7, 15) or not self.r.get(0x7FC, 0) & pt.FREERUN:
            return
        while self.fifo:
            h = self.fifo[0]
            n = (h >> 16 & 0x3FFF) + 1
            if h >> 30 != 3:
                count = 0 if h >> 30 == 2 else 2 if h >> 30 == 1 else n
                rest, self.fifo = self.fifo[count + 1:], self.fifo[:count + 1]
                left = len(self.fifo)
                if left <= count:
                    return
                super().run()
                self.fifo += rest
                continue
            if len(self.fifo) <= n:
                return
            data, self.fifo = self.fifo[1:n + 1], self.fifo[n + 1:]
            if h >> 8 & 0xFF == 0x25:
                self.triangles(data[2:])
            elif h >> 8 & 0xFF == 0x23:
                address, _, fmt, cntl = data[:4]
                size = 3 + sum(k for i, k in enumerate((1, 3, 1, 1, 3, 1, 1, 2, 2, 1)) if fmt >> i & 1)
                order = range(cntl >> 16)
                if cntl >> 4 & 3 == 1:
                    order = [i for d in data[4:] for i in (d & 0xFFFF, d >> 16)][:cntl >> 16]
                self.triangles([self.fetch(address + 4 * (i * size + k)) for i in order for k in range(size)])

    def push(self, off, v):
        """The CCE takes a packet's dwords as they come, so one that isn't complete takes no room."""
        self.fifo.append(v)
        self.run()

    def triangles(self, vertices):
        texture = self.card_bytes(self.r[0x1CBC] & 0x3FFFFFF, 16384) if self.r.get(0x1C9C, 0) & 16 else b""
        self.vram[:4096] = random.Random(repr((vertices, texture))).randbytes(4096)

    def write(self, off, v):
        if off == 0x73C and self.mode:
            self.indirect(v)
            self.run()
        elif off == 0x714:
            self.r[off] = v
            self.ring()
        elif off == 0xA50:
            self.gui(v)
        elif off == 0x44:
            self.eol = self.eol and not v >> 16 & 1
        elif off == 0x17C:
            self.kept = {}
            self.r[off] = v & ~0xFFE
        elif off == 0x30:
            self.r[off] = v
            if self.waiting and not v & 0x40:
                length, self.waiting = self.waiting, None
                self.indirect(length)
                self.run()
        else:
            super().write(off, v)

    def ring(self):
        if self.mode not in (2, 4, 6, 8) or not self.r[0x7FC] & pt.FREERUN:
            return
        size = 2 << (self.r[0x704] & 0x1F)
        rptr, words = self.r[0x710], []
        while rptr != self.r[0x714]:
            words.append(self.fetch(self.r[0x700] + 4 * rptr))
            rptr = (rptr + 1) % size
        self.r[0x710] = rptr
        self.fifo += words
        self.drain()
        if not self.r[0x704] >> 27 & 1:
            raw = self.pointer_raw or self.r[0xA18] >> 21 & 1
            self.bus_write(self.r[0x70C] if raw else self.translate(self.r[0x70C]), struct.pack("<I", rptr))

    def drain(self):
        mode = self.r[0x704]
        self.r[0x704] = 1 << 28
        self.run()
        self.r[0x704] = mode

    eol = False

    def gui(self, v):
        table = v & ~0xF
        while True:
            fb, system, command, _ = (self.bus_read(table + 4 * i) for i in range(4))
            count = command & (1 << self.count_bits) - 1
            self.dma_until = max(self.us, self.dma_until) + count / 100
            if v & 1:
                self.bus_write(system, bytes(self.vram[fb:fb + count]))
            elif self.up:
                self.vram[fb:fb + count] = self.memory[system - BASE:system - BASE + count]
            table += 16
            if command >> 31:
                self.eol = True
                return

    def read(self, off):
        line = int(self.us / 31.78)
        return {0xA10: 0x802222 | (self.us < self.dma_until) << 27, 0x44: self.eol << 16,
                0x7B8: pt.DEPTH[self.mode] | self.busy() << 16, 0x210: line % 525 << 16,
                0x214: (line + 1) // 525, 0x7F0: self.r.get(0x700, 0) + 4 * self.r.get(0x710, 0)}.get(off, super().read(off))


class Rig(pt.Rig):
    def __init__(self, model):
        super().__init__(model)
        self.info.dma = (BASE, SIZE)
        self.pc = {}

    def cfg_read(self, bdf, off, width=4):
        return self.m.command if off == 4 else 0

    def cfg_write(self, bdf, off, value, width=4):
        assert off == 4
        self.m.command = value

    def read(self, addr, width=4):
        self.m.us += 1
        if addr < pt.VRAM_BASE:
            if BASE <= addr < BASE + SIZE:
                return struct.unpack_from("<I", self.m.memory, addr - BASE)[0]
            return self.pc.get(addr, 0)
        return super().read(addr, width)

    def read32(self, addr):
        return self.read(addr)

    def write32(self, addr, value):
        self.m.us += 1
        if addr < pt.VRAM_BASE:
            assert BASE <= addr < BASE + SIZE, f"the PC's memory at {addr:#x} written"
            struct.pack_into("<I", self.m.memory, addr - BASE, value)
        else:
            super().write32(addr, value)

    def write_block(self, addr, data, width=4):
        if addr < pt.VRAM_BASE:
            assert BASE <= addr and addr + len(data) <= BASE + SIZE, f"the PC's memory at {addr:#x} written"
            self.m.memory[addr - BASE:addr - BASE + len(data)] = data
        else:
            at = addr - pt.VRAM_BASE
            assert not self.m.busy() and at + len(data) <= VRAM
            self.m.vram[at:at + len(data)] = data

    def read_block(self, addr, length, width=4):
        if addr < pt.VRAM_BASE:
            assert BASE <= addr and addr + length <= BASE + SIZE
            return bytes(self.m.memory[addr - BASE:addr - BASE + length])
        assert not self.m.busy()
        return bytes(self.m.vram[addr - pt.VRAM_BASE:addr - pt.VRAM_BASE + length])

    def batch(self):
        return Batch(self)

    def delay(self, us):
        self.m.us += us

    def poll(self, addr, mask, expect, timeout_us=100000, width=4):
        end = self.m.us + timeout_us
        while True:
            v = self.read(addr, width)
            if v & mask == expect:
                return v
            if self.m.us > end:
                raise AgentError(5, v, "POLL")
            self.m.us += 5


def run(model, memory=True):
    res = tempfile.mkdtemp()
    rig = Rig(model)
    if not memory:
        rig.info.dma = None
    runner = Runner(rig, res, out=open(os.devnull, "w"))
    runner.boot_state = {rig.info.devices[0].name: {"r128_init": {"ok": True}}}
    runner.booted_for = runner._boot_key(rig.info)
    for t in load_tests([SUITE]):
        runner.run_test(t)
    runner.close()
    with open(os.path.join(res, "failures.jsonl")) as f:
        failed = {(r["test"][8:], str(r["case"])): r.get("traceback") or r.get("message") or r.get("check")
                  for r in map(json.loads, f)}
    got = {}
    if os.path.exists(os.path.join(res, "results.jsonl")):
        with open(os.path.join(res, "results.jsonl")) as f:
            for r in map(json.loads, f):
                got[r["test"][8:], str(r["case"]), r["what"]] = {k: plain(v) for k, v in r.items()}
    counts = {k: sum(v[k] for v in runner.summary.values()) for k in ("pass", "fail", "error", "hang", "crash", "skip")}
    return failed, got, counts


def main():
    path = os.path.join(tempfile.mkdtemp(), "ucode.bin")
    with open(path, "wb") as f:
        f.write(r128_ucode.pack(pt.made_up_image()))
    os.environ["PCIPOKE_R128_UCODE"] = path
    check = pt.check

    model = Card()
    failed, got, counts = run(model)
    check(counts["skip"] == 1 and counts["pass"] == sum(counts.values()) - 1,
          f"every case but the texture's passes ({counts})")
    for k, v in failed.items():
        print("    ", *k, str(v)[-700:])
    if "-v" in sys.argv:
        for k, v in got.items():
            hidden = ("test", "case", "what", "time", "device", "file")
            print("   ", *k, str({a: b for a, b in v.items() if a not in hidden})[:260])
    check(model.reboots == 0 and model.command == 3 and model.r[0x30] & 0x40 and model.r[0x17C] == 1 and not model.mode,
          "no reboot, bus mastering and the CCE off")
    check(not model.stray, f"the card wrote nowhere else {model.stray}")
    base = got

    for what, model, key, field in [
            ("fetching from VRAM below 32 MB", Card(vram_fetch=True), ("indirect", "vram", "ran"), "value"),
            ("a translation that's kept", Card(tlb=True), ("gart", "drop-page", "page used"), "value"),
            ("vertices from VRAM", Card(vram_fetch=True), ("3d", "low-pm4", "read from"), "value"),
            ("a GART of 4 MB", Card(far=False), ("gart", "far", "page reached"), "value"),
            ("no copying up", Card(up=False), ("gui", "to-vram", "VRAM"), "value"),
            ("a 12-bit count", Card(count_bits=12), ("gui", "size-8192", "memory"), "value")]:
        _, got, _ = run(model)
        check(got[key][field] != base[key][field], f"{what}: a different result")
    model = Card(count_bits=23)
    failed, _, counts = run(model)
    for k, v in failed.items():
        print("    ", *k, str(v)[-500:])
    check(not model.stray and counts["skip"] == 8, f"a longer count: the higher bits are left alone ({counts})")
    model = Card(pointer_raw=True)
    run(model)
    check(list(model.stray.values()) == [bytes(4)], "a read pointer that isn't translated only writes a zero over a zero")
    model = Card(draws_raw=True)
    _, _, counts = run(model)
    check(list(model.stray.values()) == [bytes(4)], f"drawing that isn't translated: one zero over a zero ({counts})")
    _, _, counts = run(Card(), memory=False)
    check(counts["skip"] == sum(counts.values()), f"without reserved memory everything is skipped ({counts})")
    print(f"\n{pt.failures} failure(s)")
    return 1 if pt.failures else 0


if __name__ == "__main__":
    sys.exit(main())
