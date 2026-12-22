#!/usr/bin/env python3
"""86Box's mach64 engine against the cards: every recorded case of rage2_compare.py, rage2_odds.py and rage2_scaler.py runs,
drawn again by the harness, and the differences sorted by kind.

usage: compare.py [-v] [--like TEXT] RUN...     one card's results directories
  env HARNESS=path     another harness with the same command line (default: build/harness)

For the colour surface: pixels where only the alpha bits differ, where the worst channel is one step off, and where it is more. For Z:
pixels that differ. -v prints the cases that are the same too.
"""
import os, struct, subprocess, sys, tempfile, zlib
HERE = os.path.dirname(os.path.abspath(__file__))
TOOLS = os.path.dirname(HERE)
sys.path.insert(0, TOOLS)
import rage2_recorded  # noqa: E402
from rage2_fields_report import load  # noqa: E402
VRAM, SURF, ZBUF, SRC = 4 << 20, 0x200000, 0x280000, 0x300000
EXE = os.environ.get("HARNESS", os.path.join(HERE, "build", "harness"))
FIELDS = {3: ("H", ((10, 5), (5, 5), (0, 5)), 0x8000), 4: ("H", ((11, 5), (5, 6), (0, 5)), 0), 6: ("I", ((16, 8), (8, 8), (0, 8)), 0xff000000)}


def run_harness(writes, vram, card):
    with tempfile.TemporaryDirectory() as d:
        paths = [os.path.join(d, f) for f in ("stream", "out", "start")]
        for path, data in ((paths[0], writes), (paths[2], vram)):
            with open(path, "wb") as f:
                f.write(data)
        subprocess.run([EXE, paths[0], paths[1], str(card), paths[2]], check=True, capture_output=True)
        with open(paths[1], "rb") as f:
            return f.read()


def kinds(card, mine, code):
    """(pixels, alpha only, one step, more)"""
    fmt, fields, alpha = FIELDS[code]
    n = [0, 0, 0]
    a, b = memoryview(bytes(card)).cast(fmt), memoryview(bytes(mine)).cast(fmt)
    for x, y in zip(a, b):
        if x != y:
            worst = max(abs((x >> s & (1 << w) - 1) - (y >> s & (1 << w) - 1)) for s, w in fields)
            n[min(worst, 2)] += 1
    return (len(a), *n)


def recorded_cases(run):
    for prefix in ("rage2_compare_", "rage2_odds_"):
        for c in rage2_recorded.read(run, prefix):
            if not c.surfaces:
                continue
            vram = bytearray(VRAM)
            for at, data in c.uploads:
                vram[at:at + len(data)] = data
            s = c.setup
            palette = s.get("palette_colours") or (s.get("palette") if isinstance(s.get("palette"), list) else None) or ()
            writes = [(0x37C, i << 24 | v) for i, v in enumerate(palette)] + c.writes
            out = run_harness(b"".join(struct.pack("<II", *w) for w in writes), vram, int(c.chip == "IIC"))
            code = next(v & 15 for r, v in reversed(c.writes) if r & 0x3FC == 0x2D0)
            yield prefix[6:-1] + "/" + c.name, code, c.surfaces, [out[at:at + n] for at, n in c.places]


def scaler_cases(run):
    for (test, case), recs in load(run).items():
        if not str(test).startswith("rage2_scaler_") or "file surface.zlib" not in recs:
            continue
        c, data = recs["setup"]["value"], {}
        for what in ("writes", "source", "surface"):
            with open(os.path.join(run, recs[f"file {what}.zlib"]["value"]), "rb") as f:
                data[what] = zlib.decompress(f.read())
        n, size, vram = 4 if c["dst"] == "8888" else 2, c["surface"] * c["rows"], bytearray(VRAM)
        vram[SURF:SURF + size * n] = struct.pack("<I", c["background"]) * (size * n // 4)
        vram[ZBUF:ZBUF + size * 2] = b"\x00\x80" * size
        vram[SRC:SRC + len(data["source"])] = data["source"]
        out = run_harness(data["writes"], vram, int("4756" in str(recs["setup"].get("device"))))
        yield f"scaler/{test[13:]}/{case}", {"8888": 6, "565": 4}.get(c["dst"], 3), [data["surface"]], [out[SURF:SURF + size * n]]


def main():
    args, verbose, like = sys.argv[1:], False, ""
    if "-v" in args:
        verbose = bool(args.remove("-v") or True)
    if "--like" in args:
        at = args.index("--like")
        like = args[at + 1]
        del args[at:at + 2]
    for run in args:
        total = same = visible = 0
        print(f"{'case':42} {'pixels':>8} {'alpha only':>10} {'one step':>9} {'more':>8} {'Z':>8}")
        for cases in (recorded_cases, scaler_cases):
            for name, code, card, mine in cases(run):
                if like not in name:
                    continue
                n, alpha, step, more = kinds(card[0], mine[0], code)
                z = sum(x != y for x, y in zip(memoryview(card[1]).cast("H"), memoryview(mine[1]).cast("H"))) if len(card) > 1 else 0
                total += 1
                same += not (alpha or step or more or z)
                visible += not (step or more or z)
                if verbose or alpha or step or more or z:
                    print(f"{name:42} {n:8} {alpha:10} {step:9} {more:8} {z:8}")
        print(f"{run}: {same} of {total} cases the same as the card, {visible} but for alpha\n")


if __name__ == "__main__":
    main()
