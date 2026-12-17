#!/usr/bin/env python3
"""Tests for the Python client library against fake-mode agents it starts itself.

    python3 harness-tests/client_test.py

Needs an x86 Linux machine (the agent is an i386 binary) and agent/pcipoke-agent-fake
built (PLATFORM=fake agent/build.sh).
"""
import os
import socket
import subprocess
import sys
import threading
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "client"))
import pcipoke  # noqa: E402
from pcipoke import AgentError, Rig, RigLost, parse_bdf, format_bdf, proto as P  # noqa: E402

AGENT = os.path.join(ROOT, "agent", "pcipoke-agent-fake")
failures = 0


def check(cond, what):
    global failures
    print(("ok   " if cond else "FAIL ") + what)
    if not cond:
        failures += 1


def raises(exc, fn, *a, **kw):
    try:
        fn(*a, **kw)
    except exc as e:
        return e
    return None


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def start_agent(port, *extra):
    proc = subprocess.Popen([AGENT, "-p", str(port), *extra],
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    for _ in range(50):
        try:
            socket.create_connection(("127.0.0.1", port), timeout=0.2).close()
            return proc
        except OSError:
            time.sleep(0.05)
    raise RuntimeError("agent didn't start")


port = free_port()
agent = start_agent(port)
rig = Rig("127.0.0.1", port, timeout=5, boot_timeout=3)

# ---------------------------------------------------------------- helpers
check(parse_bdf("01:00.0") == 0x100 and parse_bdf("0000:00:1f.3") == 0xFB and parse_bdf(0x50) == 0x50,
      "parse_bdf forms")
check(format_bdf(0xFB) == "00:1f.3", "format_bdf")
check(raises(ValueError, parse_bdf, "00:20.0") is not None, "parse_bdf rejects device 32")
check(raises(ValueError, parse_bdf, "0001:00:00.0") is not None, "parse_bdf rejects domain 1")
check(pcipoke.swap32(0x11223344) == 0x44332211 and pcipoke.swap16(0x1122) == 0x2211, "swap16/swap32")

# ---------------------------------------------------------------- INFO
info = rig.info
check(info.fake and info.dma == (0x01800000, 0x00800000), "INFO: fake mode, DMA region")
check([d.name for d in info.find(class_code=0x03)] == ["00:0a.0"], "find by base class")
check([d.name for d in info.find(class_code=0x060000)] == ["00:00.0"], "find by full class code")
check(info.find(vendor=0x5333) == [], "find with no match is empty, not an error")
check([x.name for x in info.find(vendor=0x1002, device=(0x4755, 0x4756))] == ["00:0a.0"], "find with a set of device IDs")
check(info.find(vendor=0x1002, device=(0x4754, 0x4756)) == [], "find with a set of IDs that doesn't hold the device")
check([x.name for x in info.find(vendor=[0x5333, 0x1002], device=0x4755)] == ["00:0a.0"], "find with a list of vendor IDs")
d = info.find(vendor=0x1002, device=0x4755)[0]
check(d.bars[0].assigned and d.bars[0].prefetchable and d.bars[0].size == 16 << 20, "Bar decoding")
check(not d.bars[1].assigned, "unassigned BAR")
check(rig.dma_region() == (0x01800000, 0x00800000), "dma_region()")

# ---------------------------------------------------------------- single commands
rig.write8(0x1000, 0x1FF)
check(rig.read8(0x1000) == 0xFF, "write8 masks to 8 bits")
rig.write32(0x1004, 0x89ABCDEF)
check(rig.read16(0x1006) == 0x89AB and rig.read32(0x1004) == 0x89ABCDEF, "read16/read32")
check(rig.cfg_read("00:0a.0", 0) == 0x47551002 and rig.cfg_read(0x50, 2, 2) == 0x4755, "cfg_read, bdf as text or int")
rig.cfg_write("00:0a.0", 0x3C, 0x0B, 1)
check(rig.cfg_read("00:0a.0", 0x3C, 1) == 0x0B, "cfg_write")
check(len(rig.cfg_dump("00:0a.0")) == 256 and rig.cfg_dump("00:0a.0")[:4] == bytes.fromhex("02105547"), "cfg_dump")
rig.io_write(0x3C8, 0x42)
check(rig.io_read(0x3C8) == 0x42, "io_write/io_read")
e = raises(AgentError, rig.read32, 0x1002)
check(e is not None and e.name == "BAD_ARG" and e.command == "RD", "AgentError carries name and command")
check(raises(ValueError, rig.read, 0x1000, 3) is not None, "width 3 refused before sending")
rig.write32(0x2000, 0x80000000)
e = raises(AgentError, rig.poll, 0x2000, mask=0x80000000, expect=0, timeout_us=10000)
check(e is not None and e.name == "TIMEOUT" and e.detail == 0x80000000, "poll timeout -> AgentError TIMEOUT with last value")
check(rig.poll(0x2000, mask=0x80000000, expect=0x80000000) == 0x80000000, "poll success returns value")

# ---------------------------------------------------------------- blocks past the 16 MB message limit
big = os.urandom(20 << 20)
t = time.time()
rig.write_block(0x00100000, big)
back = rig.read_block(0x00100000, len(big))
check(back == big, f"20 MB write_block/read_block, split automatically ({time.time() - t:.1f} s)")
rows = rig.read_rect(0x00100000, 1 << 20, 1 << 20, 20)
check(rows == big, "read_rect of 20 x 1 MB rows, split by rows")
long_row = rig.read_rect(0x00100000, 17 << 20, 0, 1)
check(long_row == big[:17 << 20], "read_rect with one 17 MB row, split within the row")
check(rig.read_block(0x00100000, 0) == b"", "zero-length read")

# ---------------------------------------------------------------- batches
with rig.batch() as b:
    w = b.write32(0x3000, 0x11223344)
    r = b.read32(0x3000)
    r8 = b.read8(0x3003)
    blk = b.read_block(0x3000, 8, 1)
    c = b.cfg_read("00:0a.0", 0, 2)
    p = b.poll(0x3000, mask=0xFF, expect=0x44, timeout_us=0)
    pend = b.read32(0x3000)
    check(raises(RuntimeError, lambda: pend.value) is not None, "Result before the batch runs raises")
check(w.ok and r.value == 0x11223344 and r8.value == 0x11, "batch values")
check(blk.data == bytes.fromhex("4433221100000000") and c.value == 0x1002 and p.value == 0x11223344, "batch block, config, poll")

b = rig.batch()
first = b.write32(0x4000, 1)
bad = b.poll(0x4000, mask=1, expect=0, timeout_us=1000)
after = b.write32(0x4000, 2)
e = raises(AgentError, b.run)
check(e is not None and e.index == 1 and e.name == "TIMEOUT", "batch error raised with its index")
check(first.ok and bad.done and bad.error is e and not after.done, "results: done before the error, pending after")
check(rig.read32(0x4000) == 1, "nothing ran after the failing command")
check(raises(AgentError, lambda: bad.value) is e, "the failed Result raises its error")

t = time.time()
b = rig.batch()
for i in range(200000):
    b.write32(0x02000000 + 4 * i, i)
check(len(b) == 200000, "200,000 writes queued")
b.run()
check(rig.read32(0x02000000 + 4 * 199999) == 199999 and rig.read32(0x02000000 + 4 * 1234) == 1234,
      f"batch split by request size ({time.time() - t:.1f} s)")
b = rig.batch()
reads = [b.read_block(0x00100000 + i * 100000, 100000) for i in range(30)]
b.run()
check(all(r.data == big[i * 100000:(i + 1) * 100000] for i, r in enumerate(reads)),
      "batch split by reply size (30 x 100 KB reads)")
check(raises(ValueError, rig.batch().read_block, 0, P.MAX_BUFFERED) is not None,
      "too-big batched read refused up front")

# ---------------------------------------------------------------- reboot and wait
old_instance = rig.info.instance


def restart_when_gone(proc, delay=0.5):
    def run():
        global agent
        proc.wait()
        time.sleep(delay)
        agent = start_agent(port)
    threading.Thread(target=run, daemon=True).start()


restart_when_gone(agent)
t = time.time()
new = rig.reboot(mode=0, wait=True)
check(new is not None and new.instance == old_instance + 1 and rig.connected,
      f"reboot(wait=True) returns the new boot ({time.time() - t:.1f} s)")

calls = []


def unresponsive(r):
    calls.append(time.time())
    globals()["agent"] = start_agent(port)


rig.on_unresponsive = unresponsive
t = time.time()
new2 = rig.reboot(mode=0, wait=True, timeout=2)
check(len(calls) == 1 and new2.instance == new.instance + 1,
      f"on_unresponsive called once when the rig doesn't come back ({time.time() - t:.1f} s)")

# ---------------------------------------------------------------- losing the agent
agent.kill()
agent.wait()
check(isinstance(raises(RigLost, rig.read32, 0x1000), RigLost) and not rig.connected,
      "RigLost when the agent dies, connection marked closed")

# ---------------------------------------------------------------- protocol mismatch
agent = start_agent(port)
saved = P.PROTO_VERSION
P.PROTO_VERSION = saved + 1
try:
    e = raises(RigLost, Rig, "127.0.0.1", port)
    check(e is not None and "protocol" in str(e), "protocol version mismatch refused")
finally:
    P.PROTO_VERSION = saved

# ---------------------------------------------------------------- close(reboot=True)
r2 = Rig("127.0.0.1", port)
r2.close(reboot=True)
check(agent.wait(timeout=5) == 0 and not r2.connected, "close(reboot=True) reboots without waiting")

print(f"\n{failures} failure(s)")
sys.exit(1 if failures else 0)
