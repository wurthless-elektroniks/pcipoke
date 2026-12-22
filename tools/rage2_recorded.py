#!/usr/bin/env python3
"""Cases that device-tests/_mach64.py's recorded() kept: reading them, and drawing them again with rage2_render.c. For the
reports of the suites that use it (rage2_compare_report.py, rage2_odds_report.py)."""
import os
import struct
import sys
import zlib

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
from rage2_fields_report import load  # noqa: E402
from rage2_render import upload, write  # noqa: E402


class Recorded:
    """name, setup, chip ("IIC" or "II+DVD"), uploads [(offset, bytes)], writes [(register, value)], places [(offset, length)] and
    surfaces [bytes] of a case; surfaces is None if the engine got stuck."""

    def __init__(self, name, recs, run):
        self.name, self.setup, self.recs = name, recs["setup"]["value"], recs
        self.chip = "IIC" if "1002:4756" in str(recs["setup"].get("device")) else "II+DVD"
        layout = recs["layout"]["value"]
        self.places, self.surfaces, self.uploads, self.writes = layout["surfaces"], None, [], []
        if "file surfaces.zlib" not in recs:
            return
        data = {}
        for what in ("writes", "uploads", "surfaces"):
            with open(os.path.join(run, recs[f"file {what}.zlib"]["value"]), "rb") as f:
                data[what] = zlib.decompress(f.read())
        self.uploads = split(data["uploads"], layout["uploads"])
        self.surfaces = [d for _, d in split(data["surfaces"], layout["surfaces"])]
        self.writes = list(struct.iter_unpack("<II", data["writes"]))

    def under(self, k=0):
        """A surface as it was before the drawing."""
        return next(d[:self.places[k][1]] for at, d in self.uploads if at == self.places[k][0])

    def changed(self, **values):
        """The case's writes with other values for some registers: changed(r308=0)."""
        new = {int(k[1:], 16): v for k, v in values.items()}
        return [(at, new.get(at, v)) for at, v in self.writes]

    def redraw(self, renderer, palette=None, writes=None):
        """The surfaces as rage2_render.c draws them, from the case's writes or others."""
        stream = b"".join(upload(*u) for u in self.uploads)
        stream += b"".join(write(0x37C, i << 24 | v) for i, v in enumerate(palette or ()))
        stream += b"".join(write(*w) for w in (self.writes if writes is None else writes))
        image = renderer.draw(stream=stream, card=self.chip)
        return [image[at:at + n] for at, n in self.places]


def split(data, places):
    out, pos = [], 0
    for at, n in places:
        out.append((at, data[pos:pos + n]))
        pos += n
    return out


def read(run, prefix):
    """The recorded cases of a run's tests with this prefix, by name without it."""
    return [Recorded(f"{test[len(prefix):]}/{case}" if case else test[len(prefix):], recs, run) for (test, case), recs in load(run).items()
            if str(test).startswith(prefix) and "layout" in recs]
