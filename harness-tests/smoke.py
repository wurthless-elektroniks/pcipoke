#!/usr/bin/env python3
"""Smoke test for the pcipoke agent, speaking the raw protocol.

Start the fake-platform agent first (PLATFORM=fake agent/build.sh, on any
x86 Linux machine):
    agent/pcipoke-agent-fake -p 20561
then:
    python3 harness-tests/smoke.py [host] [port]

Ends by sending REBOOT, which makes a fake-mode agent exit.
"""
import os
import socket
import struct
import sys
import time

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "client"))
from pcipoke import proto as P  # noqa: E402

HOST = sys.argv[1] if len(sys.argv) > 1 else "127.0.0.1"
PORT = int(sys.argv[2]) if len(sys.argv) > 2 else 20561

failures = 0


def check(cond, what):
    global failures
    print(("ok   " if cond else "FAIL ") + what)
    if not cond:
        failures += 1


def recv_exact(s, n):
    buf = bytearray()
    while len(buf) < n:
        chunk = s.recv(n - len(buf))
        if not chunk:
            raise ConnectionError("agent closed the connection")
        buf += chunk
    return bytes(buf)


def transact(s, cmd, payload=b""):
    s.sendall(P.frame(cmd, payload))
    typ, n = P.parse_header(recv_exact(s, P.HEADER_SIZE))
    return typ, recv_exact(s, n)


def call(s, cmd, **fields):
    typ, payload = transact(s, cmd, P.encode_request(cmd, **fields))
    if typ == P.Cmd.ERROR:
        return "ERROR", P.decode_reply(P.Cmd.ERROR, payload)
    check(typ == cmd, f"{P.Cmd(cmd).name}: reply type matches")
    return "OK", P.decode_reply(cmd, payload)


def err_code(result):
    status, body = result
    return body["code"] if status == "ERROR" else None


def sub(cmd, **fields):
    return P.frame(cmd, P.encode_request(cmd, **fields))


s = socket.create_connection((HOST, PORT))
s.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)

# INFO
status, info = call(s, P.Cmd.INFO)
check(status == "OK" and info["proto_version"] == P.PROTO_VERSION, "INFO: protocol version")
check(info["flags"] & 1 == 1, "INFO: fake mode flag")
check(info["resv_size"] == 0x00800000, "INFO: fake DMA region reported")
devs = {d["bdf"]: d for d in info["devices"]}
rage = devs.get(0x0A << 3)
check(rage is not None and rage["vendor"] == 0x1002 and rage["device"] == 0x4755, "INFO: fake RAGE II at 00:0a.0")
check(rage is not None and rage["class_code"] == 0x030000 and rage["revision"] == 0x9A, "INFO: class and revision")
check(rage is not None and rage["bars"][0]["start"] == 0x02000000, "INFO: BAR0 start")
print(f"     instance {info['instance']}, boot_id {info['boot_id'].hex()}, mem {info['mem_total_kb']} kB")

# PING
check(call(s, P.Cmd.PING)[0] == "OK", "PING")

# RD/WR at all widths
for w, val in ((1, 0xA5), (2, 0xBEEF), (4, 0xDEADBEEF)):
    addr = 0x1000 + w * 0x10
    call(s, P.Cmd.WR, addr=addr, width=w, value=val)
    status, r = call(s, P.Cmd.RD, addr=addr, width=w)
    check(status == "OK" and r["value"] == val, f"WR/RD width {w}")
check(err_code(call(s, P.Cmd.RD, addr=0x1001, width=4)) == P.Err.BAD_ARG, "RD misaligned -> BAD_ARG")
check(err_code(call(s, P.Cmd.RD, addr=0x1000, width=3)) == P.Err.BAD_ARG, "RD width 3 -> BAD_ARG")
check(err_code(call(s, P.Cmd.RD, addr=0x08000000, width=4)) == P.Err.MAP, "RD outside fake memory -> MAP")

# Config space
status, r = call(s, P.Cmd.CFG_RD, bdf=0x0A << 3, offset=0, width=4)
check(status == "OK" and r["value"] == 0x47551002, "CFG_RD dword 0")
status, r = call(s, P.Cmd.CFG_RD, bdf=0x0A << 3, offset=2, width=2)
check(status == "OK" and r["value"] == 0x4755, "CFG_RD word 2")
call(s, P.Cmd.CFG_WR, bdf=0x0A << 3, offset=0x3C, width=1, value=0x0B)
status, r = call(s, P.Cmd.CFG_RD, bdf=0x0A << 3, offset=0x3C, width=1)
check(status == "OK" and r["value"] == 0x0B, "CFG_WR/CFG_RD byte")
status, r = call(s, P.Cmd.CFG_RD, bdf=0x0100, offset=0, width=4)
check(status == "OK" and r["value"] == 0xFFFFFFFF, "CFG_RD absent device -> all ones")
check(err_code(call(s, P.Cmd.CFG_RD, bdf=0, offset=256, width=1)) == P.Err.BAD_ARG, "CFG_RD offset 256 -> BAD_ARG")

# Ports
call(s, P.Cmd.OUT, port=0x3C8, width=1, value=0x42)
status, r = call(s, P.Cmd.IN, port=0x3C8, width=1)
check(status == "OK" and r["value"] == 0x42, "OUT/IN byte")
check(err_code(call(s, P.Cmd.IN, port=0xFFFE, width=4)) == P.Err.BAD_ARG, "IN past 0xFFFF -> BAD_ARG")

# Streamed BLK_WR / BLK_RD, larger than the buffer
data = os.urandom(3 * 1024 * 1024 + 4)
t = time.time()
status, _ = call(s, P.Cmd.BLK_WR, addr=0x00100000, width=4, data=data)
check(status == "OK", "BLK_WR 3 MB streamed")
status, r = call(s, P.Cmd.BLK_RD, addr=0x00100000, width=4, row_bytes=len(data), pitch=len(data), rows=1)
check(status == "OK" and r["data"] == data, "BLK_RD 3 MB streamed, matches")
print(f"     round trip of 2 x 3 MB in {time.time() - t:.2f} s")

# Rectangle read with pitch
status, r = call(s, P.Cmd.BLK_RD, addr=0x00100000, width=2, row_bytes=8, pitch=1024, rows=4)
expect = b"".join(data[i * 1024:i * 1024 + 8] for i in range(4))
check(status == "OK" and r["data"] == expect, "BLK_RD rectangle with pitch")
check(err_code(call(s, P.Cmd.BLK_RD, addr=0, width=4, row_bytes=6, pitch=8, rows=1)) == P.Err.BAD_ARG,
      "BLK_RD row_bytes not multiple of width -> BAD_ARG")
check(err_code(call(s, P.Cmd.BLK_RD, addr=0, width=1, row_bytes=0x1000000, pitch=0, rows=1)) == P.Err.TOO_BIG,
      "BLK_RD over 16 MB -> TOO_BIG")

# POLL
call(s, P.Cmd.WR, addr=0x2000, width=4, value=0x80000001)
status, r = call(s, P.Cmd.POLL, addr=0x2000, width=4, mask=0x80000000, expect=0x80000000, timeout_us=1000)
check(status == "OK" and r["value"] == 0x80000001, "POLL matches immediately")
t = time.time()
status, r = call(s, P.Cmd.POLL, addr=0x2000, width=4, mask=0x1, expect=0x0, timeout_us=200000)
dt = time.time() - t
check(status == "ERROR" and r["code"] == P.Err.TIMEOUT and r["detail"] == 0x80000001, "POLL timeout -> TIMEOUT with last value")
check(0.19 < dt < 0.5, f"POLL timeout took {dt:.3f} s (~0.2 s)")

# DELAY
for us in (500, 50000):
    t = time.time()
    call(s, P.Cmd.DELAY, us=us)
    dt = time.time() - t
    check(dt >= us / 1e6, f"DELAY {us} us took {dt * 1e6:.0f} us")

# BATCH: writes, reads, a block read, a poll; all in one round trip
batch = (sub(P.Cmd.WR, addr=0x3000, width=4, value=0x11223344)
         + sub(P.Cmd.WR, addr=0x3004, width=2, value=0x5566)
         + sub(P.Cmd.RD, addr=0x3000, width=4)
         + sub(P.Cmd.BLK_RD, addr=0x3000, width=1, row_bytes=6, pitch=6, rows=1)
         + sub(P.Cmd.POLL, addr=0x3000, width=4, mask=0xFF, expect=0x44, timeout_us=0)
         + sub(P.Cmd.CFG_RD, bdf=0x0A << 3, offset=0, width=2))
typ, payload = transact(s, P.Cmd.BATCH, batch)
replies = P.split_messages(payload)
check(typ == P.Cmd.BATCH and len(replies) == 6, "BATCH: six replies")
if len(replies) == 6:
    check(P.decode_reply(P.Cmd.RD, replies[2][1])["value"] == 0x11223344, "BATCH: RD sees earlier WR")
    check(P.decode_reply(P.Cmd.BLK_RD, replies[3][1])["data"] == bytes.fromhex("443322116655"), "BATCH: BLK_RD inside batch")
    check(replies[4][0] == P.Cmd.POLL, "BATCH: POLL succeeded")
    check(P.decode_reply(P.Cmd.CFG_RD, replies[5][1])["value"] == 0x1002, "BATCH: CFG_RD")

# BATCH stops at the first error
batch = (sub(P.Cmd.WR, addr=0x4000, width=4, value=1)
         + sub(P.Cmd.POLL, addr=0x4000, width=4, mask=1, expect=0, timeout_us=1000)
         + sub(P.Cmd.WR, addr=0x4000, width=4, value=2))
typ, payload = transact(s, P.Cmd.BATCH, batch)
replies = P.split_messages(payload)
check(len(replies) == 2 and replies[1][0] == P.Cmd.ERROR
      and P.decode_reply(P.Cmd.ERROR, replies[1][1])["code"] == P.Err.TIMEOUT, "BATCH: stops at POLL timeout")
status, r = call(s, P.Cmd.RD, addr=0x4000, width=4)
check(r["value"] == 1, "BATCH: command after the error didn't run")

# BATCH restrictions and limits
typ, payload = transact(s, P.Cmd.BATCH, sub(P.Cmd.PING) + P.frame(P.Cmd.BATCH, b""))
replies = P.split_messages(payload)
check(replies[-1][0] == P.Cmd.ERROR and P.decode_reply(P.Cmd.ERROR, replies[-1][1])["code"] == P.Err.NOT_ALLOWED,
      "BATCH inside BATCH -> NOT_ALLOWED")
typ, payload = transact(s, P.Cmd.BATCH, sub(P.Cmd.REBOOT, mode=0))
replies = P.split_messages(payload)
check(P.decode_reply(P.Cmd.ERROR, replies[-1][1])["code"] == P.Err.NOT_ALLOWED, "REBOOT inside BATCH -> NOT_ALLOWED")
# A batch reply payload may hold at most MAX_BUFFERED bytes, keeping room for an error reply.
fits = P.MAX_BUFFERED - P.HEADER_SIZE - (P.HEADER_SIZE + 8)  # minus own header and a reserved error reply
typ, payload = transact(s, P.Cmd.BATCH, sub(P.Cmd.BLK_RD, addr=0, width=4, row_bytes=fits, pitch=0, rows=1))
replies = P.split_messages(payload)
check(replies[-1][0] == P.Cmd.BLK_RD and len(replies[-1][1]) == fits, f"BATCH: BLK_RD of {fits} bytes fits")
typ, payload = transact(s, P.Cmd.BATCH, sub(P.Cmd.BLK_RD, addr=0, width=4, row_bytes=fits + 4, pitch=0, rows=1))
replies = P.split_messages(payload)
check(replies[-1][0] == P.Cmd.ERROR and P.decode_reply(P.Cmd.ERROR, replies[-1][1])["code"] == P.Err.TOO_BIG,
      "BATCH: BLK_RD 4 bytes bigger -> TOO_BIG")
check(len(payload) <= P.MAX_BUFFERED, "BATCH: reply payload within MAX_BUFFERED")
typ, payload = transact(s, P.Cmd.BATCH, b"\x0e\x00")
replies = P.split_messages(payload)
check(P.decode_reply(P.Cmd.ERROR, replies[-1][1])["code"] == P.Err.BAD_LEN, "BATCH: truncated header -> BAD_LEN")
big = sub(P.Cmd.PING) * (P.MAX_BUFFERED // 4 + 1)
typ, payload = transact(s, P.Cmd.BATCH, big)
check(typ == P.Cmd.ERROR and P.decode_reply(P.Cmd.ERROR, payload)["code"] == P.Err.TOO_BIG, "BATCH request over 1 MB -> TOO_BIG")
typ, payload = transact(s, P.Cmd.BATCH, sub(P.Cmd.PING) * (P.MAX_BUFFERED // 4))
replies = P.split_messages(payload)
check(replies[-1][0] == P.Cmd.ERROR and P.decode_reply(P.Cmd.ERROR, replies[-1][1])["code"] == P.Err.TOO_BIG
      and all(t == P.Cmd.PING for t, _ in replies[:-1]), f"BATCH: reply overflow ends in TOO_BIG after {len(replies) - 1} PINGs")

# Malformed requests
typ, payload = transact(s, 0x77)
check(typ == P.Cmd.ERROR and P.decode_reply(P.Cmd.ERROR, payload)["code"] == P.Err.BAD_CMD, "unknown type -> BAD_CMD")
typ, payload = transact(s, P.Cmd.RD, b"\x00")
check(typ == P.Cmd.ERROR and P.decode_reply(P.Cmd.ERROR, payload)["code"] == P.Err.BAD_LEN, "short RD -> BAD_LEN")
typ, payload = transact(s, P.Cmd.BLK_WR, b"\x00\x00")
check(typ == P.Cmd.ERROR and P.decode_reply(P.Cmd.ERROR, payload)["code"] == P.Err.BAD_LEN, "short BLK_WR -> BAD_LEN")
typ, payload = transact(s, P.Cmd.BLK_WR, struct.pack("<IB", 0, 4) + b"abc")
check(typ == P.Cmd.ERROR and P.decode_reply(P.Cmd.ERROR, payload)["code"] == P.Err.BAD_ARG, "BLK_WR 3 bytes at width 4 -> BAD_ARG")
check(call(s, P.Cmd.PING)[0] == "OK", "stream still in step after errors")

# Reconnect: a second connection works after the first closes
s.close()
time.sleep(0.1)
s = socket.create_connection((HOST, PORT))
check(call(s, P.Cmd.PING)[0] == "OK", "reconnect")

# REBOOT: bad mode is refused, mode 0 acknowledges and (fake mode) the agent exits
check(err_code(call(s, P.Cmd.REBOOT, mode=9)) == P.Err.BAD_ARG, "REBOOT mode 9 -> BAD_ARG")
status, _ = call(s, P.Cmd.REBOOT, mode=0)
check(status == "OK", "REBOOT acknowledged")
check(s.recv(1) == b"", "connection closed after REBOOT")

print(f"\n{failures} failure(s)")
sys.exit(1 if failures else 0)
