#!/usr/bin/env python3
"""Draw every macrun stream with rage2_render.c (build/ref) and MAME's atirage_render.cpp (build/harness); compare VRAM.

usage: compare_macrun.py [GROUP...]
  env HARNESS=harness_san  the sanitizer build      PART=k/n  every n-th case from the k-th
      ATR_FAST=1           MAME's fast carry mode   ATR_SWAP=1 MAME's byte order (both differ from the card, as expected)
"""
import gzip, json, multiprocessing, os, subprocess, sys, tempfile
HERE = os.path.dirname(os.path.abspath(__file__))
TOOLS = os.path.dirname(HERE)
sys.path.insert(0, TOOLS)
from macrun_replay import stream  # noqa: E402
DATA = os.environ.get("MACRUN_DATA") or os.path.join(os.path.dirname(TOOLS), "device-tests", "data", "macrun_iic")
BUILD = os.path.join(HERE, "build")
ENV = dict(os.environ)

def run(exe, path, card, env=None):
    out = path + f".{os.path.basename(exe)}.{card}"
    subprocess.run([exe, path, out, str(card)], check=True, capture_output=True, env=env or ENV)
    with open(out, "rb") as f:
        data = f.read()
    os.remove(out)
    return data

def job(args):
    group, c = args
    fd, path = tempfile.mkstemp()
    with os.fdopen(fd, "wb") as f:
        f.write(stream(c))
    res = []
    for card in (0, 1):
        a, b = run(os.path.join(BUILD, "ref"), path, card), run(os.path.join(BUILD, os.environ.get("HARNESS", "harness")), path, card)
        bad = sum(1 for i in range(0, len(a), 4096) if a[i:i + 4096] != b[i:i + 4096])
        first = next((i for i in range(len(a)) if a[i] != b[i]), None) if bad else None
        res.append((bad, first))
    os.remove(path)
    return group, c["id"], res

def cases(groups):
    part, parts = (int(v) for v in os.environ.get("PART", "0/1").split("/"))
    n = 0
    for g in groups:
        with gzip.open(os.path.join(DATA, g + ".jsonl.gz"), "rt") as f:
            for line in f:
                if n % parts == part:
                    yield g, json.loads(line)
                n += 1

if __name__ == "__main__":
    groups = sys.argv[1:] or sorted(f[:-9] for f in os.listdir(DATA) if f.endswith(".jsonl.gz"))
    total = bad = 0
    with multiprocessing.Pool(4) as pool:
        for group, cid, res in pool.imap_unordered(job, cases(groups), chunksize=4):
            total += 1
            if any(r[0] for r in res):
                bad += 1
                if bad <= 30:
                    print("DIFF", group, cid, res, flush=True)
    print(f"{total} cases, {bad} differ")
