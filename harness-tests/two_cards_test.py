#!/usr/bin/env python3
"""Several cards in one run, and tools/compare_cards.py, against mock cards (no agent needed).

    python3 harness-tests/two_cards_test.py
"""
import contextlib
import copy
import io
import json
import os
import re
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(ROOT, "client"))
sys.path.insert(0, os.path.join(ROOT, "tools"))
import compare_cards  # noqa: E402
import mach64_dump_test as dt  # noqa: E402
import rage2_fields_test as ft  # noqa: E402
from pcipoke import runner  # noqa: E402

failures = 0


def check(cond, what):
    global failures
    print(("ok   " if cond else "FAIL ") + what)
    if not cond:
        failures += 1


STRIDE = 0x10000000         # each card's apertures sit this much above the one before


class TwoCardRig(ft.Rig):
    """A II+DVD at 01:04.0 and a IIC PCI at 01:05.0, each with a model of its own; an access goes to the
    card whose aperture it falls in."""

    def __init__(self, models):
        super().__init__(models[0])
        self.models = list(models)
        self.host = "mock"
        first = self.info.devices[0]
        self.info.devices = []
        for i, (chip, rev) in enumerate(((0x4755, 0x9A), (0x4756, 0x7A))[:len(models)]):
            d = copy.deepcopy(first)
            d.bdf, d.device, d.revision = (1 << 8) | ((4 + i) << 3), chip, rev
            for bar in d.bars:
                bar.start += i * STRIDE if bar.size else 0
            self.info.devices.append(d)
        self.touched = [0] * len(models)
        self.boots = 1
        self.lose_after_reboot = None

    def pick(self, addr):
        i = (addr - dt.APER) // STRIDE
        self.m = self.models[i]
        self.touched[i] += 1
        return addr - i * STRIDE

    def read(self, addr, width=4):
        return super().read(self.pick(addr), width)

    def write(self, addr, value, width=4):
        super().write(self.pick(addr), value, width)

    def read_block(self, addr, length, width=4):
        return super().read_block(self.pick(addr), length, width)

    def write_block(self, addr, data, width=4):
        super().write_block(self.pick(addr), data, width)

    def reconnect(self):
        self.boots += 1
        self.info.boot_id = f"{self.boots:032x}"
        if self.lose_after_reboot is not None:
            self.info.devices = [d for d in self.info.devices if d.device != self.lose_after_reboot]
        return self.info

    def close(self):
        pass


BOOT = '''
def boot(rig, state):
    for d in rig.info.devices:
        state[d.name] = {"gu_init": {"ok": True, "vram_bytes": 4 << 20}, "bdf": d.name}
'''

TESTS = '''
import zlib
from pcipoke import RigLost
from pcipoke.testing import test

BOTH = dict(vendor=0x1002, device=(0x4755, 0x4756))
SETUPS = []
CRASHED = []

def setup(t):
    SETUPS.append((t.test.name, t.device and t.device.device))

@test(requires=BOTH, cases=range(3), seed=5)
def logs(t, case):
    iic = t.device.device == 0x4756
    t.result("random", t.rng.getrandbits(32))
    t.result("boot state", t.boot[t.device.name]["bdf"] == t.device.name)
    t.result("matching", len(t.devices))
    t.result("reg", {"STAT": 0x00800001 if iic else 0x00300001, "LIST": [1, 2, 3 + (iic and case == 2)]})
    t.result("extra", None, stuck=iic and case == 1)
    t.save("px.zlib", zlib.compress(bytes(64) if not iic or case else bytes(60) + b"abcd"))

@test(requires=dict(vendor=0x1002, device=0x4756))
def only_iic(t):
    t.result("x", 1)

@test
def no_card(t):
    t.check("no device", expected=None, actual=t.device)

@test(requires=BOTH, cases=range(2))
def fails_on_iic(t, case):
    t.check("value", expected=1, actual=2 if t.device.device == 0x4756 and case else 1)

@test(requires=BOTH, cases=range(2))
def crashes_once(t, case):
    if case == 1 and t.device.device == 0x4755 and not CRASHED:
        CRASHED.append(1)
        raise RigLost("mock: gone")
    t.result("alive", True)
'''

KNOWN = r'''
KNOWN = [
    dict(name="STAT count", why="a field", chips=(0x4755, 0x4756), test="logs", field=r"\.STAT", mask=0x03FF0000),
    dict(name="other chips", why="must not apply", chips=(0x4755, 0x5245), field=".*"),
    dict(name="stale", why="never shows", chips=(0x4755, 0x4756), test="logs", what="random"),
]
OTHER_TOOLS = {"elsewhere_.*": "tools/other.py"}
'''


def run_main(rig, *args):
    """runner.main() on a mock rig: (exit status, output)."""
    out = io.StringIO()
    saved, runner.Rig = runner.Rig, lambda host, port: rig
    try:
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
            try:
                code = runner.main([str(a) for a in args])
            except SystemExit as e:
                code = e.code
    finally:
        runner.Rig = saved
    return code, out.getvalue()


def compare(*args):
    out = io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
        try:
            code = compare_cards.main([str(a) for a in args])
        except SystemExit as e:
            code = e.code
    return code, out.getvalue()


def rows(path):
    with open(path) as f:
        return [json.loads(line) for line in f]


def models(n=2):
    return [ft.Model() for _ in range(n)]


def test_runner(tmp):
    suite = os.path.join(tmp, "suite")
    os.makedirs(suite)
    for name, text in (("cases.py", TESTS), ("_boot.py", BOOT)):
        with open(os.path.join(suite, name), "w") as f:
            f.write(text)
    a, b = "1002-4755_01-04.0", "1002-4756_01-05.0"

    rig = TwoCardRig(models())
    run = os.path.join(tmp, "both")
    code, out = run_main(rig, suite, "--results", run)
    top = json.load(open(os.path.join(run, "summary.json")))
    sa, sb = (json.load(open(os.path.join(run, c, "summary.json"))) for c in (a, b))
    check(list(top["cards"]) == [a, b] and top["cards"][b].startswith("01:05.0 1002:4756"), "a directory per card, named in summary.json")
    check(top["tests"]["logs"]["pass"] == 6 and sa["tests"]["logs"]["pass"] == sb["tests"]["logs"]["pass"] == 3,
          "each case ran on both cards; the run's summary adds them up")
    check("only_iic" in sb["tests"] and "only_iic" not in sa["tests"], "a test for one card runs on that one only")
    check(top["tests"]["no_card"]["pass"] == 1 and "no_card" not in sa["tests"], "a test without requires= runs once, for no card")
    ra, rb = rows(os.path.join(run, a, "results.jsonl")), rows(os.path.join(run, b, "results.jsonl"))
    check(all("4755" in r["device"] for r in ra) and all("4756" in r["device"] for r in rb), "each card's results in its own directory")

    def values(rs, what):
        return [r["value"] for r in rs if r["test"] == "logs" and r["what"] == what]
    check(values(ra, "random") == values(rb, "random") and len({v["value"] for v in values(ra, "random")}) == 3,
          "both cards get the same random inputs")
    check(all(values(ra + rb, "boot state")) and all(v["value"] == 2 for v in values(ra + rb, "matching")),
          "t.boot has each card's state; t.devices has both cards")
    pa, pb = (open(os.path.join(run, c, "files", "logs_0_px.zlib"), "rb").read() for c in (a, b))
    check(pa != pb, "saved files with the same name don't overwrite each other")
    fa, fb = rows(os.path.join(run, a, "failures.jsonl")), rows(os.path.join(run, b, "failures.jsonl"))
    check([r["test"] for r in fb] == ["fails_on_iic"] and code == 1, "a failure is logged for the card it happened on")
    check([r["outcome"] for r in fa] == ["crash"] and rig.boots == 2 and top["boot_runs"] == 2
          and sb["tests"]["crashes_once"]["pass"] == 2, "a crash on one card: rig recovered, set up again, the other card tested")
    check(rows(os.path.join(run, "failures.jsonl")) == [] and not os.path.exists(os.path.join(run, "results.jsonl")),
          "nothing about one card in the run's own files")
    check(top["results_logged"] == sa["results_logged"] + sb["results_logged"] == len(ra) + len(rb), "results counted")
    check("2 cards, results in" in out and "compare_cards.py" in out and re.search(r"logs +1002:4756 at 01:05.0 +3 pass", out),
          "console names the cards")
    setups = sys.modules[[k for k in sys.modules if k.startswith("pcipoke_tests_") and k.endswith("_cases")][-1]].SETUPS
    check(("logs", 0x4755) in setups and ("logs", 0x4756) in setups, "setup() runs for each card")

    # One card picked, or only one fitted: results as they always were
    for args, label in ((["--card", "4756"], "device ID"), (["--card", "1002:4756"], "vendor:device"),
                        (["--card", "01:05.0"], "slot")):
        one = os.path.join(tmp, "one-" + label.replace(":", "-"))
        code, out = run_main(TwoCardRig(models()), suite, "--only", "logs", "--results", one, *args)
        s = json.load(open(os.path.join(one, "summary.json")))
        r = rows(os.path.join(one, "results.jsonl"))
        check(code == 0 and "cards" not in s and s["tests"]["logs"]["pass"] == 3 and all("4756" in x["device"] for x in r)
              and sorted(os.listdir(one)) == ["failures.jsonl", "files", "results.jsonl", "summary.json"],
              f"--card by {label}: that card only, plain results directory")
    single = os.path.join(tmp, "single")
    code, out = run_main(TwoCardRig(models(1)), suite, "--only", "logs", "--results", single)
    check(code == 0 and sorted(os.listdir(single)) == ["failures.jsonl", "files", "results.jsonl", "summary.json"]
          and re.search(r"^logs +3 pass$", out, re.M), "one card fitted: plain results directory, plain console lines")
    code, out = run_main(TwoCardRig(models()), suite, "--card", "5245", "--results", os.path.join(tmp, "none"))
    check(code == 2 and "no such device" in out and "1002:4755 at 01:04.0" in out and not os.path.exists(os.path.join(tmp, "none")),
          "--card that isn't fitted: refused, naming what is")
    code, out = run_main(TwoCardRig(models()), suite, "--record", "--results", os.path.join(tmp, "rec"))
    check(code == 2 and "one card at a time" in out, "--record with two matching cards: refused")

    rig = TwoCardRig(models())
    rig.lose_after_reboot = 0x4756
    lost = os.path.join(tmp, "lost")
    run_main(rig, suite, "--only", "crashes_once", "--results", lost)
    f = rows(os.path.join(lost, b, "failures.jsonl"))
    check(len(f) == 1 and f[0]["outcome"] == "error" and "no longer on the bus" in f[0]["message"], "a card gone after a reboot is an error")
    return run, a, b


def test_real_suite(tmp):
    """A real suite on two model cards that differ in one thing: how wide the 2D scissors are."""
    wide = ft.Model({"2d": 14, "3d": 13, "scaler": None})
    rig = TwoCardRig([ft.Model(), wide])
    hook = os.path.join(tmp, "bootdir")
    os.makedirs(hook)
    run = os.path.join(tmp, "real")
    # the real _boot.py would try to bring the mocks up: put the bring-up's record in place instead
    saved = runner.load_boot_hooks
    runner.load_boot_hooks = lambda paths: [("_boot.py", lambda r, state: state.update(
        {d.name: {"gu_init": {"ok": True, "vram_bytes": 4 << 20}} for d in r.info.devices}))]
    try:
        code, out = run_main(rig, os.path.join(ROOT, "device-tests", "rage2_fields.py"), "--results", run,
                             "--only", "rage2_scissor_2d", "--only", "rage2_scissor_3d")
    finally:
        runner.load_boot_hooks = saved
    check(code == 0 and all(rig.touched), "rage2_fields.py ran on both model cards")
    code, out = compare(run)
    tsv = open(os.path.join(run, "diff-1002-4755_01-04.0-1002-4756_01-05.0", "report.tsv")).read().splitlines()[1:]
    hit = {line.split("\t")[0] for line in tsv if "\tdrawn\t" in line}
    check(code == 1 and hit == {"rage2_scissor_2d"}, f"the comparison finds the one engine that differs ({hit})")


def test_compare(tmp, run, a, b):
    known = os.path.join(tmp, "known.py")
    with open(known, "w") as f:
        f.write(KNOWN)
    code, out = compare(run, "--known", known)
    new = out[out.index("New differences"):out.index("Known differences\n")]
    check(code == 1 and "logs: reg .LIST[]" in new and "2: A 3, B 4" in new, "a differing value: named with its case and both values")
    check("4 of 64 bytes differ, first at 0x3c" in new, "a differing file: compared unpacked")
    check("logs: extra stuck" in new and "1: A False, B True" in new, "a differing extra field")
    check(".STAT" not in new and "STAT count: 3 cases of logs" in out, "a known difference is listed apart")
    check("other chips" not in out, "a rule for other chips doesn't apply")
    check("(out of date?)\n  stale" in out, "a rule that never showed is mentioned")
    check("only_iic: ran on B only" in new, "a test that ran on one card")
    check("fails_on_iic[1]: A ok, B fail" in new and "crashes_once[1]: A crash, B ok" in new, "different outcomes")
    check(re.search(r"^  logs +3 +0 +0 +3 ", out, re.M), "cases counted")
    code, out = compare(run, "--known", known, "--test", "logs", "--no-known")
    check(".STAT" in out[out.index("New differences"):] and "fails_on_iic" not in out, "--no-known and --test")

    code, out = compare(os.path.join(run, a), os.path.join(run, a), "--known", known, "--out", os.path.join(tmp, "same"))
    check(code == 0 and "No new differences" in out, "a run against itself: no differences, exit status 0")
    code, out = compare(os.path.join(run, a), os.path.join(run, b), "--known", known, "--test", "logs")
    check(code == 1 and os.path.exists(os.path.join(run, b, "diff-both-" + a, "summary.txt")), "two card directories by name")
    one = os.path.join(tmp, "one-slot")
    code, out = compare(f"{os.path.join(run, b)},{one}", one, "--known", known, "--test", "logs", "--out", os.path.join(tmp, "list"))
    check(code == 0, "a comma-separated list on one side: the later run's cases count")
    for args, text, what in (((one,), "doesn't have results for several cards", "one plain run"),
                             ((run, one), "name one", "a run with several cards as one side"),
                             ((os.path.join(tmp, "nothing"), one), "no such directory", "a missing run")):
        code, out = compare(*args)
        check(code == 2 and text in out, f"{what}: refused with a reason")

    # Tests with a comparison of their own
    for side in ("ea", "eb"):
        d = os.path.join(tmp, side)
        os.makedirs(d)
        with open(os.path.join(d, "results.jsonl"), "w") as f:
            f.write(json.dumps({"test": "elsewhere_x", "case": None, "device": "01:04.0 1002:4755 rev 9a class 030000",
                                "what": "v", "value": side}) + "\n")
    code, out = compare(os.path.join(tmp, "ea"), os.path.join(tmp, "eb"), "--known", known)
    check(code == 0 and "elsewhere_x: use tools/other.py" in out, "a test with its own comparison tool is pointed there")

    rules, other = compare_cards.load_known(os.path.join(ROOT, "device-tests", "_card_diffs.py"))
    check(len(rules) > 5 and other, "device-tests/_card_diffs.py loads")


def main():
    tmp = tempfile.mkdtemp()
    where = test_runner(tmp)
    test_compare(tmp, *where)
    test_real_suite(tmp)
    print(f"\n{failures} failure(s)")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
