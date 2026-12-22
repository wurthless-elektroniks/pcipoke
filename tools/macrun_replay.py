#!/usr/bin/env python3
"""Draw the macrun streams with rage2_render.c and compare every surface with the cards' (device-tests/rage2_macrun.py).

usage: tools/macrun_replay.py RUN... [--group G]... [--case CASE] [--all] [--data DIR]

  RUN...       results directories of rage2_macrun.py runs, one card's each (a run with two cards has one directory a card)
  --group G    macrun groups (default: all)
  --case CASE  one case of the group: also list the first pixels that differ
  --all        list every case that isn't exact, not only the ones exact in none of the runs

A case is exact if each surface the card's run saved (back buffer, front buffer, Z) is the renderer's, byte for byte. Left out
of the count, each in a column of its own: CL8 textures (the runs drew them with DAC_CNTL bit 11 clear, so the card shows one
palette entry whatever the texel; everything but the colour is compared) and blends that read VRAM the runs didn't save.
A case that is exact in one run and off by a constant dither carry in another is a slip (device-tests/rage2_dither_carry.py).
"""
import argparse
import collections
import gzip
import json
import multiprocessing
import os
import struct
import sys
import zlib

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
from rage2_fields_report import plain, table  # noqa: E402
from rage2_render import Renderer, upload, write  # noqa: E402

HEIGHT, UNSAVED = 480, 3 << 20


def surfaces(run):
    """The card and {(group, case): {offset: facts, with the crop's file name}} of a run."""
    out, files, card = {}, {}, None
    with open(os.path.join(run, "results.jsonl")) as f:
        for line in f:
            r = json.loads(line)
            if not str(r.get("test", "")).startswith("macrun_"):
                continue
            card = card or r.get("device")
            key, what = (r["test"][len("macrun_"):], r["case"]), r["what"].split()
            if what[0] == "surface":
                v = plain(r["value"])
                out.setdefault(key, {})[int(what[1], 16)] = {k: [plain(x) for x in v[k]] if isinstance(v[k], list) else plain(v[k])
                                                             for k in v}
            elif what[0] == "file":
                files[key + (int(what[1].split("_")[0], 16),)] = r["value"]
    for key, by_offset in out.items():
        for offset, facts in by_offset.items():
            facts["file"] = files.get(key + (offset,))
    return card, out


def card_of(run, card):
    for name in (os.path.basename(os.path.abspath(run)), str(card), json.dumps(card)):
        for device, kind in (("4756", "IIC"), ("4755", "II+DVD")):
            if device in name:
                return kind
    with open(os.path.join(run, "results.jsonl")) as f:
        head = f.read(1 << 20)
    return "IIC" if "4756" in head else "II+DVD"


def stream(c):
    ops, vram, out = bytes.fromhex(c["ops"]), collections.defaultdict(list), []
    for index, offset, data in c["vram"]:
        vram[index].append((offset, bytes.fromhex(data)))
    for i in range(len(ops) // 6):
        out += [upload(offset, data) for offset, data in vram.get(i, ())]
        tag, value = struct.unpack_from("<HI", ops, 6 * i)
        assert not tag & 0x1000, "a byte-wide write"
        # colour compare on CL8: the runs drew one arbitrary palette entry for every texel, which wasn't the key
        if tag & 0x3FC == 0x308 and "cl8" in c["id"]:
            value = 0
        out.append(write(tag & 0x3FC, value))
    return b"".join(out)


def differences(run, facts, offset, vram):
    """[(x, y, the card's pixel, the renderer's)]"""
    n, pitch = facts["bytes_per_pixel"], facts["pitch_px"]
    row = pitch * n
    ours = vram[offset:offset + row * HEIGHT]
    if zlib.crc32(ours) == facts["crc32"]:
        return []
    card = bytearray(row * HEIGHT)
    if facts["bbox"]:
        x0, y0, x1, y1 = facts["bbox"]
        with open(os.path.join(run, facts["file"]), "rb") as f:
            crop = zlib.decompress(f.read())
        w = (x1 - x0 + 1) * n
        for i, y in enumerate(range(y0, y1 + 1)):
            card[y * row + x0 * n:y * row + x0 * n + w] = crop[i * w:(i + 1) * w]
    code = {1: "B", 2: "H", 4: "I"}[n]
    pairs = zip(memoryview(bytes(card)).cast(code), memoryview(ours).cast(code))
    return [(i % pitch, i // pitch, a, b) for i, (a, b) in enumerate(pairs) if a != b]


def _compare(job):
    renderer, c, group, case, runs = job
    data, out, vram = stream(c), {}, {}
    for run, kind, by_offset in runs:
        if kind not in vram:
            renderer.draw(stream=data, card=kind)
            vram[kind] = renderer.vram, renderer.cl8, renderer.read_above, renderer.pixels
        image, cl8, above, pixels = vram[kind]
        out[run] = {o: differences(run, f, o, image) for o, f in by_offset.items() if not (cl8 and o in COLOUR)}
        kind_of = "CL8" if cl8 else "reads unsaved VRAM" if above else ""
    return group, case, kind_of, pixels, {r: {o: (len(d), d[:20]) for o, d in v.items() if d} for r, v in out.items()}


COLOUR = (0, 0x1000, 0x101000, 0x102000)        # front and back buffers in these streams; the rest is Z


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("runs", nargs="+")
    ap.add_argument("--group", action="append")
    ap.add_argument("--case")
    ap.add_argument("--all", action="store_true")
    ap.add_argument("--data", default=os.environ.get("MACRUN_DATA")
                    or os.path.join(os.path.dirname(HERE), "device-tests", "data", "macrun_iic"))
    o = ap.parse_args()
    loaded = [(run, card_of(run, card), found) for run, (card, found) in ((r, surfaces(r)) for r in o.runs)]
    groups = o.group or sorted(f[:-9] for f in os.listdir(o.data) if f.endswith(".jsonl.gz"))
    with Renderer() as renderer, multiprocessing.Pool() as pool:
        def jobs():
            for group in groups:
                with gzip.open(os.path.join(o.data, group + ".jsonl.gz"), "rt") as f:
                    for line in f:
                        c = json.loads(line)
                        case = c["id"].split("/", 2)[-1]
                        runs = [(r, k, found[group, case]) for r, k, found in loaded if (group, case) in found]
                        if runs and o.case in (None, case):
                            yield renderer, c, group, case, runs
        results = list(pool.imap(_compare, jobs(), chunksize=2))

    rows, listed = [], []
    for group in groups:
        mine = [r for r in results if r[0] == group]
        if not mine:
            continue
        cells = [group, len(mine), sum(r[3] for r in mine)]
        for run, _, _ in loaded:
            counted = [r for r in mine if run in r[4] and not r[2]]
            cells.append(f"{sum(not r[4][run] for r in counted)} of {len(counted)}")
        plain_ = [r for r in mine if not r[2]]
        cells.append(f"{sum(any(not d for d in r[4].values()) for r in plain_)} of {len(plain_)}")
        for kind in ("CL8", "reads unsaved VRAM"):
            special = [r for r in mine if r[2] == kind]
            cells.append(f"{sum(any(not d for d in r[4].values()) for r in special)} of {len(special)}" if special else "")
        rows.append([str(v) for v in cells])
        for _, case, kind, _, runs in mine:
            if any(runs.values()) and (o.all or all(runs.values())):
                listed.append([f"{group}/{case}", kind] + [" ".join(f"{k:#x}:{n}" for k, (n, _) in runs[r].items()) or "exact"
                                                           if r in runs else "-" for r, _, _ in loaded])
    names = [f"{os.path.basename(os.path.abspath(r))} ({k})" for r, k, _ in loaded]
    print(table(["group", "cases", "pixels walked"] + names + ["in at least one run", "CL8, all but colour", "reads unsaved VRAM"], rows))
    if listed:
        print(f"\nnot exact{'' if o.all else ' in any run'}: surface:pixels that differ\n")
        print(table(["case", ""] + names, listed))
    if o.case:
        for group, case, _, _, runs in results:
            for run, by_offset in runs.items():
                for offset, (n, first) in by_offset.items():
                    print(f"\n{group}/{case}, {os.path.basename(run)}, surface {offset:#x}: {n} pixels; x, y, card, renderer")
                    print("\n".join(f"  {x:4d} {y:4d}  {a:#06x} {b:#06x}" for x, y, a, b in first))
    return 0


if __name__ == "__main__":
    sys.exit(main())
