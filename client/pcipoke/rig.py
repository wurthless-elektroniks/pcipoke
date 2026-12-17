"""Client for the pcipoke agent.

    from pcipoke import Rig

    with Rig() as rig:                      # host from $PCIPOKE_HOST, default 10.77.0.2
        print(rig.info)
        v = rig.read32(0xE0000000)
        with rig.batch() as b:
            b.write32(0xE0000010, 1)
            st = b.poll(0xE0000014, mask=1, expect=0, timeout_us=10000)
            fb = b.read_block(0xE1000000, 256)
        print(st.value, fb.data)

The library knows nothing about particular cards: it moves values between the
Mac and the rig. Card knowledge belongs in profiles and tests on top of it.
"""
import os
import socket
import struct
import sys
import time

from . import proto as P

DEFAULT_HOST = "10.77.0.2"


# ------------------------------------------------------------------ errors

class AgentError(Exception):
    """The agent refused or failed a command.

    code   -- numeric error code (proto.Err)
    detail -- extra value: errno for MAP/IO, last value read for TIMEOUT, ...
    index  -- position of the failing command inside a batch, else None
    """

    def __init__(self, code, detail, command=None, index=None):
        self.code = code
        self.detail = detail
        self.command = command
        self.index = index
        name, doc = P.ERRORS.get(code, (f"error {code}", ""))
        self.name = name
        where = f" in batch item {index}" if index is not None else ""
        what = f"{command} " if command else ""
        super().__init__(f"{what}failed{where}: {name} (detail 0x{detail:x}): {doc}")


class RigLost(ConnectionError):
    """The connection to the agent dropped or the rig stopped answering."""


# ------------------------------------------------------------------ helpers

def parse_bdf(bdf):
    """Accept an int (bus << 8 | dev << 3 | fn) or a string like '01:00.0' / '0000:01:00.0'."""
    if isinstance(bdf, int):
        if not 0 <= bdf <= 0xFFFF:
            raise ValueError(f"bdf out of range: {bdf:#x}")
        return bdf
    text = bdf.strip()
    parts = text.split(":")
    if len(parts) == 3:
        if int(parts[0], 16) != 0:
            raise ValueError(f"only PCI domain 0 is supported: {bdf}")
        parts = parts[1:]
    if len(parts) != 2 or "." not in parts[1]:
        raise ValueError(f"not a bus:device.function: {bdf!r}")
    bus = int(parts[0], 16)
    dev, fn = (int(x, 16) for x in parts[1].split("."))
    if bus > 255 or dev > 31 or fn > 7:
        raise ValueError(f"bus:device.function out of range: {bdf!r}")
    return bus << 8 | dev << 3 | fn


def format_bdf(bdf):
    return f"{bdf >> 8:02x}:{(bdf >> 3) & 31:02x}.{bdf & 7}"


def swap16(v):
    return ((v & 0xFF) << 8) | ((v >> 8) & 0xFF)


def swap32(v):
    return int.from_bytes((v & 0xFFFFFFFF).to_bytes(4, "little"), "big")


def _check_width(width):
    if width not in (1, 2, 4):
        raise ValueError(f"width must be 1, 2 or 4 bytes, not {width}")


# ------------------------------------------------------------------ INFO

class Bar:
    IO = 0x100
    MEM = 0x200
    PREFETCH = 0x2000

    def __init__(self, index, start, size, flags):
        self.index, self.start, self.size, self.flags = index, start, size, flags

    @property
    def assigned(self):
        return self.size != 0

    @property
    def is_io(self):
        return bool(self.flags & self.IO)

    @property
    def is_mem(self):
        return bool(self.flags & self.MEM)

    @property
    def prefetchable(self):
        return bool(self.flags & self.PREFETCH)

    @property
    def end(self):
        return self.start + self.size - 1

    def __repr__(self):
        name = "ROM" if self.index == 6 else f"BAR{self.index}"
        if not self.assigned:
            return f"<{name} unassigned>"
        kind = "I/O" if self.is_io else ("mem, prefetchable" if self.prefetchable else "mem")
        return f"<{name} {self.start:#010x}-{self.end:#010x} ({_size_text(self.size)}, {kind})>"


def _id_matches(value, want):
    """find()'s ID test: no criterion, one ID, or a collection of IDs."""
    if want is None:
        return True
    if isinstance(want, int):
        return value == want
    return value in want


def _size_text(n):
    for unit, shift in (("GB", 30), ("MB", 20), ("KB", 10)):
        if n >= 1 << shift and n % (1 << shift) == 0:
            return f"{n >> shift} {unit}"
    return f"{n} bytes"


class Device:
    """One PCI function as reported by INFO."""

    def __init__(self, d):
        self.bdf = d["bdf"]
        self.vendor = d["vendor"]
        self.device = d["device"]
        self.revision = d["revision"]
        self.header_type = d["header_type"]
        self.class_code = d["class_code"]
        self.subsys_vendor = d["subsys_vendor"]
        self.subsys_id = d["subsys_id"]
        self.bars = [Bar(i, b["start"], b["size"], b["flags"]) for i, b in enumerate(d["bars"])]

    @property
    def name(self):
        return format_bdf(self.bdf)

    @property
    def is_display(self):
        return self.class_code >> 16 == 0x03

    def bar(self, index):
        return self.bars[index]

    def __str__(self):
        return (f"{self.name} {self.vendor:04x}:{self.device:04x} rev {self.revision:02x} "
                f"class {self.class_code:06x}")

    def __repr__(self):
        return f"<Device {self}>"


class Info:
    """Decoded INFO reply."""

    def __init__(self, d):
        self.proto_version = d["proto_version"]
        self.agent_version = d["agent_version"]
        self.boot_id = d["boot_id"].hex()
        self.instance = d["instance"]
        self.mem_total_kb = d["mem_total_kb"]
        self.mem_free_kb = d["mem_free_kb"]
        self.dma = (d["resv_base"], d["resv_size"]) if d["resv_size"] else None
        self.fake = bool(d["flags"] & 1)
        self.watchdog = bool(d["flags"] & 2)
        self.port_io = bool(d["flags"] & 4)
        self.devices = [Device(x) for x in d["devices"]]

    @property
    def boot_id_known(self):
        return self.boot_id != "00" * 16

    def find(self, vendor=None, device=None, class_code=None, bdf=None):
        """Devices matching every given criterion. class_code may be a full
        24-bit code or just the base class (e.g. 0x03 for display). vendor and
        device may each be one ID or a collection of IDs (any of them matches),
        so one filter can cover several models of a card family."""
        out = []
        for d in self.devices:
            if not _id_matches(d.vendor, vendor):
                continue
            if not _id_matches(d.device, device):
                continue
            if bdf is not None and d.bdf != parse_bdf(bdf):
                continue
            if class_code is not None:
                if class_code <= 0xFF and d.class_code >> 16 != class_code:
                    continue
                if class_code > 0xFF and d.class_code != class_code:
                    continue
            out.append(d)
        return out

    def __str__(self):
        lines = [f"agent {self.agent_version}, protocol {self.proto_version}, instance {self.instance}, "
                 f"boot {self.boot_id if self.boot_id_known else 'unknown'}",
                 f"memory {self.mem_total_kb // 1024} MB, {self.mem_free_kb // 1024} MB free; "
                 + (f"DMA region {self.dma[0]:#010x}+{_size_text(self.dma[1])}" if self.dma else "no DMA region")
                 + ("; FAKE MODE" if self.fake else "")
                 + ("; watchdog" if self.watchdog else "")]
        lines += [f"  {d}" for d in self.devices]
        return "\n".join(lines)


# ------------------------------------------------------------------ batches

class Result:
    """Placeholder for the outcome of one batched command, filled in when the batch runs."""

    __slots__ = ("command", "done", "error", "_reply", "_cmd", "_fields")

    def __init__(self, command, cmd=None, fields=None):
        self.command = command
        self.done = False
        self.error = None
        self._reply = None
        self._cmd = cmd             # for the recorder
        self._fields = fields

    @property
    def ok(self):
        return self.done and self.error is None

    def _get(self, key):
        if not self.done:
            raise RuntimeError(f"{self.command}: the batch hasn't run yet")
        if self.error:
            raise self.error
        return self._reply[key]

    @property
    def value(self):
        return self._get("value")

    @property
    def data(self):
        return self._get("data")

    def __repr__(self):
        if not self.done:
            return f"<Result {self.command} pending>"
        if self.error:
            return f"<Result {self.command} {self.error.name}>"
        if "value" in self._reply:
            return f"<Result {self.command} {self._reply['value']:#x}>"
        if "data" in self._reply:
            return f"<Result {self.command} {len(self._reply['data'])} bytes>"
        return f"<Result {self.command} ok>"


class Batch:
    """Commands queued and sent together, one round trip per chunk.

    Use as a context manager (runs on exit) or call run(). Methods mirror Rig's
    and return Result handles. A batch larger than the agent's 1 MB buffer is
    split into several round trips transparently; execution still stops at
    the first error, which run() raises as AgentError (with .index), after
    filling in the results of everything that did run.
    """

    # The agent keeps room for one error reply plus a little slack in its
    # buffer; stay safely under it.
    _REPLY_LIMIT = P.MAX_BUFFERED - 64

    def __init__(self, rig):
        self._rig = rig
        self._items = []        # (frame, Result, expected_reply_size)
        self._ran = False

    def __len__(self):
        return len(self._items)

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        if exc_type is None and not self._ran:
            self.run()
        return False

    def _add(self, cmd, extra_reply=0, **fields):
        cmd = P.Cmd(cmd)
        frame = P.frame(cmd, P.encode_request(cmd, **fields))
        reply = P.HEADER_SIZE + P.COMMANDS[cmd.name]["reply_fixed"] + extra_reply
        if len(frame) > P.MAX_BUFFERED or reply > self._REPLY_LIMIT:
            raise ValueError(f"{cmd.name} too large for a batch; call it on the Rig directly")
        r = Result(cmd.name, cmd, fields)
        self._items.append((frame, r, reply))
        return r

    # mirrors of Rig's commands
    def read(self, addr, width=4):
        _check_width(width)
        return self._add(P.Cmd.RD, addr=addr, width=width)

    def write(self, addr, value, width=4):
        _check_width(width)
        return self._add(P.Cmd.WR, addr=addr, width=width, value=value)

    def read8(self, addr): return self.read(addr, 1)
    def read16(self, addr): return self.read(addr, 2)
    def read32(self, addr): return self.read(addr, 4)
    def write8(self, addr, v): return self.write(addr, v, 1)
    def write16(self, addr, v): return self.write(addr, v, 2)
    def write32(self, addr, v): return self.write(addr, v, 4)

    def cfg_read(self, bdf, offset, width=4):
        _check_width(width)
        return self._add(P.Cmd.CFG_RD, bdf=parse_bdf(bdf), offset=offset, width=width)

    def cfg_write(self, bdf, offset, value, width=4):
        _check_width(width)
        return self._add(P.Cmd.CFG_WR, bdf=parse_bdf(bdf), offset=offset, width=width, value=value)

    def io_read(self, port, width=1):
        _check_width(width)
        return self._add(P.Cmd.IN, port=port, width=width)

    def io_write(self, port, value, width=1):
        _check_width(width)
        return self._add(P.Cmd.OUT, port=port, width=width, value=value)

    def read_block(self, addr, length, width=4):
        return self.read_rect(addr, length, length, 1, width)

    def read_rect(self, addr, row_bytes, pitch, rows, width=4):
        _check_width(width)
        return self._add(P.Cmd.BLK_RD, extra_reply=row_bytes * rows, addr=addr, width=width,
                         row_bytes=row_bytes, pitch=pitch, rows=rows)

    def write_block(self, addr, data, width=4):
        _check_width(width)
        return self._add(P.Cmd.BLK_WR, addr=addr, width=width, data=bytes(data))

    def poll(self, addr, mask, expect, timeout_us=100000, width=4):
        _check_width(width)
        return self._add(P.Cmd.POLL, addr=addr, width=width, mask=mask, expect=expect, timeout_us=timeout_us)

    def delay(self, us):
        return self._add(P.Cmd.DELAY, us=us)

    def ping(self):
        return self._add(P.Cmd.PING)

    def run(self):
        """Send everything queued. Returns the list of Results."""
        if self._ran:
            raise RuntimeError("batch already ran")
        self._ran = True
        results = [r for _, r, _ in self._items]
        chunk, req_size, rep_size = [], 0, 0
        for index, (frame, r, reply) in enumerate(self._items):
            if chunk and (req_size + len(frame) > P.MAX_BUFFERED or rep_size + reply > self._REPLY_LIMIT):
                self._run_chunk(chunk)
                chunk, req_size, rep_size = [], 0, 0
            chunk.append((index, frame, r))
            req_size += len(frame)
            rep_size += reply
        if chunk:
            self._run_chunk(chunk)
        return results

    def _run_chunk(self, chunk):
        payload = b"".join(frame for _, frame, _ in chunk)
        typ, body = self._rig._exchange(P.Cmd.BATCH, payload)
        if typ == P.Cmd.ERROR:
            e = P.decode_reply(P.Cmd.ERROR, body)
            raise AgentError(e["code"], e["detail"], "BATCH")
        replies = P.split_messages(body)
        recorder = self._rig.recorder
        for (index, _, r), (rtyp, rbody) in zip(chunk, replies):
            r.done = True
            if rtyp == P.Cmd.ERROR:
                e = P.decode_reply(P.Cmd.ERROR, rbody)
                r.error = AgentError(e["code"], e["detail"], r.command, index)
                if recorder:
                    recorder.command(r._cmd, r._fields, error=r.error)
                raise r.error
            r._reply = P.decode_reply(rtyp, rbody)
            if recorder:
                recorder.command(r._cmd, r._fields, reply=r._reply)
        if len(replies) != len(chunk):
            raise RigLost(f"batch returned {len(replies)} replies for {len(chunk)} commands")


# ------------------------------------------------------------------ the rig

def _ask_for_reset(rig):
    """Default for Rig.on_unresponsive: ask a person to press reset."""
    if not sys.stdin.isatty():
        raise RigLost(f"rig at {rig.host} is not responding")
    input(f"\npcipoke: rig at {rig.host} is not responding. Press its reset button, then Enter here... ")


class Rig:
    """A connection to the pcipoke agent.

    host            -- defaults to $PCIPOKE_HOST, then 10.77.0.2
    port            -- defaults to $PCIPOKE_PORT, then the protocol's TCP port
    timeout         -- seconds to wait for any single reply
    on_unresponsive -- called (with the Rig) when the rig doesn't come back
                       after a reboot within boot_timeout; the default asks on
                       the terminal for the reset button to be pressed
    """

    def __init__(self, host=None, port=None, timeout=10.0, boot_timeout=90.0,
                 on_unresponsive=_ask_for_reset, connect=True):
        self.host = host or os.environ.get("PCIPOKE_HOST", DEFAULT_HOST)
        self.port = int(port or os.environ.get("PCIPOKE_PORT", P.TCP_PORT))
        self.timeout = timeout
        self.boot_timeout = boot_timeout
        self.on_unresponsive = on_unresponsive
        self.info = None
        self.recorder = None        # a stream.Recorder, if commands are being recorded
        self._sock = None
        if connect:
            self.connect()

    # -------------------------------------------------- connection

    def connect(self, timeout=None):
        """Connect and read INFO. Raises OSError if the agent isn't reachable."""
        self.close()
        s = socket.create_connection((self.host, self.port), timeout=timeout or self.timeout)
        s.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        s.settimeout(self.timeout)
        self._sock = s
        try:
            info = self.refresh_info()
        except Exception:
            self.close()
            raise
        if info.proto_version != P.PROTO_VERSION:
            self.close()
            raise RigLost(f"agent speaks protocol {info.proto_version}, this client {P.PROTO_VERSION}; "
                          "rebuild one of them from protocol.toml")
        return info

    @property
    def connected(self):
        return self._sock is not None

    def close(self, reboot=False, mode=None):
        """Disconnect; optionally reboot the rig first (without waiting for it)."""
        if reboot and self._sock:
            self.reboot(mode=self.DEFAULT_REBOOT_MODE if mode is None else mode, wait=False)
        if self._sock:
            try:
                self._sock.close()
            finally:
                self._sock = None

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        self.close()
        return False

    # -------------------------------------------------- transport

    def _recv_exact(self, n):
        buf = bytearray()
        while len(buf) < n:
            try:
                chunk = self._sock.recv(min(n - len(buf), 1 << 20))
            except socket.timeout:
                self.close()
                raise RigLost(f"no reply from {self.host} within {self.timeout} s") from None
            except OSError as e:
                self.close()
                raise RigLost(f"connection to {self.host} lost: {e}") from None
            if not chunk:
                self.close()
                raise RigLost(f"{self.host} closed the connection")
            buf += chunk
        return bytes(buf)

    def _send(self, data):
        try:
            self._sock.sendall(data)
        except OSError as e:
            self.close()
            raise RigLost(f"connection to {self.host} lost: {e}") from None

    def _exchange(self, cmd, payload=b""):
        """Send one message, return (type, payload) of the reply."""
        if not self._sock:
            raise RigLost("not connected")
        self._send(P.frame(cmd, payload))
        typ, n = P.parse_header(self._recv_exact(P.HEADER_SIZE))
        return typ, self._recv_exact(n)

    def _call(self, cmd, **fields):
        cmd = P.Cmd(cmd)
        typ, body = self._exchange(cmd, P.encode_request(cmd, **fields))
        if typ == P.Cmd.ERROR:
            e = P.decode_reply(P.Cmd.ERROR, body)
            error = AgentError(e["code"], e["detail"], cmd.name)
            if self.recorder:
                self.recorder.command(cmd, fields, error=error)
            raise error
        if typ != cmd:
            self.close()
            raise RigLost(f"{cmd.name}: got a reply of type {typ:#x}")
        reply = P.decode_reply(cmd, body)
        if self.recorder:
            self.recorder.command(cmd, fields, reply=reply)
        return reply

    # -------------------------------------------------- commands

    def refresh_info(self):
        self.info = Info(self._call(P.Cmd.INFO))
        return self.info

    def ping(self):
        self._call(P.Cmd.PING)

    def read(self, addr, width=4):
        _check_width(width)
        return self._call(P.Cmd.RD, addr=addr, width=width)["value"]

    def write(self, addr, value, width=4):
        _check_width(width)
        self._call(P.Cmd.WR, addr=addr, width=width, value=value & ((1 << (8 * width)) - 1))

    def read8(self, addr): return self.read(addr, 1)
    def read16(self, addr): return self.read(addr, 2)
    def read32(self, addr): return self.read(addr, 4)
    def write8(self, addr, v): self.write(addr, v, 1)
    def write16(self, addr, v): self.write(addr, v, 2)
    def write32(self, addr, v): self.write(addr, v, 4)

    def cfg_read(self, bdf, offset, width=4):
        _check_width(width)
        return self._call(P.Cmd.CFG_RD, bdf=parse_bdf(bdf), offset=offset, width=width)["value"]

    def cfg_write(self, bdf, offset, value, width=4):
        _check_width(width)
        self._call(P.Cmd.CFG_WR, bdf=parse_bdf(bdf), offset=offset, width=width,
                   value=value & ((1 << (8 * width)) - 1))

    def cfg_dump(self, bdf):
        """All 256 bytes of a function's configuration space."""
        with self.batch() as b:
            parts = [b.cfg_read(bdf, off, 4) for off in range(0, 256, 4)]
        return b"".join(struct.pack("<I", p.value) for p in parts)

    def io_read(self, port, width=1):
        _check_width(width)
        return self._call(P.Cmd.IN, port=port, width=width)["value"]

    def io_write(self, port, value, width=1):
        _check_width(width)
        self._call(P.Cmd.OUT, port=port, width=width, value=value & ((1 << (8 * width)) - 1))

    def read_block(self, addr, length, width=4):
        """length bytes from addr, with width-sized accesses. Any size."""
        return self.read_rect(addr, length, length, 1, width)

    def read_rect(self, addr, row_bytes, pitch, rows, width=4):
        """rows rows of row_bytes each, pitch bytes apart, concatenated."""
        _check_width(width)
        if row_bytes * rows <= P.MAX_PAYLOAD:
            return self._call(P.Cmd.BLK_RD, addr=addr, width=width, row_bytes=row_bytes,
                              pitch=pitch, rows=rows)["data"]
        out = bytearray()
        if row_bytes <= P.MAX_PAYLOAD:              # whole rows per request
            per = max(1, P.MAX_PAYLOAD // row_bytes)
            for first in range(0, rows, per):
                n = min(per, rows - first)
                out += self.read_rect(addr + first * pitch, row_bytes, pitch, n, width)
        else:                                       # split each row
            step = P.MAX_PAYLOAD - P.MAX_PAYLOAD % 4
            for r in range(rows):
                base = addr + r * pitch
                for off in range(0, row_bytes, step):
                    n = min(step, row_bytes - off)
                    out += self.read_rect(base + off, n, n, 1, width)
        return bytes(out)

    def write_block(self, addr, data, width=4):
        """Write data to consecutive addresses with width-sized accesses. Any size."""
        _check_width(width)
        data = bytes(data)
        step = P.MAX_PAYLOAD - 5 - (P.MAX_PAYLOAD - 5) % 4
        for off in range(0, max(len(data), 1), step):
            self._call(P.Cmd.BLK_WR, addr=addr + off, width=width, data=data[off:off + step])

    def poll(self, addr, mask, expect, timeout_us=100000, width=4):
        """Wait until (read(addr) & mask) == expect. Returns the value; raises
        AgentError with name 'TIMEOUT' (detail = last value) if it never does."""
        _check_width(width)
        return self._call(P.Cmd.POLL, addr=addr, width=width, mask=mask, expect=expect,
                          timeout_us=timeout_us)["value"]

    def delay(self, us):
        self._call(P.Cmd.DELAY, us=us)

    def batch(self):
        return Batch(self)

    # -------------------------------------------------- DMA region

    def dma_region(self):
        """(base, size) of the reserved RAM the card may DMA from, or raise."""
        if not self.info or not self.info.dma:
            raise RuntimeError("the rig has no DMA region (memmap= missing or not confirmed in /proc/iomem)")
        return self.info.dma

    # -------------------------------------------------- reboot

    # Reset modes: 0 = kernel restart, 1 = port 0xCF9 hard reset, 2 = 0xCF9 full
    # reset. Mode 1 also resets the PCI bus, so it is the default.
    DEFAULT_REBOOT_MODE = 1

    def reboot(self, mode=DEFAULT_REBOOT_MODE, wait=True, timeout=None):
        """Reset the rig (see DEFAULT_REBOOT_MODE for the modes). With wait=True,
        returns the new Info once the agent is back; if it isn't back within
        timeout (default boot_timeout), calls on_unresponsive and keeps waiting."""
        old = self.info
        if self.recorder:
            self.recorder.reboot(mode)
        try:
            self._call(P.Cmd.REBOOT, mode=mode)
        except RigLost:
            pass                        # the acknowledgement can be lost in the reset
        self.close()
        if not wait:
            return None
        return self.wait_for_reboot(old, timeout)

    def wait_for_reboot(self, old_info, timeout=None):
        """Wait until the agent answers again from a new boot."""
        state = {"seen_down": False}
        return self._wait_until(lambda info: self._is_new_boot(old_info, info, state["seen_down"]),
                                timeout, state)

    def reconnect(self, timeout=None):
        """Wait until the agent answers again, whether or not the rig rebooted.
        Returns the new Info."""
        return self._wait_until(lambda info: True, timeout, {"seen_down": False})

    def _wait_until(self, accept, timeout, state):
        timeout = timeout or self.boot_timeout
        deadline = time.monotonic() + timeout
        while True:
            try:
                info = self.connect(timeout=2.0)
                if accept(info):
                    return info
                self.close()            # e.g. still the old agent, before the reset happened
            except (OSError, RigLost):
                state["seen_down"] = True
            if time.monotonic() > deadline:
                self.on_unresponsive(self)
                deadline = time.monotonic() + timeout
            time.sleep(1.0)

    @staticmethod
    def _is_new_boot(old, new, seen_down):
        if old is None:
            return True
        if old.boot_id_known and new.boot_id_known:
            if new.boot_id != old.boot_id:
                return True
            # same kernel boot: only a fake-mode agent "reboots" by restarting
            return new.fake and new.instance != old.instance
        return seen_down


# ------------------------------------------------------------------ discovery

def discover(timeout=3.0, iface_addr="0.0.0.0"):
    """Listen for agent beacons (agent option -b). Returns a list of
    (host, port, boot_id, instance), one per agent heard.

    iface_addr -- the client's address on the rig's network (e.g. '10.77.0.1');
                  with the default, the client listens on its primary interface only.
    """
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM, socket.IPPROTO_UDP)
    s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    if hasattr(socket, "SO_REUSEPORT"):
        s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEPORT, 1)
    s.bind(("", P.BEACON_PORT))
    mreq = socket.inet_aton(P.BEACON_GROUP) + socket.inet_aton(iface_addr)
    s.setsockopt(socket.IPPROTO_IP, socket.IP_ADD_MEMBERSHIP, mreq)
    found = {}
    deadline = time.monotonic() + timeout
    try:
        while (left := deadline - time.monotonic()) > 0:
            s.settimeout(left)
            try:
                data, (host, _) = s.recvfrom(256)
            except socket.timeout:
                break
            try:
                b = P.decode_struct("Beacon", data)
            except P.ProtocolError:
                continue
            if b["magic"] == P.BEACON_MAGIC:
                found[host] = (host, b["tcp_port"], b["boot_id"].hex(), b["instance"])
    finally:
        s.close()
    return list(found.values())
