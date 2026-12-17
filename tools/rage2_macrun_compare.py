#!/usr/bin/env python3
"""Compare two rage2_macrun.py runs surface by surface: the same macrun streams replayed on two
cards (e.g. a RAGE II+DVD run against a RAGE IIC run), or two runs on one card.

usage: tools/rage2_macrun_compare.py RUN_A RUN_B [--out DIR] [--group G]... [--images N] [-v]

  RUN_A, RUN_B   results directories of rage2_macrun.py runs (results.jsonl, failures.jsonl, files/);
                 either may be a comma-separated list, later runs replacing earlier ones case by
                 case (e.g. a full run, then a rerun of the cases that timed out)
  --out DIR      where to write the report (default RUN_B/compare-<name of RUN_A>)
  --group G      only these macrun groups (repeatable)
  --images N     also write PNGs (A, B, difference) of the first N differing surfaces per group
  --data DIR     the macrun data the runs replayed, to tell Z buffers from colour surfaces
                 (default device-tests/data/macrun_iic, or MACRUN_DATA)
  -v             print every case that differs

Each case's surfaces are matched by offset. Surfaces whose CRC-32s match are the same and aren't
looked at further. A surface that differs is rebuilt from its crop (the run saves the bounding box
of the non-zero pixels; everything outside it is zero), the rebuilt surface is checked against its
logged CRC, and its pixels are compared:

  a_only / b_only   drawn (non-zero) on one side only: coverage
  alpha             colour the same, alpha (1555 bit, 8888 byte) different
  err1 / err_more   colour channels (or a Z value) differing by at most 1 / by more
  worst             the largest channel difference (Z: the largest value difference)

Colour formats follow DP_PIX_WIDTH (2 = 8 bpp, 3 = 1555, 4 = 565, 5 = 24 bpp, 6 = 8888). A pixel
drawn as 0 counts as not drawn, as in the runs' own non-zero counts.

Writes OUT/summary.txt (per group: cases the same, differing, run on one side only, hung, and pixel
totals), OUT/report.tsv (one line per differing surface) and, with --images, OUT/images/. Exit
status 0 if every case run on both sides is the same, 1 if any differs, 2 on a usage error.
"""
import argparse
import collections
import gzip
import json
import os
import struct
import sys
import zlib

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
WIDTH, HEIGHT = 640, 480
Z_OFF_PITCH, Z_CNTL, DST_BRES_LNTH = 0x148, 0x14C, 0x120
BAD_OUTCOMES = ("hang", "error", "crash", "fail")


def unwrap(v):
    """results.jsonl wraps integers as {"value": n, "hex": ...}."""
    if isinstance(v, dict) and "value" in v and set(v) <= {"value", "hex"}:
        return v["value"]
    if isinstance(v, dict):
        return {k: unwrap(x) for k, x in v.items()}
    if isinstance(v, list):
        return [unwrap(x) for x in v]
    return v


# ---------------------------------------------------------------- loading

class Case:
    def __init__(self):
        self.surfaces = {}           # offset -> record (pitch_px, bytes_per_pixel, dp_pix_width, crc32, bbox, ...)
        self.files = {}              # offset -> crop path
        self.outcome = None          # None = ran; else hang / error / crash / fail
        self.message = ""
        self.fifo_overflow = False
        self.writes = None
        self.device = ""


def load_run(run):
    cases = collections.defaultdict(Case)
    path = os.path.join(run, "results.jsonl")
    if not os.path.exists(path):
        sys.exit(f"{run}: no results.jsonl")
    devices = collections.Counter()
    for line in open(path):
        r = json.loads(line)
        if not r["test"].startswith("macrun_"):
            continue
        c = cases[(r["test"][len("macrun_"):], r["case"])]
        c.device = r.get("device", "")
        devices[c.device] += 1
        what, value = r["what"], unwrap(r["value"])
        if what.startswith("surface "):
            c.surfaces[int(what.split()[1], 16)] = value
        elif what.startswith("file "):
            c.files[int(what.split()[1].split("_")[0], 16)] = os.path.join(run, value)
        elif what == "FIFO_STAT":
            c.fifo_overflow = bool(value >> 31)
        elif what == "stream":
            c.writes = value["writes"]
    path = os.path.join(run, "failures.jsonl")
    if os.path.exists(path):
        for line in open(path):
            r = json.loads(line)
            if r["test"].startswith("macrun_") and r.get("outcome") in BAD_OUTCOMES:
                c = cases[(r["test"][len("macrun_"):], r["case"])]
                c.outcome, c.message = r["outcome"], r.get("message", "")
                c.device = c.device or r.get("device", "")
    return cases, devices


def load_runs(spec):
    """A comma-separated list of runs, merged: a case in a later run replaces the earlier one."""
    cases, devices = {}, collections.Counter()
    for run in [r.rstrip("/") for r in spec.split(",") if r]:
        c, d = load_run(run)
        cases.update(c)
        devices.update(d)
    return cases, devices


def z_offsets_by_case(data_dir):
    """{(group, case): set of Z buffer offsets}: Z_OFF_PITCH's offset at every trapezoid kick with
    Z on, as macrun_to_pcipoke.py finds them."""
    out = {}
    if not os.path.isdir(data_dir):
        return out
    for name in sorted(os.listdir(data_dir)):
        if not name.endswith(".jsonl.gz"):
            continue
        for line in gzip.open(os.path.join(data_dir, name), "rt"):
            c = json.loads(line)
            ops = bytes.fromhex(c["ops"])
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
            out[(c["group"], c["id"].split("/", 2)[2])] = z
    return out


# ---------------------------------------------------------------- pixels

def channels(code):
    """(decode(v) -> colour channel tuple, alpha(v)) for a DP_PIX_WIDTH code."""
    if code == 3:
        return (lambda v: ((v >> 10) & 31, (v >> 5) & 31, v & 31)), (lambda v: v >> 15)
    if code == 4:
        return (lambda v: (v >> 11, (v >> 5) & 63, v & 31)), (lambda v: 0)
    if code == 5:
        return (lambda v: ((v >> 16) & 255, (v >> 8) & 255, v & 255)), (lambda v: 0)
    if code == 6:
        return (lambda v: ((v >> 16) & 255, (v >> 8) & 255, v & 255)), (lambda v: v >> 24)
    return (lambda v: (v,)), (lambda v: 0)


def rebuild(rec, path):
    """The whole surface (pitch x HEIGHT pixels, little-endian) from its crop, or None if the crop
    is missing. Outside the bounding box the surface is zero."""
    pitch, bpp = rec["pitch_px"], rec["bytes_per_pixel"]
    row = pitch * bpp
    data = bytearray(row * HEIGHT)
    if rec.get("bbox"):
        if not path or not os.path.exists(path):
            return None
        x0, y0, x1, y1 = rec["bbox"]
        crop = zlib.decompress(open(path, "rb").read())
        w = (x1 - x0 + 1) * bpp
        for i, y in enumerate(range(y0, y1 + 1)):
            data[y * row + x0 * bpp:y * row + x0 * bpp + w] = crop[i * w:(i + 1) * w]
    return bytes(data)


def pixel(data, row, bpp, x, y):
    return int.from_bytes(data[y * row + x * bpp:y * row + (x + 1) * bpp], "little")


def compare_surface(rec_a, rec_b, data_a, data_b, is_z):
    """Pixel statistics of two rebuilt surfaces (same pitch and pixel size)."""
    pitch, bpp, code = rec_a["pitch_px"], rec_a["bytes_per_pixel"], rec_a["dp_pix_width"]
    row = pitch * bpp
    decode, alpha = channels(code)
    s = dict(a_only=0, b_only=0, alpha=0, err1=0, err_more=0, worst=0, box=None, first=None)
    x0, y0, x1, y1 = WIDTH, HEIGHT, -1, -1
    for y in range(HEIGHT):
        ra, rb = data_a[y * row:(y + 1) * row], data_b[y * row:(y + 1) * row]
        if ra == rb:
            continue
        for x in range(min(pitch, WIDTH)):
            va, vb = pixel(data_a, row, bpp, x, y), pixel(data_b, row, bpp, x, y)
            if va == vb:
                continue
            if s["first"] is None:
                s["first"] = (x, y, va, vb)
            x0, y0, x1, y1 = min(x0, x), min(y0, y), max(x1, x), max(y1, y)
            if vb == 0:
                s["a_only"] += 1
                continue
            if va == 0:
                s["b_only"] += 1
                continue
            if is_z:
                d = abs(va - vb)
            else:
                d = max(abs(p - q) for p, q in zip(decode(va), decode(vb)))
                if d == 0:
                    s["alpha"] += 1
                    continue
            s["err1" if d <= 1 else "err_more"] += 1
            s["worst"] = max(s["worst"], d)
    if x1 >= 0:
        s["box"] = (x0, y0, x1, y1)
    return s


# ---------------------------------------------------------------- PNG

def to_rgb(v, code, is_z):
    if is_z:
        g = (v >> 8) & 255
        return g, g, g
    if code == 3:
        r, g, b = (v >> 10) & 31, (v >> 5) & 31, v & 31
        return r * 255 // 31, g * 255 // 31, b * 255 // 31
    if code == 4:
        r, g, b = v >> 11, (v >> 5) & 63, v & 31
        return r * 255 // 31, g * 255 // 63, b * 255 // 31
    if code in (5, 6):
        return (v >> 16) & 255, (v >> 8) & 255, v & 255
    return v & 255, v & 255, v & 255


def write_png(path, rows):
    """rows: HEIGHT lists of (r, g, b) tuples."""
    def chunk(kind, body):
        return struct.pack(">I", len(body)) + kind + body + struct.pack(">I", zlib.crc32(kind + body))
    raw = b"".join(b"\0" + bytes(c for px in r for c in px) for r in rows)
    with open(path, "wb") as f:
        f.write(b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", len(rows[0]), len(rows), 8, 2, 0, 0, 0))
                + chunk(b"IDAT", zlib.compress(raw, 6)) + chunk(b"IEND", b""))


def write_images(out, stem, rec, data_a, data_b, is_z):
    """A, B, and the difference: black = same, red = A only, green = B only, blue = off by 1,
    white = off by more, magenta = alpha only."""
    pitch, bpp, code = rec["pitch_px"], rec["bytes_per_pixel"], rec["dp_pix_width"]
    row = pitch * bpp
    decode, _ = channels(code)
    rows_a, rows_b, rows_d = [], [], []
    for y in range(HEIGHT):
        ra, rb, rd = [], [], []
        for x in range(WIDTH):
            va, vb = pixel(data_a, row, bpp, x, y), pixel(data_b, row, bpp, x, y)
            ra.append(to_rgb(va, code, is_z))
            rb.append(to_rgb(vb, code, is_z))
            if va == vb:
                rd.append((0, 0, 0))
            elif vb == 0:
                rd.append((255, 0, 0))
            elif va == 0:
                rd.append((0, 255, 0))
            else:
                d = abs(va - vb) if is_z else max(abs(p - q) for p, q in zip(decode(va), decode(vb)))
                rd.append((255, 0, 255) if d == 0 else (0, 0, 255) if d <= 1 else (255, 255, 255))
        rows_a.append(ra)
        rows_b.append(rb)
        rows_d.append(rd)
    for suffix, rows in (("a", rows_a), ("b", rows_b), ("diff", rows_d)):
        write_png(os.path.join(out, f"{stem}_{suffix}.png"), rows)


# ---------------------------------------------------------------- main

def main(argv=None):
    p = argparse.ArgumentParser(description="Compare two rage2_macrun.py runs surface by surface.")
    p.add_argument("run_a")
    p.add_argument("run_b")
    p.add_argument("--out")
    p.add_argument("--group", action="append")
    p.add_argument("--images", type=int, default=0)
    p.add_argument("--data", default=os.environ.get("MACRUN_DATA") or os.path.join(ROOT, "device-tests", "data", "macrun_iic"))
    p.add_argument("-v", action="store_true")
    o = p.parse_args(argv)
    run_a, run_b = o.run_a, o.run_b
    first_a, first_b = run_a.split(",")[0].rstrip("/"), run_b.split(",")[0].rstrip("/")
    out = o.out or os.path.join(first_b, "compare-" + os.path.basename(first_a))
    os.makedirs(out, exist_ok=True)
    if o.images:
        os.makedirs(os.path.join(out, "images"), exist_ok=True)

    cases_a, dev_a = load_runs(run_a)
    cases_b, dev_b = load_runs(run_b)
    z_by_case = z_offsets_by_case(o.data)
    keys = sorted(set(cases_a) | set(cases_b))
    if o.group:
        keys = [k for k in keys if k[0] in o.group]

    COLS = ("a_only", "b_only", "alpha", "err1", "err_more")
    groups = collections.OrderedDict()
    report = []
    notes = []
    images_left = collections.Counter()
    any_differ = False
    for key in keys:
        group, case = key
        g = groups.setdefault(group, dict(cases=0, same=0, differ=0, only_a=0, only_b=0, hung_a=0, hung_b=0,
                                          surfaces=0, surfaces_same=0, worst=0, **{c: 0 for c in COLS}))
        g["cases"] += 1
        a, b = cases_a.get(key), cases_b.get(key)
        ran_a = a is not None and a.outcome is None and a.writes is not None
        ran_b = b is not None and b.outcome is None and b.writes is not None
        if a is not None and a.outcome:
            g["hung_a"] += 1
        if b is not None and b.outcome:
            g["hung_b"] += 1
        if not (ran_a and ran_b):
            if ran_a:
                g["only_a"] += 1
            elif ran_b:
                g["only_b"] += 1
            continue
        if a.writes != b.writes:
            notes.append(f"{group}/{case}: streams differ ({a.writes} writes in A, {b.writes} in B): "
                         "the runs didn't replay the same data")
        for side, c in (("A", a), ("B", b)):
            if c.fifo_overflow:
                notes.append(f"{group}/{case}: FIFO overflow in {side}")
        case_differs = False
        for offset in sorted(set(a.surfaces) | set(b.surfaces)):
            g["surfaces"] += 1
            ra, rb = a.surfaces.get(offset), b.surfaces.get(offset)
            if ra is None or rb is None:
                case_differs = True
                notes.append(f"{group}/{case}: surface {offset:#x} read back in {'B' if ra is None else 'A'} only")
                continue
            if ra["crc32"] == rb["crc32"]:
                g["surfaces_same"] += 1
                continue
            case_differs = True
            is_z = offset in z_by_case.get(key, ())
            if (ra["pitch_px"], ra["bytes_per_pixel"]) != (rb["pitch_px"], rb["bytes_per_pixel"]):
                notes.append(f"{group}/{case}: surface {offset:#x} has a different layout in A and B")
                continue
            data_a, data_b = rebuild(ra, a.files.get(offset)), rebuild(rb, b.files.get(offset))
            bad_crop = [side for side, rec, d in (("A", ra, data_a), ("B", rb, data_b))
                        if d is None or zlib.crc32(d) != rec["crc32"]]
            if bad_crop:
                notes.append(f"{group}/{case}: surface {offset:#x}: crop missing or not matching its CRC in "
                             + " and ".join(bad_crop))
                continue
            s = compare_surface(ra, rb, data_a, data_b, is_z)
            for c in COLS:
                g[c] += s[c]
            g["worst"] = max(g["worst"], s["worst"])
            first = s["first"]
            fmt = 4 if ra["bytes_per_pixel"] <= 2 else 8
            report.append([f"{group}/{case}", "z" if is_z else "colour", f"{offset:#x}", ra["dp_pix_width"],
                           ra["bytes_per_pixel"]] + [s[c] for c in COLS] + [s["worst"],
                           ",".join(map(str, s["box"])) if s["box"] else "",
                           f"{first[0]},{first[1]}" if first else "",
                           f"{first[2]:#0{fmt + 2}x}" if first else "", f"{first[3]:#0{fmt + 2}x}" if first else ""])
            if images_left[group] < o.images:
                images_left[group] += 1
                stem = f"{group}_{case}_{offset:06x}".replace("/", "_").replace("=", "-")
                write_images(os.path.join(out, "images"), stem, ra, data_a, data_b, is_z)
        if case_differs:
            g["differ"] += 1
            any_differ = True
            if o.v:
                print(f"differs: {group}/{case}")
        else:
            g["same"] += 1

    with open(os.path.join(out, "report.tsv"), "w") as f:
        f.write("\t".join(["case", "surface", "offset", "code", "bpp", *COLS, "worst", "box", "first",
                           "first_a", "first_b"]) + "\n")
        for r in report:
            f.write("\t".join(map(str, r)) + "\n")

    lines = [f"macrun replays compared: A = {run_a}, B = {run_b}"]
    for side, devs in (("A", dev_a), ("B", dev_b)):
        lines.append(f"  {side}: " + "; ".join(d for d in devs) if devs else f"  {side}: no macrun results")
    lines.append("per group (cases: same / differ / run on one side only / hung; pixels in differing surfaces)")
    head = ("group", "cases", "same", "differ", "A only", "B only", "hung A", "hung B", "surfaces",
            "A only px", "B only px", "alpha", "err 1", "err >1", "worst")
    rows = []
    total = collections.Counter()
    for group, g in groups.items():
        vals = [g["cases"], g["same"], g["differ"], g["only_a"], g["only_b"], g["hung_a"], g["hung_b"],
                f"{g['surfaces_same']}/{g['surfaces']}", *[g[c] for c in COLS], g["worst"]]
        rows.append([group] + vals)
        for k, v in g.items():
            if k == "worst":
                total[k] = max(total[k], v)
            else:
                total[k] += v
    if groups:
        rows.append(["total", total["cases"], total["same"], total["differ"], total["only_a"], total["only_b"],
                     total["hung_a"], total["hung_b"], f"{total['surfaces_same']}/{total['surfaces']}",
                     *[total[c] for c in COLS], total["worst"]])
    widths = [max(len(str(r[i])) for r in [head] + rows) for i in range(len(head))]
    fmt_row = lambda r: "  " + "  ".join(str(v).ljust(w) if i == 0 else str(v).rjust(w)
                                         for i, (v, w) in enumerate(zip(r, widths)))
    lines += [fmt_row(head)] + [fmt_row(r) for r in rows]
    if notes:
        lines.append(f"notes ({len(notes)}):")
        lines += ["  " + n for n in notes]
    text = "\n".join(lines) + "\n"
    open(os.path.join(out, "summary.txt"), "w").write(text)
    print(text, end="")
    print(f"written to {out}/ (summary.txt, report.tsv{', images/' if o.images else ''})")
    return 1 if any_differ else 0


if __name__ == "__main__":
    sys.exit(main())
