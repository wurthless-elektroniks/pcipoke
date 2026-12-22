# mame_atirage: MAME's RAGE II renderer against rage2_render.c

Builds MAME's `src/devices/video/atirage_render.cpp`, unchanged, outside MAME and runs it on the same register streams
as `tools/rage2_render.c`, the reference that matches the cards.

| File                  | What                                                                                                 |
|-----------------------|------------------------------------------------------------------------------------------------------|
| `mock/`               | stand-ins for `emu.h`, `multibyte.h` and `video/poly.h` with only what the renderer uses             |
| `harness.cpp`         | `rage2_render.c`'s command line, 2D and register handling, with the 3D through the renderer          |
| `mock_device/`        | more stand-ins: enough of the device model to compile `atirage.cpp` whole                            |
| `player.cpp`          | plays a 3D capture back through the whole device; `tools/atirage_capture.py` runs it                 |
| `build.sh`            | builds `build/harness`, `build/harness_san` (ASan + UBSan), `build/ref` and `build/player`           |
| `compare_macrun.py`   | every macrun stream through both, VRAM compared byte for byte, both chips                            |
| `compare_scaler.py`   | the front-end scaler against the cards themselves: every case of `rage2_scaler.py` runs              |
| `compare_recorded.py` | colour compare, mixes, lines, CL8 and YUV: every case of `rage2_compare.py` and `rage2_odds.py` runs |
| `with_harness.py`     | runs a pcipoke report with the harness in place of `rage2_render.c`                                  |

The stand-in poly.h holds all work until `wait()`, then runs the 32-row buckets in a scrambled order, each bucket's work in
the order it came: what MAME's poly.h promises and nothing more. A span sent to the wrong bucket in the exact carry mode
draws out of order and shows up as a difference.

    MAME=../../../mame ./build.sh            # the default is the mame checkout next to pcipoke
    ./compare_macrun.py                      # all groups; or name some: ./compare_macrun.py geom tex
    HARNESS=harness_san ./compare_macrun.py geom
    ./with_harness.py rage2_trilinear_report.py ../../results/RUN/1002-4755_01-04.0
    ./compare_scaler.py ../../results/RUN/1002-4755_01-04.0
    ./compare_recorded.py ../../results/RUN/1002-4755_01-04.0

2026-12-21: all 2,560 streams identical (and clean under the sanitizers); the trilinear and crossed-row reports give the
same pixel counts as with rage2_render.c. The harness prints 0 for rage2_render.c's statistics (CL8 seen, reads above 3 MB,
reads outside a level), so reports that use them show those columns empty.

2026-12-22: the front-end scaler (it needs a MAME tree that has `atirage_renderer::scale()`): 88 of 90 cases byte-identical to both
cards (run 20261222-092943), the other two being the ones nobody models; the macrun streams still all identical.

The same day, colour compare and the leftovers: all 170 cases byte-identical to the RAGE IIC and 169 to the II+DVD (runs 20261222-105853 and -110840); the
other is CL8 without DAC_CNTL bit 11, an arbitrary palette entry. The 2D cases go through the harness's own copy of what `atirage.cpp` does. The harness now needs a MAME tree with
colour compare (`atirage_key()`); point `MAME` at one if the checkout next door hasn't got it.

`ATR_FAST=1` (fast carry mode) and `ATR_SWAP=1` (MAME's big-endian surfaces) are expected to differ from the reference.
Fast mode differs by at most one step of a 5/6-bit channel.

## Captures

With ATIRAGE_CAPTURE defined in its `atirage.h`, MAME's atirage device can record everything that draws ("3D capture" in the machine configuration menu; `atirage_capture.h` in the MAME tree
describes the file). A capture has the registers, palette and VRAM at its start, every write after that, and the same state at its end.
`tools/atirage_capture.py check FILE` plays it through MAME's own code, built here, and compares the end: that proves the capture has everything the
picture depends on. The same tool lists the draws, writes a surface as a PNG at any frame or record, and says which draws touched a pixel.
