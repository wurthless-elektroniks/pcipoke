#!/usr/bin/env python3
"""Generate the C and Python protocol glue from protocol.toml.

    python3 tools/gen_proto.py            # writes agent/proto.h and client/pcipoke/proto.py
    python3 tools/gen_proto.py --check    # exits 1 if the generated files are out of date

Needs Python 3.11+ (tomllib), or an older Python with the tomli package.
"""
import ipaddress
import re
import sys
from pathlib import Path

try:
    import tomllib                      # Python 3.11+
except ModuleNotFoundError:
    try:
        import tomli as tomllib         # pip install tomli, for older Pythons
    except ModuleNotFoundError:
        sys.exit("gen_proto.py needs Python 3.11+ (or the tomli package); "
                 "macOS's /usr/bin/python3 is too old, use Homebrew's python3")

ROOT = Path(__file__).resolve().parent.parent
SPEC = ROOT / "protocol.toml"
C_OUT = ROOT / "agent" / "proto.h"
PY_OUT = ROOT / "client" / "pcipoke" / "proto.py"

SCALARS = {"u8": 1, "u16": 2, "u32": 4}
C_SCALAR = {"u8": "uint8_t", "u16": "uint16_t", "u32": "uint32_t"}
TYPE_RE = re.compile(r"^(\w+)(?:\[(\d+|\*)\])?$")


class SpecError(Exception):
    pass


def snake(name):
    return re.sub(r"(?<=[a-z0-9])(?=[A-Z])", "_", name).lower()


def parse_type(t, structs):
    """Return (kind, base, count, size) where kind is scalar/bytes/struct and
    count is an int, None (single value) or '*' (rest of payload)."""
    m = TYPE_RE.match(t)
    if not m:
        raise SpecError(f"bad type {t!r}")
    base, count = m.group(1), m.group(2)
    if count is not None and count != "*":
        count = int(count)
    if base in SCALARS:
        if count is not None:
            raise SpecError(f"arrays of scalars are not supported: {t!r}")
        return "scalar", base, None, SCALARS[base]
    if base == "bytes":
        if count is None:
            raise SpecError("bytes needs a length: bytes[N] or bytes[*]")
        return "bytes", base, count, (0 if count == "*" else count)
    if base in structs:
        size = structs[base]["size"]
        if count is None:
            return "struct", base, None, size
        return "struct", base, count, (0 if count == "*" else size * count)
    raise SpecError(f"unknown type {base!r}")


def check_fields(owner, fields, structs):
    out, offset = [], 0
    names = set()
    for i, f in enumerate(fields):
        name, t = f["name"], f["type"]
        if name in names:
            raise SpecError(f"{owner}: duplicate field {name!r}")
        names.add(name)
        kind, base, count, size = parse_type(t, structs)
        if count == "*" and i != len(fields) - 1:
            raise SpecError(f"{owner}: {name} has [*] but is not the last field")
        out.append(dict(name=name, type=t, kind=kind, base=base, count=count,
                        size=size, offset=offset, doc=f.get("doc", "")))
        offset += size
    variable = bool(out) and out[-1]["count"] == "*"
    return out, offset, variable


def load_spec():
    spec = tomllib.loads(SPEC.read_text())
    proto = spec["protocol"]
    structs = {}
    for s in spec.get("struct", []):
        fields, size, variable = check_fields(s["name"], s["fields"], structs)
        if variable:
            raise SpecError(f"struct {s['name']} may not end in [*]")
        structs[s["name"]] = dict(name=s["name"], doc=s.get("doc", ""), fields=fields, size=size)
    errors = spec.get("error", [])
    commands = []
    codes = set()
    for c in spec.get("command", []):
        if c["code"] in codes:
            raise SpecError(f"duplicate command code {c['code']:#x}")
        codes.add(c["code"])
        req, req_size, req_var = check_fields(c["name"] + " request", c.get("request", []), structs)
        rep, rep_size, rep_var = check_fields(c["name"] + " reply", c.get("reply", []), structs)
        commands.append(dict(name=c["name"], code=c["code"], doc=c.get("doc", ""),
                             reply_only=c.get("reply_only", False),
                             req=req, req_size=req_size, req_var=req_var,
                             rep=rep, rep_size=rep_size, rep_var=rep_var))
    return proto, structs, errors, commands


# ---------------------------------------------------------------- C

def c_field(f):
    if f["kind"] == "scalar":
        return f"    {C_SCALAR[f['base']]} {f['name']};"
    if f["kind"] == "bytes":
        return f"    uint8_t {f['name']}[{f['count']}];"
    ctype = f"struct pp_{snake(f['base'])}"
    if f["count"] is None:
        return f"    {ctype} {f['name']};"
    return f"    {ctype} {f['name']}[{f['count']}];"


def c_struct(cname, fields, size, comment):
    fixed = [f for f in fields if f["count"] != "*"]
    lines = [f"/* {comment} */"] if comment else []
    upper = cname.upper()
    if fixed:
        lines.append(f"struct {cname} {{")
        for f in fixed:
            doc = f"  /* {f['doc']} */" if f["doc"] else ""
            lines.append(c_field(f) + doc)
        lines.append("} __attribute__((packed));")
        lines.append(f"_Static_assert(sizeof(struct {cname}) == {size}, \"{cname} size\");")
    lines.append(f"#define {upper}_SIZE {size}")
    if fields and fields[-1]["count"] == "*":
        f = fields[-1]
        what = "raw bytes" if f["kind"] == "bytes" else f"struct pp_{snake(f['base'])}[]"
        lines.append(f"#define {upper}_VARIABLE 1  /* followed by {f['name']}: {what} */")
    return "\n".join(lines)


def gen_c(proto, structs, errors, commands):
    group = ipaddress.IPv4Address(proto["beacon_group"]).packed
    group_le = int.from_bytes(group, "little")
    out = [
        "/* Generated by tools/gen_proto.py from protocol.toml. Do not edit. */",
        "#ifndef PCIPOKE_PROTO_H",
        "#define PCIPOKE_PROTO_H",
        "",
        "#include <stdint.h>",
        "",
        "/* All multi-byte fields are little-endian; these structs match the wire",
        "   layout directly on a little-endian host (the agent is x86 only). */",
        "",
        f"#define PP_PROTO_VERSION {proto['version']}",
        f"#define PP_TCP_PORT {proto['tcp_port']}",
        f"#define PP_HEADER_SIZE {proto['header_size']}",
        f"#define PP_MAX_PAYLOAD 0x{proto['max_payload']:X}u",
        f"#define PP_MAX_BUFFERED {proto['max_buffered']}u",
        f"#define PP_BEACON_GROUP \"{proto['beacon_group']}\"",
        f"#define PP_BEACON_GROUP_S_ADDR 0x{group_le:08X}u  /* value for sin_addr.s_addr on a little-endian host */",
        f"#define PP_BEACON_PORT {proto['beacon_port']}",
        f"#define PP_BEACON_MAGIC 0x{proto['beacon_magic']:08X}u",
        "",
        "enum pp_cmd {",
    ]
    for c in commands:
        first = c["doc"].split(". ")[0].rstrip(".")
        out.append(f"    PP_CMD_{c['name']} = 0x{c['code']:02X},  /* {first} */")
    out += ["};", "", "enum pp_err {"]
    for e in errors:
        out.append(f"    PP_ERR_{e['name']} = {e['code']},  /* {e['doc']} */")
    out += ["};", ""]
    for s in structs.values():
        out.append(c_struct(f"pp_{snake(s['name'])}", s["fields"], s["size"], s["doc"]))
        out.append("")
    for c in commands:
        base = f"pp_{c['name'].lower()}"
        if not c["reply_only"]:
            out.append(c_struct(base + "_req", c["req"], c["req_size"], f"{c['name']} request"))
            out.append("")
        out.append(c_struct(base + "_rep", c["rep"], c["rep_size"], f"{c['name']} reply"))
        out.append("")
    out.append("#endif")
    return "\n".join(out) + "\n"


# ---------------------------------------------------------------- Python

PY_RUNTIME = r'''

import enum
import struct as _struct

_SCALAR_FMT = {"u8": "B", "u16": "H", "u32": "I"}


class Cmd(enum.IntEnum):
@@CMD_ENUM@@


class Err(enum.IntEnum):
@@ERR_ENUM@@


class ProtocolError(Exception):
    """Malformed message (wrong length, unknown type)."""


def _encode(fields, values, owner):
    out = bytearray()
    for name, typ, kind, base, count in fields:
        if name not in values:
            raise ProtocolError(f"{owner}: missing field {name!r}")
        v = values[name]
        if kind == "scalar":
            out += _struct.pack("<" + _SCALAR_FMT[base], v)
        elif kind == "bytes":
            v = bytes(v)
            if count != "*" and len(v) != count:
                raise ProtocolError(f"{owner}.{name}: need {count} bytes, got {len(v)}")
            out += v
        else:
            sub = STRUCTS[base]
            items = [v] if count is None else list(v)
            if count not in (None, "*") and len(items) != count:
                raise ProtocolError(f"{owner}.{name}: need {count} items, got {len(items)}")
            for item in items:
                out += _encode(sub["fields"], item, base)
    for name in values:
        if name not in {f[0] for f in fields}:
            raise ProtocolError(f"{owner}: unknown field {name!r}")
    return bytes(out)


def _decode(fields, data, pos, owner):
    """Decode fields from data starting at pos. Returns (dict, new_pos)."""
    out = {}
    for name, typ, kind, base, count in fields:
        if kind == "scalar":
            fmt = "<" + _SCALAR_FMT[base]
            size = _struct.calcsize(fmt)
            if pos + size > len(data):
                raise ProtocolError(f"{owner}.{name}: truncated")
            out[name] = _struct.unpack_from(fmt, data, pos)[0]
            pos += size
        elif kind == "bytes":
            n = len(data) - pos if count == "*" else count
            if pos + n > len(data):
                raise ProtocolError(f"{owner}.{name}: truncated")
            out[name] = bytes(data[pos:pos + n])
            pos += n
        else:
            sub = STRUCTS[base]
            if count is None:
                out[name], pos = _decode(sub["fields"], data, pos, base)
            else:
                if count == "*":
                    rest = len(data) - pos
                    if rest % sub["size"]:
                        raise ProtocolError(f"{owner}.{name}: {rest} bytes is not a whole number of {base}")
                    n = rest // sub["size"]
                else:
                    n = count
                items = []
                for _ in range(n):
                    item, pos = _decode(sub["fields"], data, pos, base)
                    items.append(item)
                out[name] = items
    return out, pos


def encode_request(cmd, **values):
    """Payload bytes (no header) for a request."""
    c = COMMANDS[Cmd(cmd).name]
    return _encode(c["request"], values, c["name"] + " request")


def encode_reply(cmd, **values):
    c = COMMANDS[Cmd(cmd).name]
    return _encode(c["reply"], values, c["name"] + " reply")


def decode_request(cmd, payload):
    c = COMMANDS[Cmd(cmd).name]
    return _decode_whole(c["request"], payload, c["name"] + " request")


def decode_reply(cmd, payload):
    c = COMMANDS[Cmd(cmd).name]
    return _decode_whole(c["reply"], payload, c["name"] + " reply")


def decode_struct(name, data):
    s = STRUCTS[name]
    return _decode_whole(s["fields"], data, name)


def encode_struct(name, **values):
    s = STRUCTS[name]
    return _encode(s["fields"], values, name)


def _decode_whole(fields, payload, owner):
    out, pos = _decode(fields, payload, 0, owner)
    if pos != len(payload):
        raise ProtocolError(f"{owner}: {len(payload) - pos} unexpected trailing bytes")
    return out


def frame(cmd, payload=b""):
    """Header + payload."""
    if len(payload) > MAX_PAYLOAD:
        raise ProtocolError(f"payload of {len(payload)} bytes exceeds the u24 limit")
    return _struct.pack("<I", int(cmd) | (len(payload) << 8)) + payload


def parse_header(header):
    """(type, payload_length) from the 4 header bytes."""
    v = _struct.unpack("<I", header)[0]
    return v & 0xFF, v >> 8


def split_messages(data):
    """Split concatenated messages (a BATCH payload) into (type, payload) pairs."""
    out, pos = [], 0
    while pos < len(data):
        if pos + HEADER_SIZE > len(data):
            raise ProtocolError("truncated header in batch")
        typ, n = parse_header(data[pos:pos + HEADER_SIZE])
        pos += HEADER_SIZE
        if pos + n > len(data):
            raise ProtocolError("truncated payload in batch")
        out.append((typ, bytes(data[pos:pos + n])))
        pos += n
    return out
'''


def py_fields(fields):
    return "[" + ", ".join(
        repr((f["name"], f["type"], f["kind"], f["base"], f["count"])) for f in fields) + "]"


def gen_py(proto, structs, errors, commands):
    lines = [
        '"""Generated by tools/gen_proto.py from protocol.toml. Do not edit."""',
        "",
        f"PROTO_VERSION = {proto['version']}",
        f"TCP_PORT = {proto['tcp_port']}",
        f"HEADER_SIZE = {proto['header_size']}",
        f"MAX_PAYLOAD = 0x{proto['max_payload']:X}",
        f"MAX_BUFFERED = {proto['max_buffered']}",
        f"BEACON_GROUP = {proto['beacon_group']!r}",
        f"BEACON_PORT = {proto['beacon_port']}",
        f"BEACON_MAGIC = 0x{proto['beacon_magic']:08X}",
        "",
        "# field tuples: (name, type, kind, base, count)",
        "# request_fixed/reply_fixed: payload bytes before any trailing [*] field",
        "STRUCTS = {",
    ]
    for s in structs.values():
        lines.append(f"    {s['name']!r}: {{'size': {s['size']}, 'doc': {s['doc']!r},")
        lines.append(f"        'fields': {py_fields(s['fields'])}}},")
    lines.append("}")
    lines.append("")
    lines.append("COMMANDS = {")
    for c in commands:
        lines.append(f"    {c['name']!r}: {{'name': {c['name']!r}, 'code': 0x{c['code']:02X}, "
                     f"'reply_only': {c['reply_only']}, 'doc': {c['doc']!r},")
        lines.append(f"        'request_fixed': {c['req_size']}, 'reply_fixed': {c['rep_size']},")
        lines.append(f"        'request': {py_fields(c['req'])},")
        lines.append(f"        'reply': {py_fields(c['rep'])}}},")
    lines.append("}")
    lines.append("")
    lines.append("ERRORS = {")
    for e in errors:
        lines.append(f"    {e['code']}: ({e['name']!r}, {e['doc']!r}),")
    lines.append("}")
    cmd_enum = "\n".join(f"    {c['name']} = 0x{c['code']:02X}" for c in commands)
    err_enum = "\n".join(f"    {e['name']} = {e['code']}" for e in errors)
    return "\n".join(lines) + PY_RUNTIME.replace("@@CMD_ENUM@@", cmd_enum).replace("@@ERR_ENUM@@", err_enum)


def main():
    check = "--check" in sys.argv[1:]
    try:
        spec = load_spec()
    except (SpecError, KeyError) as e:
        sys.exit(f"protocol.toml: {e}")
    outputs = {C_OUT: gen_c(*spec), PY_OUT: gen_py(*spec)}
    stale = False
    for path, text in outputs.items():
        old = path.read_text() if path.exists() else None
        if old == text:
            continue
        stale = True
        if check:
            print(f"out of date: {path.relative_to(ROOT)}")
        else:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text)
            print(f"wrote {path.relative_to(ROOT)}")
    if check and stale:
        sys.exit(1)


if __name__ == "__main__":
    main()
