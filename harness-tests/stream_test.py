#!/usr/bin/env python3
"""Tests for recording (./pcipoke-test --record), the stream reader and
tools/compare.py, against a fake-mode agent it starts itself. The MAME side
is synthesised from the recording (no MAME or Lua needed); the Lua replayer
itself isn't covered here.

    python3 harness-tests/stream_test.py
"""
import io
import json
import os
import socket
import subprocess
import sys
import tempfile
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "client"))
sys.path.insert(0, os.path.join(ROOT, "tools"))
from pcipoke.runner import main  # noqa: E402
from pcipoke.stream import READ_KINDS, read_stream  # noqa: E402
import compare  # noqa: E402

AGENT = os.path.join(ROOT, "agent", "pcipoke-agent")
failures = 0


def check(cond, what):
    global failures
    print(("ok   " if cond else "FAIL ") + what)
    if not cond:
        failures += 1


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def start_agent(port):
    proc = subprocess.Popen([AGENT, "-F", "-p", str(port)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    for _ in range(50):
        try:
            socket.create_connection(("127.0.0.1", port), timeout=0.2).close()
            return proc
        except OSError:
            time.sleep(0.05)
    raise RuntimeError("agent didn't start")


# The fake agent's RAGE II has BAR0 at 0x02000000 (16 MB of fake memory); the
# DMA region at 0x01800000 lies outside every BAR.
TESTS = '''
from pcipoke.testing import test
from pcipoke import AgentError

FB = 0x02000000

def setup(t):
    t.rig.write32(FB + 0x100, 0x11)

@test(cases=["a b", 2])
def mixed(t, case):
    t.rig.write32(FB, 0xdeadbeef)
    t.check("r", expected=0xdeadbeef, actual=t.rig.read32(FB))
    with t.rig.batch() as b:
        b.write16(FB + 0x10, 0x1234)
        b.read8(FB + 0x11)
        b.poll(FB + 0x10, 0xffff, 0x1234, 1000)
        b.delay(5)
        b.write_block(FB + 0x1000, bytes(range(64)))
    t.stream_note("image", format="rgb565", pitch=16)
    t.rig.read_rect(FB + 0x1000, 16, 32, 2)
    t.rig.cfg_read("00:0a.0", 0, 4)
    t.rig.read32(0x01800000)
    try:
        t.rig.poll(FB, 0xffffffff, 1, 2000)
    except AgentError:
        pass
    try:
        t.rig.read32(0xfffffff0)
    except AgentError:
        pass
'''


def synthesise_mame(run, change_line=None, change_block=None):
    """mame.txt/mame.bin as a replay identical to the rig would produce, with
    one value (change_line) and one block byte (change_block) altered."""
    _, _, ops = read_stream(os.path.join(run, "stream.txt"))
    rig_bin = open(os.path.join(run, "stream.bin"), "rb").read()
    out, binout = ["# synthetic"], bytearray()
    for op in ops:
        if op.kind not in READ_KINDS or op.error:
            continue
        a = op.args
        if a.get("bdf") == "-":
            out.append(f"{op.line} skip unmapped")
        elif op.kind == "br":
            data = bytearray(rig_bin[a["binoff"]:a["binoff"] + a["row_bytes"] * a["rows"]])
            if op.line == change_block:
                data[3] ^= 0xFF
            out.append(f"{op.line} b {len(binout):x} {len(data):x}")
            binout += data
        elif op.kind == "p":
            out.append(f"{op.line} {a['value']:x} {a['ok']}")
        else:
            v = a["value"] ^ (0x100 if op.line == change_line else 0)
            out.append(f"{op.line} {v:x}")
    with open(os.path.join(run, "mame.txt"), "w") as f:
        f.write("\n".join(out) + "\n")
    with open(os.path.join(run, "mame.bin"), "wb") as f:
        f.write(binout)


def main_test():
    port = free_port()
    agent = start_agent(port)
    tmp = tempfile.mkdtemp(prefix="pcipoke-stream-")
    try:
        tests = os.path.join(tmp, "rec_tests.py")
        with open(tests, "w") as f:
            f.write(TESTS)
        run = os.path.join(tmp, "run")
        quiet = io.StringIO()
        old = sys.stdout
        sys.stdout = quiet
        try:
            status = main([tests, "--host", "127.0.0.1", "--port", str(port), "--no-boot", "--record",
                           "--results", run])
        finally:
            sys.stdout = old
        check(status == 0, "recorded run passes")
        check(json.load(open(os.path.join(run, "summary.json")))["recorded"] is True, "summary says recorded")

        header, devices, ops = read_stream(os.path.join(run, "stream.txt"))
        check(header.get("version") == 1, "stream version 1")
        check(devices.get("00:0a.0", (0, 0))[:2] == (0x1002, 0x4755), "dev line for the fake RAGE II")
        kinds = [op.kind for op in ops]
        for k in ("w", "r", "p", "d", "bw", "br", "cr", "note"):
            check(k in kinds, f"op {k} recorded")
        sections = {op.section for op in ops}
        check(("setup", "mixed", None) in sections, "setup section")
        check(("case", "mixed", "a b") in sections, "case id with a space survives quoting")
        check(("case", "mixed", "2") in sections, "second case section")
        first = next(op for op in ops if op.kind == "w" and op.section[0] == "case")
        check((first.args["bdf"], first.args["bar"], first.args["off"], first.args["width"], first.args["value"])
              == ("00:0a.0", 0, 0, 4, 0xdeadbeef), "write recorded BAR-relative")
        sub = next(op for op in ops if op.kind == "r" and op.args["width"] == 1)
        check(sub.args["off"] == 0x11 and sub.args["value"] == 0x12, "byte read inside a batch")
        polls = [op for op in ops if op.kind == "p"]
        check(polls[0].args["ok"] == 1 and polls[1].args["ok"] == 0 and polls[1].args["value"] == 0xdeadbeef,
              "poll met / timed out with the last value")
        br = next(op for op in ops if op.kind == "br")
        check((br.args["row_bytes"], br.args["pitch"], br.args["rows"]) == (16, 32, 2), "block read geometry")
        check(br.args.get("note", {}).get("format") == "rgb565", "image note attached to the next block read")
        rig_bin = open(os.path.join(run, "stream.bin"), "rb").read()
        check(rig_bin[br.args["binoff"]:br.args["binoff"] + 32] == bytes(range(16)) + bytes(range(32, 48)),
              "block read data in stream.bin")
        unmapped = next(op for op in ops if op.kind == "r" and op.args["bdf"] == "-")
        check(unmapped.args["off"] == 0x01800000, "address outside any BAR recorded as physical")
        refused = [op for op in ops if op.error]
        check(len(refused) == 2 and refused[0].error == "MAP" if refused else False,
              f"refused read marked (!{refused[0].error if refused else '?'})")

        synthesise_mame(run)
        check(compare.compare(run, out=io.StringIO()) == 0, "identical replay: no differences")
        reads = [op for op in ops if op.kind == "r" and op.args["bdf"] != "-" and not op.error]
        synthesise_mame(run, change_line=reads[0].line, change_block=br.line)
        text = io.StringIO()
        check(compare.compare(run, out=text) == 1, "altered replay: differences found")
        diffs = [json.loads(line) for line in open(os.path.join(run, "compare", "diffs.jsonl"))]
        check(len(diffs) == 2, f"two differences ({len(diffs)})")
        value = next((d for d in diffs if d["op"] == "r"), {})
        check(value.get("xor") == "0x100" and value.get("line") == reads[0].line, "value difference and XOR")
        block = next((d for d in diffs if d["op"] == "br"), {})
        check(block.get("differing_bytes") == 1 and block.get("first_diff") == 3, "block difference located")
        check(all(os.path.exists(os.path.join(run, "compare", f"{br.line}-{k}.png")) for k in ("rig", "mame", "diff")),
              "PNGs written for the image block")
        summary = json.load(open(os.path.join(run, "compare", "summary.json")))
        check(summary["totals"]["skipped"] == 2 and summary["totals"]["refused"] == 2,
              f"skipped (unmapped) and refused counted ({summary['totals']})")
    finally:
        agent.terminate()
        agent.wait()
    print(f"\n{failures} failure(s)")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main_test())
