#!/usr/bin/env python3
"""Table from a device-tests/rage2_cl8_fixed.py run: per case, the palette entries the CL8 pixels drew.

    tools/rage2_cl8_fixed_report.py RESULTS_DIR [RESULTS_DIR ...]
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from rage2_fields_report import table  # noqa: E402
from rage2_dither_report import load  # noqa: E402


def rows(results):
    data = load(results)
    out = []
    for (test, case), recs in data.items():
        if test != "rage2_cl8_fixed":
            continue
        e = recs.get("entries", {}).get("value")
        dev = next(iter(recs.values())).get("device", "")[13:17]
        if e is None:
            stuck = recs.get("drawn", recs.get("prepared", {})).get("stuck")
            out.append([dev, case, "-", "-", "-", "-", f"stuck {stuck}" if stuck else "no result"])
            continue
        mask = recs.get("DAC before", {}).get("value", {}).get("DAC_MASK")
        out.append([dev, case, "-" if mask is None else f"{mask:#04x}", f"{e['changed']}/{e['pixels']}", e["distinct"],
                    " ".join(f"{a}:{b}" for a, b in e["commonest"][:5]), ""])
    return out


def main():
    body = []
    for r in sys.argv[1:]:
        body += rows(r)
    print(table(["chip", "case", "mask before", "drawn", "entries", "commonest (entry:pixels)", "note"], body))


if __name__ == "__main__":
    main()
