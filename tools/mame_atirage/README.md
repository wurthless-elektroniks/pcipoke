# mame_atirage: MAME's RAGE II renderer against rage2_render.c

Builds MAME's `src/devices/video/atirage_render.cpp`, unchanged, outside MAME and runs it on the same register streams
as `tools/rage2_render.c`, the reference that matches the cards.

| File                | What                                                                                           |
|---------------------|------------------------------------------------------------------------------------------------|
| `mock/`             | stand-ins for `emu.h`, `multibyte.h` and `video/poly.h` with only what the renderer uses       |
| `harness.cpp`       | `rage2_render.c`'s command line, 2D and register handling, with the 3D through the renderer    |
| `build.sh`          | builds `build/harness`, `build/harness_san` (ASan + UBSan) and `build/ref`                     |
| `compare_macrun.py` | every macrun stream through both, VRAM compared byte for byte, both chips                      |
| `with_harness.py`   | runs a pcipoke report with the harness in place of `rage2_render.c`                            |

The stand-in poly.h holds all work until `wait()`, then runs the 32-row buckets in a scrambled order, each bucket's work in
the order it came: what MAME's poly.h promises and nothing more. A span sent to the wrong bucket in the exact carry mode
draws out of order and shows up as a difference.

    MAME=../../../mame ./build.sh            # the default is the mame checkout next to pcipoke
    ./compare_macrun.py                      # all groups; or name some: ./compare_macrun.py geom tex
    HARNESS=harness_san ./compare_macrun.py geom
    ./with_harness.py rage2_trilinear_report.py ../../results/RUN/1002-4755_01-04.0

2026-12-21: all 2,560 streams identical (and clean under the sanitizers); the trilinear and crossed-row reports give the
same pixel counts as with rage2_render.c. The harness prints 0 for rage2_render.c's statistics (CL8 seen, reads above 3 MB,
reads outside a level), so reports that use them show those columns empty.

`ATR_FAST=1` (fast carry mode) and `ATR_SWAP=1` (MAME's big-endian surfaces) are expected to differ from the reference.
Fast mode differs by at most one step of a 5/6-bit channel.
