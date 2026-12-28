#!/usr/bin/env python3
"""The pictures and Z buffers of suites.py against a card's, by test.

    ./compare.py OUT RUN... [-v]        RUN: the card's results directories; of several with the same case the last counts. -v: every case that differs

"off" is the largest difference of a byte. In Z buffers a step of one can carry into the next byte, so there it only says whether they're the same.
"""
import collections
import glob
import os
import sys

import numpy as np


def main():
    args = [a for a in sys.argv[1:] if a != "-v"]
    if len(args) < 2:
        sys.exit(__doc__)
    table, cases = collections.OrderedDict(), collections.defaultdict(list)
    for path in sorted(glob.glob(os.path.join(args[0], "files", "*_after*")) + glob.glob(os.path.join(args[0], "files", "*_z"))):
        name = os.path.basename(path)
        runs = [p for p in (os.path.join(r, "files", name) for r in args[1:]) if os.path.exists(p)]
        if not runs:
            continue
        mine, card = [np.fromfile(p, "u1").reshape(-1, 4).astype(int) for p in (path, runs[-1])]
        off = np.abs(mine - card).max(1)
        test = "_".join(name.split("_")[1:3]) + (" Z" if name.endswith("_z") else "")
        t = table.setdefault(test, collections.Counter())
        t.update(cases=1, same=int(not off.any()), one=int(off.max() == 1), pixels=int((off > 0).sum()))
        if off.any():
            cases[test].append(f"{name}: {(off > 0).sum()} pixels, {(off > 1).sum()} by more than one, at most {off.max()}")
    total = collections.Counter()
    for test, t in list(table.items()) + [("all", total)]:
        print(f"{test:18} {t['cases']:5} cases {t['same']:5} the same {t['one']:5} one off {t['pixels']:8} pixels differ")
        if "-v" in sys.argv:
            print(*("      " + c for c in cases[test]), sep="\n")
        if t is not total:
            total.update(t)


if __name__ == "__main__":
    main()
