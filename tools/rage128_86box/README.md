# rage128_86box: 86Box's Rage 128 engine against a card

Builds 86Box's 3D and 2D engines (`vid_ati_rage128_3d.c`, `_2d.c`, `_mem.c`, `_raster.c`, `_jit.c`), unchanged, into a small program that takes register writes and packets and gives back the VRAM. It runs the
interpreter, with one render thread: no recompiler, no GPU renderer.

| File         | What                                                                                             |
|--------------|--------------------------------------------------------------------------------------------------|
| `harness.c`  | the program; its input format is described at the top                                            |
| `stubs.c`    | stand-ins for the rest of 86Box                                                                  |
| `build.sh`   | builds `build/harness`; `./build.sh NAME` builds `build/NAME`                                    |
| `suites.py`  | runs `device-tests/rage128_3d_*.py` with the program as the card, and leaves a results directory |
| `compare.py` | compares those pictures with a card's, by test                                                   |

    BOX=../../../86Box ./build.sh                  # the default is the 86Box checkout next to pcipoke
    ./suites.py build/harness OUT tri stencil      # also geom, depth, tex, pipe
    ./compare.py OUT ../../results/RUN... -v

**The card's rules in 86Box.** yosemite-slop's `rage128/86box-scripts/analysis-card-rules.patch` puts the measured rules into 86Box behind switches. Built from a tree with it applied:

    BOX=path/to/patched/86Box ./build.sh rules
    RULES=0xfbf ./suites.py build/rules OUT tex pipe

2026-12-27, 86Box dc47c5cb0 against a RAGE 128 GL (runs of 2026-12-27): 294 of 1,008 pictures are the same, 737 with the rules.
