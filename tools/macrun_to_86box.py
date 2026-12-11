#!/usr/bin/env python3
"""Pack a rage2_macrun.py run on the real RAGE II+DVD, with the streams it replayed, into
one file for 86Box's Mach64 macrun test suite (tests/video/vid_ati_mach64_macrun_test.c).

usage: tools/macrun_to_86box.py RUN [--data DIR] [--out FILE]

  RUN     a pcipoke results directory from device-tests/rage2_macrun.py (results.jsonl,
          failures.jsonl, files/)
  --data  the replay data the run used (default device-tests/data/macrun_iic)
  --out   default RUN/macrun_86box.bin

The suite replays each case's stream through 86Box's draw engine, with the same preamble as
rage2_macrun.py, and compares every surface the card drew with what the card left there.
The card's surfaces come back whole from the run's logs: outside the logged bounding box
of non-zero pixels a surface is 0, inside it is the saved crop. Each one is checked
against the logged CRC here.

File layout, little-endian:
  "M64MRUN1", u32 case count, then per case
    u16 name length, name ("group/case"), u16 description length, description
    u8  rig status: 0 drew, 1 hung (no surfaces), 2 not in the run
    u32 op count, ops (6 bytes each: u16 tag, u32 value, as in the replay data)
    u32 VRAM write count, then per write: u32 op index, u32 offset, u32 length, bytes
    u32 surface count, then per surface:
      u32 offset, u32 pitch (pixels), u8 DP_PIX_WIDTH code, u8 kind (0 colour, 1 Z),
      u16 bytes per pixel, u32 CRC-32, u32 non-zero pixels, i32 x0, y0, x1, y1
      (inclusive, all -1 for an empty surface), u32 crop length, zlib crop
"""
import argparse
import gzip
import json
import os
import struct
import sys
import zlib

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
WIDTH, HEIGHT = 640, 480
Z_OFF_PITCH, Z_CNTL, DST_BRES_LNTH = 0x148, 0x14C, 0x120


def unwrap(v):
    """results.jsonl wraps integers as {"value": n, "hex": ...}."""
    if isinstance(v, dict) and "value" in v and set(v) <= {"value", "hex"}:
        return v["value"]
    if isinstance(v, dict):
        return {k: unwrap(x) for k, x in v.items()}
    if isinstance(v, list):
        return [unwrap(x) for x in v]
    return v


def rig_results(run):
    """{(group, case): {"surfaces": {offset: facts}, "files": {offset: path}}}, hung cases"""
    out = {}
    with open(os.path.join(run, "results.jsonl")) as f:
        for line in f:
            r = json.loads(line)
            if not r["test"].startswith("macrun_"):
                continue
            key = (r["test"][len("macrun_"):], r["case"])
            entry = out.setdefault(key, {"surfaces": {}, "files": {}})
            what = r["what"]
            if what.startswith("surface "):
                entry["surfaces"][int(what.split()[1], 16)] = unwrap(r["value"])
            elif what.startswith("file "):
                entry["files"][int(what.split()[1].split("_")[0], 16)] = os.path.join(run, r["value"])
    hung = set()
    path = os.path.join(run, "failures.jsonl")
    if os.path.exists(path):
        with open(path) as f:
            for line in f:
                r = json.loads(line)
                if r["test"].startswith("macrun_"):
                    hung.add((r["test"][len("macrun_"):], r["case"]))
    return out, hung


def z_offsets(ops):
    """Z buffers: Z_OFF_PITCH's offset at every trapezoid kick with Z on (as
    macrun_to_pcipoke.py finds them)."""
    z, z_off, z_cntl = set(), 0, 0
    for i in range(len(ops) // 6):
        tag, value = struct.unpack_from("<HI", ops, 6 * i)
        if tag & 0x1000:
            continue
        reg = tag & 0x3FC
        if reg == Z_OFF_PITCH:
            z_off = (value & 0xFFFFF) * 8
        elif reg == Z_CNTL:
            z_cntl = value
        elif reg == DST_BRES_LNTH and z_cntl & 0x101:
            z.add(z_off)
    return z


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("run")
    ap.add_argument("--data", default=os.path.join(ROOT, "device-tests", "data", "macrun_iic"))
    ap.add_argument("--out")
    o = ap.parse_args()
    out_path = o.out or os.path.join(o.run, "macrun_86box.bin")

    rig, hung = rig_results(o.run)
    with open(os.path.join(o.data, "index.json")) as f:
        groups = list(json.load(f)["groups"])

    body = bytearray()
    count, missing, bad_crc = 0, 0, 0
    stats = {}
    for group in groups:
        with gzip.open(os.path.join(o.data, group + ".jsonl.gz"), "rt") as f:
            cases = [json.loads(line) for line in f]
        for c in cases:
            case = c["id"].split("/", 2)[-1]
            key = (group, case)
            ops = bytes.fromhex(c["ops"])
            if key in hung:
                status = 1
            elif key in rig:
                status = 0
            else:
                status, missing = 2, missing + 1
            name = f"{group}/{case}".encode()
            desc = (c.get("desc") or "").encode()[:65535]
            body += struct.pack("<H", len(name)) + name + struct.pack("<H", len(desc)) + desc
            body += struct.pack("<BI", status, len(ops) // 6) + ops
            body += struct.pack("<I", len(c["vram"]))
            for index, off, hexdata in c["vram"]:
                data = bytes.fromhex(hexdata)
                body += struct.pack("<III", index, off, len(data)) + data
            surfaces = []
            if status == 0:
                zoffs = z_offsets(ops)
                entry = rig[key]
                for offset, pitch, code in c["surfaces"]:
                    facts = entry["surfaces"].get(offset)
                    if facts is None:
                        continue                       # MACRUN_SURFACES=front run
                    bpp = facts["bytes_per_pixel"]
                    bbox = facts["bbox"] or [-1, -1, -1, -1]
                    crop = b""
                    if facts["bbox"]:
                        with open(entry["files"][offset], "rb") as f:
                            crop = f.read()
                        # The card's whole surface, rebuilt, must give the logged CRC.
                        x0, y0, x1, y1 = bbox
                        raw = zlib.decompress(crop)
                        row, w = pitch * bpp, (x1 - x0 + 1) * bpp
                        full = bytearray(row * HEIGHT)
                        for y in range(y0, y1 + 1):
                            full[y * row + x0 * bpp:y * row + x0 * bpp + w] = raw[(y - y0) * w:(y - y0 + 1) * w]
                        if zlib.crc32(full) != facts["crc32"]:
                            bad_crc += 1
                            print(f"{group}/{case} {offset:#x}: rebuilt surface doesn't match the logged CRC",
                                  file=sys.stderr)
                    surfaces.append(struct.pack("<IIBBHII4iI", offset, pitch, code, 1 if offset in zoffs else 0,
                                                bpp, facts["crc32"], facts["nonzero_pixels"], *bbox, len(crop))
                                    + crop)
            body += struct.pack("<I", len(surfaces)) + b"".join(surfaces)
            count += 1
            s = stats.setdefault(group, [0, 0])
            s[0] += 1
            s[1] += len(surfaces)

    with open(out_path, "wb") as f:
        f.write(b"M64MRUN1" + struct.pack("<I", count) + body)
    for group, (n, surf) in stats.items():
        print(f"{group:10} {n:5} cases {surf:6} surfaces")
    print(f"{count} cases, {len(hung)} hung on the card, {missing} not in the run, "
          f"{bad_crc} surfaces failed the CRC check -> {out_path} ({os.path.getsize(out_path) >> 20} MB)")
    return 1 if bad_crc else 0


if __name__ == "__main__":
    sys.exit(main())
