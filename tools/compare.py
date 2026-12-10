#!/usr/bin/env python3
"""Compare a recorded rig run with its replay in MAME (engine probe plan, step 0c).

    ./pcipoke-test device-tests/rage128_2d.py --record          # on the rig
    PCIPOKE_STREAM=$PWD/results/RUN/stream.txt mame macyosemite \\
        -autoboot_script tools/mame/pcipoke_replay.lua -autoboot_delay 30
    ./pcipoke-compare results/RUN

Pairs every read in stream.txt (what the real card returned) with the same
line in mame.txt (what MAME returned):

  r, i, cr   values, compared whole
  p          polls, compared on whether the condition held (status registers
             legitimately differ in their other bits); the values are shown
  br         block reads, compared byte for byte

and writes, in RUN/compare/:

  diffs.jsonl   one JSON object per difference: the section (boot/setup/case,
                test, case), the stream line, the device, BAR, offset and
                register name, both values and their XOR, or for blocks the
                number of differing bytes and the first difference
  summary.json  per test and case: reads compared, reads that differ, skipped
  LINE-rig.png, LINE-mame.png, LINE-diff.png
                for a differing block read that the test marked as a picture
                (t.stream_note("image", format=..., pitch=...)); the diff image
                is the rig's picture dimmed with differing pixels in red

An image note may also say undefined="x,y,w,h": pixels whose result the card
doesn't define (a copy over its own source run the wrong way, say). They're
left out of the comparison and counted as "undefined" in the summary.

Register names come from modules with a REGISTER_NAMES table,
{(vendor, device): {bar: {offset: name}}} (default: device-tests/_rage128.py);
the same modules may have a COMPARE_IGNORE table, {(vendor, device): {bar:
{offset: mask}}}, of bits not compared (status bits that depend on timing).
Reads the rig refused, and lines MAME skipped, are counted, not compared.

Exit status: 0 no differences, 1 differences, 2 couldn't compare.
"""
import argparse
import importlib.util
import json
import os
import struct
import sys
import zlib

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "client"))
from pcipoke.stream import READ_KINDS, read_stream  # noqa: E402

DEFAULT_NAMES = [os.path.join(ROOT, "device-tests", "_rage128.py")]


# ------------------------------------------------------------ MAME's side

def read_mame(path):
    """mame.txt -> ({line: tokens}, comment lines)"""
    results, comments = {}, []
    with open(path) as f:
        for raw in f:
            raw = raw.rstrip("\n")
            if not raw:
                continue
            if raw.startswith("#"):
                comments.append(raw[1:].strip())
                continue
            tok = raw.split()
            results[int(tok[0])] = tok[1:]
    return results, comments


# ------------------------------------------------------------ register names

def load_names(paths):
    """(names, ignore masks) from the modules' REGISTER_NAMES and COMPARE_IGNORE."""
    names, ignore = {}, {}
    for i, path in enumerate(paths):
        if not os.path.exists(path):
            continue
        spec = importlib.util.spec_from_file_location(f"pcipoke_names_{i}", path)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        for table, attr in ((names, "REGISTER_NAMES"), (ignore, "COMPARE_IGNORE")):
            for key, bars in getattr(module, attr, {}).items():
                for bar, regs in bars.items():
                    table.setdefault(key, {}).setdefault(bar, {}).update(regs)
    return names, ignore


def reg_lookup(tables, devices, bdf, bar, off):
    dev = devices.get(bdf)
    if dev is None or bar is None:
        return None
    table = tables.get((dev[0], dev[1]), {}).get(bar)
    if not table:
        return None
    return table.get(off & ~3) or table.get(off & 0x1FFC)


# ------------------------------------------------------------ pictures

FORMATS = {"8bpp": 1, "argb1555": 2, "rgb565": 2, "rgb888": 3, "argb8888": 4}


def to_rgb(data, fmt):
    """Pixels of a known format -> list of (r, g, b)."""
    bpp = FORMATS[fmt]
    out = []
    for i in range(0, len(data) - bpp + 1, bpp):
        v = int.from_bytes(data[i:i + bpp], "little")
        if fmt == "8bpp":
            out.append((v, v, v))
        elif fmt == "argb1555":
            out.append((((v >> 10) & 31) * 255 // 31, ((v >> 5) & 31) * 255 // 31, (v & 31) * 255 // 31))
        elif fmt == "rgb565":
            out.append((((v >> 11) & 31) * 255 // 31, ((v >> 5) & 63) * 255 // 63, (v & 31) * 255 // 31))
        else:
            out.append(((v >> 16) & 255, (v >> 8) & 255, v & 255))
    return out


def write_png(path, width, height, pixels):
    raw = bytearray()
    for y in range(height):
        raw.append(0)
        for r, g, b in pixels[y * width:(y + 1) * width]:
            raw += bytes((r, g, b))

    def chunk(kind, data):
        c = kind + data
        return struct.pack(">I", len(data)) + c + struct.pack(">I", zlib.crc32(c) & 0xFFFFFFFF)

    with open(path, "wb") as f:
        f.write(b"\x89PNG\r\n\x1a\n")
        f.write(chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)))
        f.write(chunk(b"IDAT", zlib.compress(bytes(raw), 6)))
        f.write(chunk(b"IEND", b""))


def pictures(outdir, line, rig, mame, note, row_bytes, rows):
    """Write LINE-{rig,mame,diff}.png for a block read marked as an image."""
    fmt = note.get("format")
    if fmt not in FORMATS:
        return None
    bpp = FORMATS[fmt]
    pitch = note.get("pitch") or row_bytes
    width = pitch // bpp
    height = len(rig) // pitch if pitch else 0
    if not width or not height:
        return None
    size = width * height * bpp
    a, b = to_rgb(rig[:size], fmt), to_rgb(mame[:size], fmt)
    diff = [(255, 0, 0) if p != q else (p[0] // 3, p[1] // 3, p[2] // 3) for p, q in zip(a, b)]
    names = {}
    for kind, px in (("rig", a), ("mame", b), ("diff", diff)):
        name = f"{line}-{kind}.png"
        write_png(os.path.join(outdir, name), width, height, px)
        names[kind] = name
    return names


# ------------------------------------------------------------ comparing

def mask_undefined(rig, mame, note):
    """Copy the rig's bytes over MAME's inside an image note's undefined
    rectangle, so they compare equal. Returns (mame bytes, bytes masked)."""
    spec = note.get("undefined") if note else None
    if not spec or note.get("format") not in FORMATS:
        return mame, 0
    x, y, w, h = (int(v) for v in str(spec).split(","))
    bpp, pitch = FORMATS[note["format"]], note.get("pitch")
    out, masked = bytearray(mame), 0
    for row in range(y, y + h):
        lo, hi = row * pitch + x * bpp, row * pitch + (x + w) * bpp
        if hi <= min(len(rig), len(out)):
            out[lo:hi] = rig[lo:hi]
            masked += hi - lo
    return bytes(out), masked


def first_difference(a, b):
    n = min(len(a), len(b))
    diffs = sum(1 for i in range(n) if a[i] != b[i]) + abs(len(a) - len(b))
    first = next((i for i in range(n) if a[i] != b[i]), n if len(a) != len(b) else None)
    out = {"bytes": len(a), "differing_bytes": diffs}
    if first is not None:
        lo = max(0, first - 8)
        out.update(first_diff=first, context_offset=lo, rig_at=a[lo:lo + 32].hex(), mame_at=b[lo:lo + 32].hex())
    return out


def compare(run, names_paths=DEFAULT_NAMES, out=sys.stdout, max_shown=20):
    stream_txt = os.path.join(run, "stream.txt")
    mame_txt = os.path.join(run, "mame.txt")
    for p in (stream_txt, mame_txt):
        if not os.path.exists(p):
            print(f"compare: {p} is missing", file=out)
            return 2
    header, devices, ops = read_stream(stream_txt)
    mame, comments = read_mame(mame_txt)
    failed = [c for c in comments if c.startswith("FAILED")]
    if failed:
        print(f"compare: the replay failed: {failed[0]}", file=out)
    names, ignore = load_names(names_paths)
    with open(os.path.join(run, "stream.bin"), "rb") as f:
        rig_bin = f.read()
    mame_bin_path = os.path.join(run, "mame.bin")
    mame_bin = open(mame_bin_path, "rb").read() if os.path.exists(mame_bin_path) else b""
    outdir = os.path.join(run, "compare")
    os.makedirs(outdir, exist_ok=True)

    summary, diffs = {}, []
    totals = {"compared": 0, "differ": 0, "skipped": 0, "refused": 0, "missing": 0, "ignored_bits": 0,
              "undefined_bytes": 0}
    for op in ops:
        if op.kind not in READ_KINDS:
            continue
        kind_, test, case = op.section
        key = f"{test or '(' + kind_ + ')'}" + (f"[{case}]" if case is not None else "")
        s = summary.setdefault(key, {"section": kind_, "test": test, "case": case,
                                     "compared": 0, "differ": 0, "skipped": 0})
        m = mame.get(op.line)
        if op.error:
            totals["refused"] += 1
            s["skipped"] += 1
            continue
        if m is None:
            totals["missing"] += 1
            s["skipped"] += 1
            continue
        if m[0] == "skip":
            totals["skipped"] += 1
            s["skipped"] += 1
            continue
        a = op.args
        rec = {"section": kind_, "test": test, "case": case, "line": op.line, "op": op.kind, "device": a["bdf"]}
        if "bar" in a:
            rec.update(bar=a["bar"], off=hex(a["off"]))
            name = reg_lookup(names, devices, a["bdf"], a["bar"], a["off"])
            if name:
                rec["register"] = name
        elif "reg" in a:
            rec["config"] = hex(a["reg"])
        rec["width"] = a.get("width")

        differs = False
        if op.kind in ("r", "i", "cr"):
            rig, mv = a["value"], int(m[0], 16)
            skip_bits = (reg_lookup(ignore, devices, a["bdf"], a["bar"], a["off"]) or 0) if "bar" in a else 0
            if skip_bits and (rig ^ mv) & skip_bits:
                totals["ignored_bits"] += 1
            if (rig ^ mv) & ~skip_bits:
                differs = True
                rec.update(rig=hex(rig), mame=hex(mv), xor=hex(rig ^ mv))
                if skip_bits:
                    rec["ignored_bits"] = hex(skip_bits)
        elif op.kind == "p":
            rig_ok, mame_ok = a["ok"], int(m[1])
            if rig_ok != mame_ok:
                differs = True
                rec.update(mask=hex(a["mask"]), expect=hex(a["expect"]), rig=hex(a["value"]), mame=hex(int(m[0], 16)),
                           rig_ok=bool(rig_ok), mame_ok=bool(mame_ok))
        elif op.kind == "br":
            length = a["row_bytes"] * a["rows"]
            rig = rig_bin[a["binoff"]:a["binoff"] + length]
            off, ln = int(m[1], 16), int(m[2], 16)
            mv, masked = mask_undefined(rig, mame_bin[off:off + ln], a.get("note"))
            if masked:
                totals["undefined_bytes"] += masked
            if rig != mv:
                differs = True
                rec.update(first_difference(rig, mv))
                note = a.get("note")
                if note and note.get("kind") == "image":
                    pngs = pictures(outdir, op.line, rig, mv, note, a["row_bytes"], a["rows"])
                    if pngs:
                        rec["png"] = pngs
        s["compared"] += 1
        totals["compared"] += 1
        if differs:
            s["differ"] += 1
            totals["differ"] += 1
            diffs.append(rec)

    with open(os.path.join(outdir, "diffs.jsonl"), "w") as f:
        for rec in diffs:
            f.write(json.dumps(rec) + "\n")
    with open(os.path.join(outdir, "summary.json"), "w") as f:
        json.dump({"rig": header, "mame": comments[:1], "totals": totals, "sections": summary}, f, indent=1)

    print(f"compared {totals['compared']} reads: {totals['differ']} differ; "
          f"{totals['skipped']} skipped by the replay, {totals['refused']} refused by the rig, "
          f"{totals['missing']} missing from mame.txt"
          + (f"; {totals['ignored_bits']} differed only in ignored status bits" if totals["ignored_bits"] else "")
          + (f"; {totals['undefined_bytes']} bytes in undefined rectangles not compared"
             if totals["undefined_bytes"] else ""),
          file=out)
    by_test = {}
    for s in summary.values():
        t = by_test.setdefault(s["test"] or f"({s['section']})", [0, 0, 0])
        t[0] += 1
        t[1] += s["differ"] > 0
        t[2] += s["differ"]
    for test, (n, bad, nd) in by_test.items():
        print(f"  {test:<32} {n} sections, {bad} with differences ({nd} reads)", file=out)
    for rec in diffs[:max_shown]:
        where = rec.get("register") or (f"BAR{rec['bar']}+{rec['off']}" if "bar" in rec else f"config {rec.get('config')}")
        what = (f"rig {rec['rig']}, MAME {rec['mame']}" if "rig" in rec and rec["op"] != "p"
                else f"poll {'met' if rec.get('rig_ok') else 'timed out'} on the rig, "
                     f"{'met' if rec.get('mame_ok') else 'not met'} in MAME (rig {rec.get('rig')}, MAME {rec.get('mame')})"
                if rec["op"] == "p" else f"{rec['differing_bytes']} of {rec['bytes']} bytes differ"
                + (f", PNGs {rec['png']['diff']}" if "png" in rec else ""))
        case = f"[{rec['case']}]" if rec["case"] is not None else ""
        print(f"    {rec['test'] or rec['section']}{case} line {rec['line']}: {where}: {what}", file=out)
    if len(diffs) > max_shown:
        print(f"    ... {len(diffs) - max_shown} more in {os.path.join(outdir, 'diffs.jsonl')}", file=out)
    return 1 if diffs or failed else 0


def main(argv=None):
    ap = argparse.ArgumentParser(prog="pcipoke-compare", description=__doc__.split("\n\n")[0],
                                 formatter_class=argparse.RawDescriptionHelpFormatter, epilog=__doc__)
    ap.add_argument("run", help="results directory with stream.txt and mame.txt")
    ap.add_argument("--names", action="append", metavar="FILE",
                    help="Python file with a REGISTER_NAMES table (default device-tests/_rage128.py)")
    ap.add_argument("--show", type=int, default=20, help="differences to print (default 20)")
    o = ap.parse_args(argv)
    return compare(o.run, o.names or DEFAULT_NAMES, max_shown=o.show)


if __name__ == "__main__":
    sys.exit(main())
