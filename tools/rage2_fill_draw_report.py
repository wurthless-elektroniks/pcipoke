#!/usr/bin/env python3
"""How often the engine got stuck on a 3D draw behind 2D fills, by variant (device-tests/rage2_fill_draw.py).

    tools/rage2_fill_draw_report.py RUN... [-v]

RUN... are one card's results directories; several are added up. -v: the registers of the stuck engine too.
"""
import argparse
import collections
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from rage2_fields_report import load, table  # noqa: E402


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("runs", nargs="+")
    ap.add_argument("-v", action="store_true")
    o = ap.parse_args()
    total, repeats, where = collections.OrderedDict(), 0, {}
    for run in o.runs:
        for (test, _), recs in load(run).items():
            if test != "rage2_fill_draw" or "stuck" not in recs:
                continue
            repeats += recs["stuck"]["repeats"]
            for name, n in recs["stuck"]["value"].items():
                total[name] = total.get(name, 0) + n
            for name, seen in recs["registers"]["value"].items():
                for key, n in seen.items():
                    where.setdefault(name, collections.Counter())[key] += n
    print(table(["variant", "stuck", "of", "%"], [[k, str(n), str(repeats), f"{100 * n / repeats:.0f}"] for k, n in total.items()]) if total else "no results")
    if o.v:
        for name, seen in where.items():
            print(f"\n{name}\n" + "\n".join(f"  {n:4d} times  {key}" for key, n in seen.most_common()))
    return 0


if __name__ == "__main__":
    sys.exit(main())
