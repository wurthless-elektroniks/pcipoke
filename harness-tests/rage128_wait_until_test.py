#!/usr/bin/env python3
"""device-tests/rage128_wait_until.py against a mock card with a raster, a command FIFO and
WAIT_UNTIL, with a made-up microcode image. It checks the suite's sequences (never more in a FIFO
than fits, no VRAM access, everything left stopped) and that cards that wait differently give
different results. It says nothing about the real card.

    python3 harness-tests/rage128_wait_until_test.py
"""
import json
import os
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import rage128_cce_pio_test as pt  # noqa: E402
import r128_ucode  # noqa: E402
from pcipoke import AgentError  # noqa: E402
from pcipoke.runner import Runner, load_tests  # noqa: E402

LINE_US, TOTAL = 31.78, 525
START = {0x208: 0x01DF020C, 0x224: 0, 0x228: 0, 0x218: 0}


class Card(pt.Cce):
    """The defaults are the real card's. latched: an edge stays seen while another condition is waited for. sticky:
    an edge before the wait counts. blank_flip: OFFSET_FLIP_CNTL clear flips in the last line, set at once; False:
    the other way round. stalls: WAIT_UNTIL holds the FIFO. counts: the line the frame counter counts at. passing: the
    window is entered and left by the line passing its ends, not by being between them. pauses: the agent loses the
    CPU for 4 ms in 8."""

    def __init__(self, latched=False, sticky=False, blank_flip=True, stalls=True, counts=524, running=True,
                 passing=True, pauses=True):
        self.passing, self.pauses, self.within = passing, pauses, False
        self.latched, self.sticky, self.blank_flip, self.stalls = latched, sticky, blank_flip, stalls
        self.counts, self.running, self.us = counts, running, 0.0
        super().__init__()

    def power_on(self):
        super().power_on()
        self.r.update(START)
        self.cmd, self.wait, self.seen, self.pending = [], 0, 0, False

    now = property(lambda self: int(self.us / LINE_US))
    line = property(lambda self: self.now % TOTAL)

    def inside(self):
        if self.passing:
            return self.within
        w = self.r[0x218]
        return w & 0x7FF <= self.line <= w >> 16 & 0x7FF

    def advance(self, us):
        end = self.us + us
        while self.now < int(end / LINE_US):
            was = self.inside()
            left = self.line == self.r[0x218] >> 16 & 0x7FF
            self.us = (self.now + 1) * LINE_US + 1e-6
            self.within = self.line == self.r[0x218] & 0x7FF or self.within and not left
            edges = (2 if self.inside() and not was else 0) | (4 if was and not self.inside() else 0)
            self.seen = edges | (self.seen if self.latched or self.sticky else 0)
            if self.pending and not self.r[0x224] >> 31 and (
                    bool(self.r[0x228] & 1 << 16) == self.blank_flip or self.line == TOTAL - 1):
                self.pending = False
            self.work()
        self.us = max(self.us, end)
        self.work()

    def work(self):
        """Run the command FIFO as far as WAIT_UNTIL lets it, refilling it from the CCE's."""
        while True:
            if self.wait:
                w = self.wait
                if (w & 6 & ~self.seen or w & 8 and not self.inside() or w & 1 and self.pending
                        or w & 0x400 and len(self.cmd) < (w >> 20 & 0x7F)):
                    if not self.refill():
                        return
                    continue
                self.wait = 0
            if self.cmd:
                off, v = self.cmd.pop(0)
                self.r[off] = v & 0x07F00FFF if off == 0x1720 else v
                if off == 0x1720:
                    self.wait = v if self.stalls else 0
                    if not self.sticky:
                        self.seen = 0
            elif not self.refill():
                return

    def refill(self):
        if self.mode != 7 or not self.r.get(0x7FC, 0) & pt.FREERUN or len(self.fifo) < 2 or len(self.cmd) >= 64:
            return False
        h, v = self.fifo[:2]
        self.fifo = self.fifo[2:]
        assert h >> 16 == 0
        if (h & 0x7FF) << 2 >= 0x1400:
            self.cmd.append(((h & 0x7FF) << 2, v))
        else:
            self.write((h & 0x7FF) << 2, v)
        return True

    def run(self):
        self.work()

    def busy(self):
        return bool(self.fifo or self.cmd or self.wait)

    def write(self, off, v):
        if off >= 0x1400:
            assert self.mode == 0, f"direct write to {off:#x} while the CCE has the engine"
            self.cmd.append((off, v))
            assert len(self.cmd) <= 64, "command FIFO overflow"
        elif off == 0xF0 and v & 1:
            self.cmd, self.wait = [], 0
            super().write(off, v)
        elif off == 0x224:
            self.r[off] = v & ~(1 << 30)
            self.pending = bool(v >> 31 or bool(self.r[0x228] & 1 << 16) != self.blank_flip)
        else:
            super().write(off, v)
        self.work()

    def read(self, off):
        frame = (self.now - self.counts) // TOTAL if self.running else 0
        return {0x210: self.line << 16, 0x214: frame, 0x5C: int(self.line >= 480),
                0x218: self.r[0x218] | self.inside() << 31, 0x224: self.r[0x224] | self.pending << 30,
                0x1740: 0x40 - len(self.cmd) | self.busy() << 31,
                0x7B8: pt.DEPTH[self.mode] - len(self.fifo) | self.busy() << 16}.get(off, super().read(off))


class Result:
    done, value = False, None


class Batch:
    """As the real one: nothing runs until the end, and nothing after an error."""

    def __init__(self, rig):
        self.rig, self.items = rig, []

    def __getattr__(self, name):
        def queue(*args, **kwargs):
            self.items.append((Result(), name, args, kwargs))
            return self.items[-1][0]
        return queue

    def __enter__(self):
        return self

    def __exit__(self, exc, *rest):
        for result, name, args, kwargs in self.items if exc is None else ():
            result.value = getattr(self.rig, name)(*args, **kwargs)
            result.done = True


class Rig(pt.Rig):
    """Every access takes a microsecond, or up to 4 ms if a pause gets in the way."""

    def step(self):
        phase = self.m.us % 8000
        self.m.advance(8001 - phase if self.m.pauses and phase > 4000 else 1)

    def read(self, addr, width=4):
        self.step()
        return super().read(addr, width)

    def write32(self, addr, value):
        self.step()
        super().write32(addr, value)

    def read32(self, addr):
        return self.read(addr)

    def batch(self):
        return Batch(self)

    def delay(self, us):
        self.m.advance(us)

    def poll(self, addr, mask, expect, timeout_us=100000, width=4):
        end = self.m.us + timeout_us
        while True:
            v = self.read(addr, width)
            if v & mask == expect:
                return v
            if self.m.us > end:
                raise AgentError(5, v, "POLL")
            self.m.advance(3)

    def read_block(self, *args, **kwargs):
        raise AssertionError("VRAM access")

    write_block = read_block


def run(model):
    res = tempfile.mkdtemp()
    runner = Runner(Rig(model), res, out=open(os.devnull, "w"))
    runner.boot_state = {runner.rig.info.devices[0].name: {"r128_init": {"ok": True}}}
    runner.booted_for = runner._boot_key(runner.rig.info)
    for t in load_tests([os.path.join(pt.ROOT, "device-tests", "rage128_wait_until.py")]):
        runner.run_test(t)
    runner.close()
    with open(os.path.join(res, "failures.jsonl")) as f:
        failed = {(r["test"], str(r["case"])): r.get("message") or r.get("check") for r in map(json.loads, f)}
    with open(os.path.join(res, "results.jsonl")) as f:
        got = {(r["test"], str(r["case"]), r["what"]): r["value"] for r in map(json.loads, f)}
    counts = {k: sum(v[k] for v in runner.summary.values())
              for k in ("pass", "fail", "error", "hang", "crash", "skip")}
    return failed, got, counts


def plain(v):
    """A logged value without the hex next to each number."""
    if isinstance(v, dict):
        return v["value"] if set(v) == {"value", "hex"} else {k: plain(x) for k, x in v.items()}
    return [plain(x) for x in v] if isinstance(v, list) else v


def main():
    path = os.path.join(tempfile.mkdtemp(), "ucode.bin")
    with open(path, "wb") as f:
        f.write(r128_ucode.pack(pt.made_up_image()))
    os.environ["PCIPOKE_R128_UCODE"] = path
    check = pt.check

    model = Card()
    failed, got, counts = run(model)
    check(counts["pass"] == sum(counts.values()),
          f"the real card's behaviour: every case passes ({counts}) {list(failed.items())[:4]}")
    check(model.reboots == 0 and model.mode == 0 and not model.busy(), "left stopped, no reboot")
    if "-v" in sys.argv:
        for k, v in got.items():
            print("   ", *k, str(plain(v))[:200])

    for what, model, case in [
            ("edges that stay seen", Card(latched=True), ("r128_wait_event", "cce-6-before")),
            ("an edge before the wait counting", Card(sticky=True), ("r128_wait_event", "cce-2-after")),
            ("no stall at all", Card(stalls=False), ("r128_wait_event", "direct-8-before")),
            ("OFFSET_FLIP_CNTL the other way round", Card(blank_flip=False), ("r128_flip", "0-visible-new")),
            ("a window compared with the line", Card(passing=False), ("r128_wait_window_move", "enter")),
            ("a frame counter that counts at line 0", Card(counts=0), ("r128_wait_raster", "None"))]:
        failed, _, _ = run(model)
        check(case in failed, f"{what}: found ({len(failed)} cases)")
    _, _, counts = run(Card(running=False))
    check(counts["skip"] == sum(counts.values()), f"a CRTC that isn't running: everything skipped ({counts})")
    print(f"\n{pt.failures} failure(s)")
    return 1 if pt.failures else 0


if __name__ == "__main__":
    sys.exit(main())
