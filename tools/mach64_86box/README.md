# mach64_86box: 86Box's mach64 engine against the cards

Builds 86Box's 2D engine, 3D engine and front-end scaler (`vid_ati_mach64_accel.c`, `_3d.c`, `_idct.c`), unchanged, into a small program that takes register writes and gives back the
4 MB of VRAM. Same command line as `tools/rage2_render.c` and `tools/mame_atirage/harness.cpp`, so the scripts there can run it too.

| File         | What                                                                                                                      |
|--------------|---------------------------------------------------------------------------------------------------------------------------|
| `harness.c`  | the program, with stubs for the rest of 86Box: no threads, no DMA, no bus master                                          |
| `build.sh`   | builds `build/harness`; `./build.sh NAME` builds `build/NAME`                                                             |
| `compare.py` | every recorded case of `rage2_compare.py`, `rage2_odds.py` and `rage2_scaler.py` runs, the differences counted by kind    |

    BOX=../../../86Box ./build.sh                  # the default is the 86Box checkout next to pcipoke
    ./compare.py ../../results/RUN/1002-4756_01-05.0
    HARNESS=$PWD/build/harness ../mame_atirage/with_harness.py rage2_trilinear_report.py ../../results/RUN/1002-4756_01-05.0

`compare.py` keeps differences in the alpha bits apart from one step and more than one step in a colour. `with_harness.py` does the same job for the reports that draw with
`rage2_render.c`: trilinear, crossed rows, and `rage2_scenes_report.py --scenes`.

The program sets the DAC to 8 bits, and doesn't pass on registers below 0x100 (86Box's draw engine doesn't look at DAC_CNTL).

**The cards' rules in 86Box.** yosemite-slop's `atirage/rage2dvd-86box-scripts/analysis-card-rules.patch` puts every measured rule into 86Box behind a switch. Built from a tree with it applied, `CARD=0xffffffff SC13=1`
switches them all on and a cleared bit leaves one out:

    BOX=path/to/patched/86Box ./build.sh rules
    CARD=0xffffffff SC13=1 HARNESS=$PWD/build/rules ./compare.py ../../results/RUN/1002-4756_01-05.0

2026-12-22, 86Box d676a6aac, both cards alike: 66 of 162 (run 20261222-105853), 0 of 24 (-110840) and 7 of 90 (-092943) cases the same as the card; with the rules 161, 24 and 88.
