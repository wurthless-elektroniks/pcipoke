"""Recording what a test run sends to the rig, for replay elsewhere (MAME).

A recording is two files in the results directory:

  stream.txt  one line per command, plain text, easy to parse from Lua
  stream.bin  the bytes of block writes and of block reads, referenced by offset

Addresses are recorded relative to the PCI device and BAR they fall in, so a
replayer can put them wherever the other machine assigned that device's BARs.
Devices are named by their rig bus:device.function in the ops and identified
by vendor:device in the "dev" lines; a replayer matches them by ID.

Format, version 1. Tokens are separated by single spaces; numbers are hex
without 0x unless noted; "-" means absent.

  pcipoke-stream 1
  rig HOST BOOT_ID
  dev BDF VENDOR DEVICE BAR... (7 entries BAR0-5 and ROM: START:SIZE:FLAGS, or -)
                               written at the start and again whenever the
                               rig's INFO changes (after a reboot)
  sec KIND TEST CASE           a section starts: KIND boot/setup/case, TEST and
                               CASE percent-encoded (spaces etc.), - if none
  note KIND KEY=VALUE...       a hint from the test for whoever reads the
                               results (e.g. "note image format=rgb565
                               pitch=800": the next block read is a picture)
  w  BDF BAR OFF WIDTH VALUE   memory write
  r  BDF BAR OFF WIDTH VALUE   memory read; VALUE is what the rig returned
  o  BDF BAR OFF WIDTH VALUE   I/O write (OFF within the I/O BAR)
  i  BDF BAR OFF WIDTH VALUE   I/O read
  cw BDF REG WIDTH VALUE       configuration write
  cr BDF REG WIDTH VALUE       configuration read
  p  BDF BAR OFF WIDTH MASK EXPECT TIMEOUT_US VALUE OK
                               poll; VALUE is the last value the rig read
                               (also on a timeout), OK 1 or 0
  bw BDF BAR OFF WIDTH LENGTH BINOFF
                               block write of LENGTH bytes at BINOFF in stream.bin
  br BDF BAR OFF WIDTH ROW_BYTES PITCH ROWS BINOFF
                               block read; the rig's ROW_BYTES*ROWS bytes at
                               BINOFF in stream.bin
  d  MICROSECONDS              delay
  reboot MODE                  the rig was reset
  An address in no device's BAR (the DMA region, say) is recorded with BDF
  and BAR "-" and OFF the physical address. A command the rig refused ends in
  "!NAME" (AgentError name; POLL timeouts are OK 0 instead); its VALUE is "-".

The runner records with --record (see runner.py); everything goes through
Rig, so library code outside tests (boot hooks, setup) is recorded too.
"""
import os
import urllib.parse

from . import proto as P
from .rig import format_bdf

STREAM_VERSION = 1


def _h(v):
    return format(v, "x")


def _q(text):
    return "-" if text is None else (urllib.parse.quote(str(text), safe="") or "-")


def unquote(token):
    return None if token == "-" else urllib.parse.unquote(token)


class Recorder:
    """Writes stream.txt/stream.bin for a Rig. Attach with rig.recorder = Recorder(...)."""

    def __init__(self, directory, rig):
        os.makedirs(directory, exist_ok=True)
        self.rig = rig
        self.txt = open(os.path.join(directory, "stream.txt"), "w")
        self.bin = open(os.path.join(directory, "stream.bin"), "wb")
        self.bin_size = 0
        self._info = None
        self._mem = []          # (start, end, bdf name, bar index)
        self._io = []
        self.txt.write(f"pcipoke-stream {STREAM_VERSION}\n")
        self.txt.write(f"rig {rig.host} {rig.info.boot_id if rig.info else '-'}\n")
        self._refresh()

    def close(self):
        if self.txt:
            self.txt.close()
            self.bin.close()
            self.txt = self.bin = None

    # ---------------------------------------------------- devices

    def _refresh(self):
        """Write dev lines and rebuild the address map if INFO changed."""
        info = self.rig.info
        if info is None or info is self._info:
            return
        self._info = info
        self._mem, self._io = [], []
        for d in info.devices:
            bars = []
            for b in d.bars:
                if b.assigned:
                    bars.append(f"{_h(b.start)}:{_h(b.size)}:{_h(b.flags)}")
                    (self._io if b.is_io else self._mem).append((b.start, b.end, d.name, b.index))
                else:
                    bars.append("-")
            self.txt.write(f"dev {d.name} {d.vendor:04x} {d.device:04x} {' '.join(bars)}\n")

    def _locate(self, table, addr, length):
        for start, end, name, index in table:
            if start <= addr and addr + max(length, 1) - 1 <= end:
                return f"{name} {index} {_h(addr - start)}"
        return f"- - {_h(addr)}"

    # ---------------------------------------------------- what tests and the runner add

    def section(self, kind, test=None, case=None):
        self._refresh()
        self.txt.write(f"sec {kind} {_q(test)} {_q(case)}\n")

    def note(self, kind, **fields):
        items = " ".join(f"{k}={_q(v) if not isinstance(v, int) else v}" for k, v in fields.items())
        self.txt.write(f"note {kind}{' ' + items if items else ''}\n")

    def reboot(self, mode):
        self.txt.write(f"reboot {mode}\n")

    # ---------------------------------------------------- commands (called by Rig and Batch)

    def _blob(self, data):
        off = self.bin_size
        self.bin.write(data)
        self.bin_size += len(data)
        return off

    def command(self, cmd, fields, reply=None, error=None):
        """Record one command the rig ran (reply) or refused (error, an AgentError)."""
        self._refresh()
        f, name = fields, P.Cmd(cmd).name
        failed = error is not None and not (name == "POLL" and error.name == "TIMEOUT")
        tail = f" !{error.name}" if failed else ""

        def val(key="value"):
            return "-" if reply is None else _h(reply[key])

        if name == "RD":
            line = f"r {self._locate(self._mem, f['addr'], f['width'])} {f['width']} {val()}"
        elif name == "WR":
            line = f"w {self._locate(self._mem, f['addr'], f['width'])} {f['width']} {_h(f['value'])}"
        elif name == "IN":
            line = f"i {self._locate(self._io, f['port'], f['width'])} {f['width']} {val()}"
        elif name == "OUT":
            line = f"o {self._locate(self._io, f['port'], f['width'])} {f['width']} {_h(f['value'])}"
        elif name == "CFG_RD":
            line = f"cr {format_bdf(f['bdf'])} {_h(f['offset'])} {f['width']} {val()}"
        elif name == "CFG_WR":
            line = f"cw {format_bdf(f['bdf'])} {_h(f['offset'])} {f['width']} {_h(f['value'])}"
        elif name == "POLL":
            if reply is not None:
                value, ok = _h(reply["value"]), 1
            elif error is not None and error.name == "TIMEOUT":
                value, ok = _h(error.detail), 0
            else:
                value, ok = "-", 0
            line = (f"p {self._locate(self._mem, f['addr'], f['width'])} {f['width']} {_h(f['mask'])} "
                    f"{_h(f['expect'])} {_h(f['timeout_us'])} {value} {ok}")
        elif name == "BLK_WR":
            data = f["data"]
            line = (f"bw {self._locate(self._mem, f['addr'], len(data))} {f['width']} {_h(len(data))} "
                    f"{_h(self._blob(data))}")
        elif name == "BLK_RD":
            span = (f["rows"] - 1) * f["pitch"] + f["row_bytes"] if f["rows"] else 0
            binoff = "-" if reply is None else _h(self._blob(reply["data"]))
            line = (f"br {self._locate(self._mem, f['addr'], span)} {f['width']} {_h(f['row_bytes'])} "
                    f"{_h(f['pitch'])} {_h(f['rows'])} {binoff}")
        elif name == "DELAY":
            line = f"d {_h(f['us'])}"
        else:
            return                          # INFO, PING, BATCH, REBOOT (see reboot())
        self.txt.write(line + tail + "\n")


# ------------------------------------------------------------ reading

class Op:
    """One parsed stream line. kind is the first token; fields by name."""

    __slots__ = ("line", "kind", "args", "section", "error")

    def __init__(self, line, kind, args, section, error):
        self.line, self.kind, self.args, self.section, self.error = line, kind, args, section, error

    def __repr__(self):
        return f"<Op {self.line} {self.kind} {self.args}>"


OP_FIELDS = {
    "w": ("bdf", "bar", "off", "width", "value"),
    "r": ("bdf", "bar", "off", "width", "value"),
    "o": ("bdf", "bar", "off", "width", "value"),
    "i": ("bdf", "bar", "off", "width", "value"),
    "cw": ("bdf", "reg", "width", "value"),
    "cr": ("bdf", "reg", "width", "value"),
    "p": ("bdf", "bar", "off", "width", "mask", "expect", "timeout_us", "value", "ok"),
    "bw": ("bdf", "bar", "off", "width", "length", "binoff"),
    "br": ("bdf", "bar", "off", "width", "row_bytes", "pitch", "rows", "binoff"),
    "d": ("us",),
}
_TEXT_FIELDS = {"bdf"}
READ_KINDS = ("r", "i", "cr", "p", "br")


def _num(token):
    return None if token == "-" else int(token, 16)


def read_stream(path):
    """Parse stream.txt: returns (header dict, devices {bdf: (vendor, device, bars)}, ops).
    Each Op has .section = (kind, test, case) of the section it's in, notes
    attached to the following block read as op.args['note'] (a dict)."""
    header, devices, ops = {}, {}, []
    section, pending_note = ("-", None, None), None
    with open(path) as f:
        for n, raw in enumerate(f, 1):
            tok = raw.split()
            if not tok:
                continue
            kind = tok[0]
            if kind == "pcipoke-stream":
                header["version"] = int(tok[1])
            elif kind == "rig":
                header["host"], header["boot_id"] = tok[1], tok[2]
            elif kind == "dev":
                devices[tok[1]] = (int(tok[2], 16), int(tok[3], 16), tok[4:])
            elif kind == "sec":
                section = (tok[1], unquote(tok[2]), unquote(tok[3]))
                pending_note = None
            elif kind == "note":
                note = {"kind": tok[1]}
                for item in tok[2:]:
                    k, _, v = item.partition("=")
                    note[k] = int(v) if v.lstrip("-").isdigit() else urllib.parse.unquote(v)
                pending_note = note
                ops.append(Op(n, "note", note, section, None))
            elif kind in OP_FIELDS:
                error = None
                if tok[-1].startswith("!"):
                    error = tok.pop()[1:]
                args = {}
                for name, t in zip(OP_FIELDS[kind], tok[1:]):
                    args[name] = t if name in _TEXT_FIELDS else _num(t)
                if kind == "br" and pending_note is not None:
                    args["note"] = pending_note
                    pending_note = None
                ops.append(Op(n, kind, args, section, error))
            elif kind == "reboot":
                ops.append(Op(n, "reboot", {"mode": int(tok[1])}, section, None))
    return header, devices, ops
