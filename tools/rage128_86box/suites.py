#!/usr/bin/env python3
"""Runs device-tests/rage128_3d_SUITE.py with 86Box as the card, and leaves a results directory like pcipoke-test's.

    ./suites.py HARNESS OUT SUITE...          suites: tri geom stencil depth tex pipe

The mock card of harness-tests takes the registers and the microcode's place; everything it's sent goes to the harness (harness.c), which draws. compare.py compares the pictures with a card's.
A failed check only says that 86Box isn't the card. The first three are printed.
"""
import array
import json
import os
import subprocess
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path[:0] = [os.path.join(ROOT, d) for d in ("harness-tests", "client", "tools")]
import r128_ucode  # noqa: E402
import rage128_3d_geom_test as geom  # noqa: E402
import rage128_cce_pio_test as pt  # noqa: E402
from pcipoke.runner import Runner, load_tests  # noqa: E402

VRAM = 1 << 20
REGISTER, PACKET = 1, 3         # harness.c's codes


class Card(geom.tri.Card):
    def __init__(self, exe, tmp):
        self.exe, self.file = exe, os.path.join(tmp, "ops")
        self.log, self.pending = [], False
        super().__init__()

    def write(self, off, v):
        if off == 0xF0 and v & 1:               # a soft reset of the engine
            self.flush()
            self.log = []
        if off >= 0x1400:
            self.log.append((REGISTER, off, v))
        super().write(off, v)

    def engine(self, off, v):
        self.log.append((REGISTER, off, v))
        if off not in (0x1968, 0x196C):         # the palette, which the mock doesn't know
            super().engine(off, v)

    def packet(self, op, payload):
        if op != 0x25:
            self.flush()
            return super().packet(op, payload)
        self.log.append((PACKET, *payload))
        self.pending = True

    def flush(self):
        """Draw what has come in. The registers stay in the log: the harness starts from nothing each time."""
        if not self.pending:
            return
        words = array.array("I", [VRAM])
        words.frombytes(bytes(self.vram[:VRAM]))
        words.extend([0] * (2048 + 256))
        for code, *data in self.log:
            words.extend([code, len(data)])
            words.extend(v & 0xFFFFFFFF for v in data)
        with open(self.file + ".in", "wb") as f:
            f.write(words.tobytes())
        subprocess.run([self.exe, self.file + ".in", self.file + ".out"], check=True, stdout=subprocess.DEVNULL)
        with open(self.file + ".out", "rb") as f:
            self.vram[:VRAM] = f.read()
        self.log = [op for op in self.log if op[0] == REGISTER]
        self.pending = False


class Rig(pt.Rig):
    def read_block(self, addr, count, width=4):
        self.m.flush()
        return super().read_block(addr, count, width)


def main():
    if len(sys.argv) < 4:
        sys.exit(__doc__)
    exe, out = [os.path.abspath(p) for p in sys.argv[1:3]]
    os.makedirs(out, exist_ok=True)
    with tempfile.TemporaryDirectory() as tmp:
        ucode = os.path.join(tmp, "ucode.bin")
        with open(ucode, "wb") as f:
            f.write(r128_ucode.pack(pt.made_up_image()))
        os.environ["PCIPOKE_R128_UCODE"] = ucode
        card = Card(exe, tmp)
        runner = Runner(Rig(card), out, out=open(os.devnull, "w"))
        runner.boot_state = {runner.rig.info.devices[0].name: {"r128_init": {"ok": True}}}
        runner.booted_for = runner._boot_key(runner.rig.info)
        for suite in sys.argv[3:]:
            for t in load_tests([os.path.join(ROOT, "device-tests", f"rage128_3d_{suite}.py")]):
                card.geom = card.tex = card.mod = t.module
                card.suite = getattr(t.module, "S", t.module)
                runner.run_test(t)
        runner.close()
    for name, counts in runner.summary.items():
        print(f"{name:24}", ", ".join(f"{n} {what}" for what, n in counts.items() if n))
    with open(os.path.join(out, "failures.jsonl")) as f:
        for line in list(f)[:3]:
            r = json.loads(line)
            print("   ", r["test"], r["case"], r["check"], "expected", str(r["expected"])[:80], "got", str(r["actual"])[:80])


if __name__ == "__main__":
    main()
